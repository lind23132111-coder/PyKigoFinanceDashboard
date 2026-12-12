"""Base parser contracts, date normalization, store normalization, and deterministic fingerprinting."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
import hashlib
import logging
import re
from typing import Any, Literal
import unicodedata

logger = logging.getLogger("finance_ingest.parsers")


@dataclass(frozen=True)
class ParsedTransaction:
    date: str                         # ISO YYYY-MM-DD (transaction/consumption date)
    posting_date: str | None          # ISO YYYY-MM-DD (posting date, metadata only)
    store_name: str
    amount: Decimal                   # > 0 outflow; < 0 refund/cashback; != 0
    currency: str = "TWD"
    source_type: str = "cc_stmt"      # cc_instant | cc_stmt | bank_tx | bank_stmt | mof_einvoice | recurring
    bank: str | None = None
    account_or_card_last4: str | None = None
    einvoice_id: str | None = None
    items: list[dict[str, Any]] = field(default_factory=list)
    fx_original: dict[str, Any] | None = None
    raw_category_hint: str | None = None
    counterparty_account: str | None = None
    counterparty_name: str | None = None
    raw_flags: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AccountChecksum:
    account_label: str
    currency: str
    expected_total: Decimal
    computed_total: Decimal
    tolerance: Decimal
    passed: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "account_label": self.account_label,
            "currency": self.currency,
            "expected_total": float(self.expected_total),
            "computed_total": float(self.computed_total),
            "tolerance": float(self.tolerance),
            "passed": self.passed,
        }


@dataclass
class StatementResult:
    parser_id: str
    owner: Literal["Kigo", "PY"]
    statement_period: str | None
    transactions: list[ParsedTransaction]
    checksums: list[AccountChecksum] = field(default_factory=list)

    @property
    def checksum_ok(self) -> bool | None:
        if not self.checksums:
            return None
        return all(c.passed for c in self.checksums)


def make_checksum(
    account_label: str,
    currency: str,
    expected_total: Decimal,
    computed_total: Decimal,
) -> AccountChecksum:
    tol = Decimal("1") if currency.upper() == "TWD" else Decimal("0.01")
    passed = abs(expected_total - computed_total) <= tol
    return AccountChecksum(
        account_label=account_label,
        currency=currency.upper(),
        expected_total=expected_total,
        computed_total=computed_total,
        tolerance=tol,
        passed=passed,
    )


BUILTIN_STORE_ALIASES: dict[str, str] = {
    "7-11": "7-eleven",
    "7-eleve": "7-eleven",
}


def normalize_store_name(name: str, aliases: dict[str, str] | None = None) -> str:
    """NFKC half-width normalization + lowercase + alias replacement + collapse whitespace."""
    s = unicodedata.normalize("NFKC", name or "").strip().lower()
    s = re.sub(r"\s+", " ", s)
    merged_aliases = {**BUILTIN_STORE_ALIASES, **(aliases or {})}
    # Apply longest keys first so specific names win over shorter prefixes
    for src in sorted(merged_aliases.keys(), key=len, reverse=True):
        src_norm = unicodedata.normalize("NFKC", src).strip().lower()
        dst_norm = unicodedata.normalize("NFKC", merged_aliases[src]).strip().lower()
        if src_norm and src_norm in s:
            s = s.replace(src_norm, dst_norm)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def parse_decimal_amount(raw: str | int | float | Decimal) -> Decimal:
    """Parse formatted currency number string (e.g. '1,280', '-60.50', '(60)') into Decimal."""
    if isinstance(raw, Decimal):
        return raw
    s = unicodedata.normalize("NFKC", str(raw)).strip()
    s = re.sub(r"(?i)(nt\$|twd|n\.t\.|\$|元)", "", s).replace(",", "").strip()
    if s.startswith("(") and s.endswith(")"):
        s = "-" + s[1:-1].strip()
    try:
        return Decimal(s)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid amount string: {raw!r}") from exc


def _validate_iso_date(y: int, mo: int, d: int, raw: str) -> str:
    if not (1990 <= y <= 2100):
        raise ValueError(f"Date year out of range: {raw!r}")
    try:
        return date(y, mo, d).isoformat()
    except ValueError as exc:
        raise ValueError(f"Invalid calendar date: {raw!r}") from exc


def parse_roc_or_ad_date(raw: str) -> str:
    """Convert ROC (115/12/06, 1151124) or AD (2026/11/24, 2026-11-24, 20261201) date to ISO YYYY-MM-DD."""
    s = unicodedata.normalize("NFKC", str(raw)).strip()
    # YYYY/MM/DD or YYYY-MM-DD
    m = re.match(r"^(\d{4})[/-](\d{1,2})[/-](\d{1,2})$", s)
    if m:
        return _validate_iso_date(int(m.group(1)), int(m.group(2)), int(m.group(3)), raw)
    # ROC YYY/MM/DD or YYY-MM-DD
    m = re.match(r"^(\d{2,3})[/-](\d{1,2})[/-](\d{1,2})$", s)
    if m:
        return _validate_iso_date(int(m.group(1)) + 1911, int(m.group(2)), int(m.group(3)), raw)
    # Compact YYYYMMDD
    m = re.match(r"^(\d{4})(\d{2})(\d{2})$", s)
    if m:
        return _validate_iso_date(int(m.group(1)), int(m.group(2)), int(m.group(3)), raw)
    # Compact ROC YYYMMDD
    m = re.match(r"^(\d{3})(\d{2})(\d{2})$", s)
    if m:
        return _validate_iso_date(int(m.group(1)) + 1911, int(m.group(2)), int(m.group(3)), raw)
    raise ValueError(f"Unrecognized date format: {raw!r}")


def compute_fingerprint(
    parser_id: str,
    owner: str,
    period_or_ext: str,
    tx_date: str,
    amount: Decimal,
    store_name: str,
    seq_index: int,
) -> str:
    """Deterministic idempotency fingerprint per Section 8.1 of v2 spec."""
    amount_cents = int((amount * Decimal("100")).quantize(Decimal("1")))
    norm = re.sub(r"[\s\W_]+", "", normalize_store_name(store_name))
    store_hash8 = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:8]
    return f"v1:{parser_id}:{owner}:{period_or_ext}:{tx_date}:{amount_cents}:{store_hash8}:{seq_index}"


def build_recurring_fingerprint(rule_id: str, owner: str, year_month: str) -> str:
    """Return exact spec §8.1 fingerprint: v1:recurring:{rule_id}:{owner}:{YYYY-MM}."""
    return f"v1:recurring:{rule_id}:{owner}:{year_month}"


def log_layout_mismatch(
    parser_id: str,
    raw_text: str,
    tx_count: int,
    checksum_count: int = 0,
) -> None:
    """Emit a PII-free warning when non-empty decrypted text yields 0 transactions or missing totals."""
    if not (raw_text or "").strip():
        return
    if tx_count > 0 and checksum_count > 0:
        return
    line_count = len(raw_text.splitlines())
    char_count = len(raw_text)
    logger.warning(
        "layout_mismatch parser_id=%s lines=%d chars=%d tx_count=%d checksum_count=%d",
        parser_id,
        line_count,
        char_count,
        tx_count,
        checksum_count,
    )


def extract_statement_period(text: str) -> str | None:
    """Extract YYYY-MM statement period from AD or ROC year/month headers."""
    m = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月", text)
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
        if 1990 <= y <= 2100 and 1 <= mo <= 12:
            return f"{y:04d}-{mo:02d}"
    m = re.search(r"(\d{2,3})\s*年\s*(\d{1,2})\s*月", text)
    if m:
        y, mo = int(m.group(1)) + 1911, int(m.group(2))
        if 1990 <= y <= 2100 and 1 <= mo <= 12:
            return f"{y:04d}-{mo:02d}"
    m = re.search(r"(\d{4})[/-](\d{1,2})(?![/-]\d)", text)
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
        if 1990 <= y <= 2100 and 1 <= mo <= 12:
            return f"{y:04d}-{mo:02d}"
    return None


DEFAULT_SKIP_CC_LINE_RE = re.compile(
    r"(前期未繳|上期應繳|本期已繳|自動扣繳|繳款入帳|轉帳繳款|未到期分期|分期未到期|最低應繳|繳款截止)"
)
DEFAULT_INSTALLMENT_RE = re.compile(r"第\s*(\d+\s*/\s*\d+)\s*期")
DEFAULT_CC_LINE_RE = re.compile(
    r"^\s*(\d{2,4}[/-]\d{1,2}[/-]\d{1,2})\s+(\d{2,4}[/-]\d{1,2}[/-]\d{1,2})\s+(.+?)\s+(?:(?:NT\$|TWD)\s*)?(-?[\d,]+(?:\.\d+)?|\([\d,]+(?:\.\d+)?\))\s*$"
)
DEFAULT_CC_TOTAL_RE = re.compile(
    r"(?:本期新增消費(?:總額|金額|合計)?|本期新增款項(?:合計)?|本期消費(?:合計|總計|總額)|本期一般消費|新增消費金額|Total New Charges)[^\d\-\(\n]*(-?[\d,]+(?:\.\d+)?|\([\d,]+(?:\.\d+)?\))",
    re.IGNORECASE,
)


def parse_standard_cc_stmt_text(
    text: str,
    *,
    parser_id: str,
    owner: Literal["Kigo", "PY"],
    bank: str,
    checksum_label: str,
    skip_line_re: re.Pattern[str] = DEFAULT_SKIP_CC_LINE_RE,
    total_re: re.Pattern[str] = DEFAULT_CC_TOTAL_RE,
) -> StatementResult:
    """Shared deterministic credit card statement PDF text parser with checksum and mismatch logging."""
    period = extract_statement_period(text)

    expected_total: Decimal | None = None
    m_tot = total_re.search(text)
    if m_tot:
        expected_total = parse_decimal_amount(m_tot.group(1))

    txs: list[ParsedTransaction] = []
    in_unbilled = False
    current_last4: str | None = None
    last4_re = re.compile(r"(?:卡號末四碼|末四碼)[:：\s]*(\d{4})")

    for line in text.splitlines():
        if "未到期分期" in line:
            in_unbilled = True
            continue
        if in_unbilled:
            continue
        m_l4 = last4_re.search(line)
        if m_l4 and not DEFAULT_CC_LINE_RE.match(line):
            current_last4 = m_l4.group(1)
        if skip_line_re.search(line):
            continue
        m = DEFAULT_CC_LINE_RE.match(line)
        if not m:
            continue
        try:
            tx_date = parse_roc_or_ad_date(m.group(1))
            post_date = parse_roc_or_ad_date(m.group(2))
            store = re.sub(r"\s+", " ", m.group(3)).strip()
            amount = parse_decimal_amount(m.group(4))
        except ValueError:
            continue
        if amount == 0:
            continue
        inst_m = DEFAULT_INSTALLMENT_RE.search(store)
        txs.append(
            ParsedTransaction(
                date=tx_date,
                posting_date=post_date,
                store_name=store,
                amount=amount,
                currency="TWD",
                source_type="cc_stmt",
                bank=bank,
                account_or_card_last4=current_last4,
                raw_flags={"is_installment": inst_m.group(1).replace(" ", "") if inst_m else None},
            )
        )

    checksums: list[AccountChecksum] = []
    if expected_total is not None:
        computed = sum((t.amount for t in txs), Decimal("0"))
        checksums.append(make_checksum(checksum_label, "TWD", expected_total, computed))

    if not txs or not checksums:
        log_layout_mismatch(parser_id, text, len(txs), len(checksums))

    return StatementResult(
        parser_id=parser_id,
        owner=owner,
        statement_period=period,
        transactions=txs,
        checksums=checksums,
    )


_CURRENCY_HINT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:\bUSD\b|美元|美金)"), "USD"),
    (re.compile(r"(?:\bJPY\b|日圓|日幣)"), "JPY"),
    (re.compile(r"(?:\bEUR\b|歐元)"), "EUR"),
    (re.compile(r"(?:\bHKD\b|港幣|港元)"), "HKD"),
    (re.compile(r"(?:\bAUD\b|澳幣|澳元)"), "AUD"),
    (re.compile(r"(?:\bGBP\b|英鎊)"), "GBP"),
    (re.compile(r"(?:\bCN[YH]\b|人民幣)"), "CNY"),
    (re.compile(r"(?:\bSGD\b|新加坡幣|星幣)"), "SGD"),
    (re.compile(r"(?:\bTWD\b|台幣|臺幣|新臺幣)"), "TWD"),
)
_SUBACCOUNT_HINT_RE = re.compile(r"(活期|活存|存款|帳戶|綜合|數位|外幣|\([A-Z]{3}\))")
_COUNTERPARTY_ACCT_RE = re.compile(
    r"(?:(?:轉入帳號|收款帳號|對方帳號)[:：\s]*)?(\d{3})\s*[-:]\s*([0-9Xx*●]+)"
)
_COUNTERPARTY_DIGITS_RE = re.compile(r"(?:轉入帳號|收款帳號|對方帳號)[:：\s]*(\d{8,20})")
_BANK_ROW_RE = re.compile(
    r"^\s*(\d{2,4}[/-]\d{1,2}[/-]\d{1,2})\s+(.+?)\s+(支出|存入|提款|轉出|轉入)\s+([\d,]+(?:\.\d+)?)\s+餘額\s+-?[\d,]+(?:\.\d+)?(?:\s+(.*))?$"
)


def _detect_currency(line: str) -> str | None:
    for pat, code in _CURRENCY_HINT_PATTERNS:
        if pat.search(line):
            return code
    m_iso = re.search(r"\(([A-Z]{3})\)", line)
    if m_iso:
        return m_iso.group(1)
    return None


def _extract_counterparty_account(text: str) -> str | None:
    m = _COUNTERPARTY_ACCT_RE.search(text)
    if m:
        return f"{m.group(1)}:{m.group(2)}"
    m_d = _COUNTERPARTY_DIGITS_RE.search(text)
    if m_d:
        return m_d.group(1)
    return None


def parse_multi_subaccount_bank_stmt_text(
    text: str,
    *,
    parser_id: str,
    owner: Literal["Kigo", "PY"],
    bank: str,
    default_label: str,
) -> StatementResult:
    """Parse single- or multi-subaccount bank statement PDF text; compute checksums before filtering and skip non-TWD outflows."""
    period = extract_statement_period(text)
    open_re = re.compile(r"(?:期初餘額|上期結餘)[^\d\-\n]*(-?[\d,]+(?:\.\d+)?)")
    close_re = re.compile(r"(?:期末餘額|本期結餘)[^\d\-\n]*(-?[\d,]+(?:\.\d+)?)")

    outflows: list[ParsedTransaction] = []
    checksums: list[AccountChecksum] = []

    current_currency = "TWD"
    current_label = default_label
    open_bal: Decimal | None = None
    total_out = Decimal("0")
    total_in = Decimal("0")

    def _finalize_subaccount(close_bal_val: Decimal) -> None:
        nonlocal open_bal, total_out, total_in
        if open_bal is not None:
            computed_close = open_bal - total_out + total_in
            checksums.append(make_checksum(current_label, current_currency, close_bal_val, computed_close))
        open_bal = None
        total_out = Decimal("0")
        total_in = Decimal("0")

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue

        m_row = _BANK_ROW_RE.match(line)
        if m_row:
            try:
                tx_date = parse_roc_or_ad_date(m_row.group(1))
                abstract = m_row.group(2).strip()
                direction = m_row.group(3)
                amt = parse_decimal_amount(m_row.group(4))
                memo = (m_row.group(5) or "").strip()
            except ValueError:
                continue
            if amt <= 0:
                continue
            if direction in ("支出", "提款", "轉出"):
                total_out += amt
                if current_currency == "TWD":
                    combined = f"{abstract} {memo}".strip()
                    cp_acct = _extract_counterparty_account(combined)
                    outflows.append(
                        ParsedTransaction(
                            date=tx_date,
                            posting_date=None,
                            store_name=memo or abstract,
                            amount=amt,
                            currency="TWD",
                            source_type="bank_stmt",
                            bank=bank,
                            counterparty_account=cp_acct,
                        )
                    )
                else:
                    logger.warning(
                        "%s non-TWD outflow skipped (currency=%s)",
                        parser_id,
                        current_currency,
                    )
            else:
                total_in += amt
            continue

        m_open = open_re.search(line)
        if m_open:
            open_bal = parse_decimal_amount(m_open.group(1))
            total_out = Decimal("0")
            total_in = Decimal("0")
            hint_ccy = _detect_currency(line)
            if hint_ccy:
                current_currency = hint_ccy
            continue

        m_close = close_re.search(line)
        if m_close:
            close_val = parse_decimal_amount(m_close.group(1))
            _finalize_subaccount(close_val)
            continue

        # Subaccount header detection (must not be a transaction or balance line)
        hint_ccy = _detect_currency(stripped)
        if hint_ccy and _SUBACCOUNT_HINT_RE.search(stripped):
            current_currency = hint_ccy
            current_label = stripped[:60]

    if not outflows or not checksums:
        log_layout_mismatch(parser_id, text, len(outflows), len(checksums))

    return StatementResult(
        parser_id=parser_id,
        owner=owner,
        statement_period=period,
        transactions=outflows,
        checksums=checksums,
    )
