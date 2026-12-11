"""Base parser contracts, date normalization, store normalization, and deterministic fingerprinting."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import hashlib
import re
from typing import Any, Literal
import unicodedata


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


def parse_roc_or_ad_date(raw: str) -> str:
    """Convert ROC (115/12/06, 1151124) or AD (2026/11/24, 2026-11-24, 20261201) date to ISO YYYY-MM-DD."""
    s = unicodedata.normalize("NFKC", str(raw)).strip()
    # YYYY/MM/DD or YYYY-MM-DD
    m = re.match(r"^(\d{4})[/-](\d{1,2})[/-](\d{1,2})$", s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1990 <= y <= 2100 and 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
    # ROC YYY/MM/DD or YYY-MM-DD
    m = re.match(r"^(\d{2,3})[/-](\d{1,2})[/-](\d{1,2})$", s)
    if m:
        y, mo, d = int(m.group(1)) + 1911, int(m.group(2)), int(m.group(3))
        if 1990 <= y <= 2100 and 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
    # Compact YYYYMMDD
    m = re.match(r"^(\d{4})(\d{2})(\d{2})$", s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1990 <= y <= 2100 and 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
    # Compact ROC YYYMMDD
    m = re.match(r"^(\d{3})(\d{2})(\d{2})$", s)
    if m:
        y, mo, d = int(m.group(1)) + 1911, int(m.group(2)), int(m.group(3))
        if 1990 <= y <= 2100 and 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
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
