"""SinoPac (永豐銀行) parsers: instant card alert, DAWHO transfer, CC monthly PDF, bank monthly PDF."""

from __future__ import annotations

from decimal import Decimal
import re
from typing import Literal
from bs4 import BeautifulSoup

from finance_ingest.parsers.base import (
    AccountChecksum,
    ParsedTransaction,
    StatementResult,
    make_checksum,
    parse_decimal_amount,
    parse_roc_or_ad_date,
)

SKIP_CC_LINE_RE = re.compile(
    r"(前期未繳|上期應繳|本期已繳|自動扣繳|繳款入帳|轉帳繳款|未到期分期|分期未到期)"
)
INSTALLMENT_RE = re.compile(r"第\s*(\d+\s*/\s*\d+)\s*期")


def _html_to_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["style", "script"]):
        tag.decompose()
    return re.sub(r"\s+", " ", soup.get_text(" ")).strip()


def parse_sinopac_cc_instant_html(html: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse SinoPac CardAuthService HTML notification."""
    text = _html_to_text(html)
    m = re.search(
        r"末四碼\s*(\d{4})\s*於\s*(\d{4}[-/]\d{1,2}[-/]\d{1,2})\s+\d{1,2}:\d{2}\s*消費(?:台幣|新台幣|NT\$?)\s*([\d,]+(?:\.\d+)?)\s*[，,]\s*商店名稱[:：]\s*([^，,。]+)",
        text,
    )
    txs: list[ParsedTransaction] = []
    period: str | None = None
    if m:
        last4, date_raw, amt_raw, store_raw = m.group(1), m.group(2), m.group(3), m.group(4).strip()
        iso_date = parse_roc_or_ad_date(date_raw)
        amount = parse_decimal_amount(amt_raw)
        period = iso_date[:7]
        if amount != 0:
            txs.append(
                ParsedTransaction(
                    date=iso_date,
                    posting_date=None,
                    store_name=store_raw,
                    amount=amount,
                    currency="TWD",
                    source_type="cc_instant",
                    bank="永豐銀行",
                    account_or_card_last4=last4,
                )
            )
    return StatementResult(parser_id="sinopac_cc_instant", owner=owner, statement_period=period, transactions=txs)


def parse_sinopac_dawho_tx_html(html: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse SinoPac DAWHO instant transfer HTML table."""
    soup = BeautifulSoup(html, "html.parser")
    kv: dict[str, str] = {}
    for tr in soup.find_all("tr"):
        cells = tr.find_all(["th", "td"])
        if len(cells) >= 2:
            k = re.sub(r"\s+", "", cells[0].get_text(" "))
            v = re.sub(r"\s+", " ", cells[1].get_text(" ")).strip()
            kv[k] = v

    date_raw = kv.get("交易日期") or kv.get("交易時間") or ""
    if not date_raw:
        m_seq = re.search(r"交易序號[:：]\s*(\d{8})", soup.get_text(" "))
        if m_seq:
            date_raw = m_seq.group(1)

    amt_raw = kv.get("轉出金額") or kv.get("交易金額") or ""
    txs: list[ParsedTransaction] = []
    period: str | None = None
    if date_raw and amt_raw:
        m_date = re.search(r"(\d{4}[/-]\d{1,2}[/-]\d{1,2}|\d{8})", date_raw)
        if m_date:
            iso_date = parse_roc_or_ad_date(m_date.group(1))
            amount = parse_decimal_amount(amt_raw)
            period = iso_date[:7]
            cp_name = kv.get("收款對象戶名") or kv.get("轉入戶名") or None
            cp_acc = re.sub(r"[^0-9]+", "", kv.get("轉入帳號") or "") or None
            memo = kv.get("轉帳說明-給自己") or kv.get("轉帳說明-給對方") or cp_name or "永豐DAWHO轉帳"
            if amount != 0:
                txs.append(
                    ParsedTransaction(
                        date=iso_date,
                        posting_date=None,
                        store_name=memo,
                        amount=amount,
                        currency="TWD",
                        source_type="bank_tx",
                        bank="永豐銀行",
                        counterparty_account=cp_acc,
                        counterparty_name=cp_name,
                    )
                )

    return StatementResult(parser_id="sinopac_dawho_tx", owner=owner, statement_period=period, transactions=txs)


def _extract_period_from_text(text: str) -> str | None:
    m = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月", text)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}"
    m = re.search(r"(\d{2,3})\s*年\s*(\d{1,2})\s*月", text)
    if m:
        return f"{int(m.group(1)) + 1911:04d}-{int(m.group(2)):02d}"
    return None


def parse_sinopac_cc_stmt_text(text: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse decrypted SinoPac credit card monthly statement PDF text + verify new charges checksum."""
    period = _extract_period_from_text(text)
    expected_total: Decimal | None = None
    m_tot = re.search(r"(?:本期新增款項|本期新增消費|本期消費合計|本期應繳總金額)[^\d\-]*(-?[\d,]+(?:\.\d+)?)", text)
    if m_tot:
        expected_total = parse_decimal_amount(m_tot.group(1))

    txs: list[ParsedTransaction] = []
    line_re = re.compile(
        r"^\s*(\d{2,4}[/-]\d{1,2}[/-]\d{1,2})\s+(\d{2,4}[/-]\d{1,2}[/-]\d{1,2})\s+(.+?)\s+(-?[\d,]+(?:\.\d+)?)\s*$"
    )

    in_unbilled_installment_table = False
    for line in text.splitlines():
        if "未到期分期" in line:
            in_unbilled_installment_table = True
            continue
        if in_unbilled_installment_table:
            continue
        if SKIP_CC_LINE_RE.search(line):
            continue
        m = line_re.match(line)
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
        inst_m = INSTALLMENT_RE.search(store)
        txs.append(
            ParsedTransaction(
                date=tx_date,
                posting_date=post_date,
                store_name=store,
                amount=amount,
                currency="TWD",
                source_type="cc_stmt",
                bank="永豐銀行",
                raw_flags={"is_installment": inst_m.group(1).replace(" ", "") if inst_m else None},
            )
        )

    checksums: list[AccountChecksum] = []
    if expected_total is not None:
        computed = sum((t.amount for t in txs), Decimal("0"))
        checksums.append(make_checksum("永豐信用卡本期新增", "TWD", expected_total, computed))

    return StatementResult(
        parser_id="sinopac_cc_stmt",
        owner=owner,
        statement_period=period,
        transactions=txs,
        checksums=checksums,
    )


def parse_sinopac_bank_stmt_text(text: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse decrypted SinoPac consolidated checking statement PDF text + verify balance checksum before filtering."""
    period = _extract_period_from_text(text)
    m_open = re.search(r"(?:期初餘額|上期結餘)[^\d\-]*(-?[\d,]+(?:\.\d+)?)", text)
    m_close = re.search(r"(?:期末餘額|本期結餘)[^\d\-]*(-?[\d,]+(?:\.\d+)?)", text)
    open_bal = parse_decimal_amount(m_open.group(1)) if m_open else None
    close_bal = parse_decimal_amount(m_close.group(1)) if m_close else None

    outflows: list[ParsedTransaction] = []
    total_out = Decimal("0")
    total_in = Decimal("0")

    row_re = re.compile(
        r"^\s*(\d{2,4}[/-]\d{1,2}[/-]\d{1,2})\s+(.+?)\s+(支出|存入|提款|轉出|轉入)\s+([\d,]+(?:\.\d+)?)\s+餘額\s+[\d,]+(?:\.\d+)?(?:\s+(.*))?$"
    )
    for line in text.splitlines():
        m = row_re.match(line)
        if not m:
            continue
        try:
            tx_date = parse_roc_or_ad_date(m.group(1))
            abstract = m.group(2).strip()
            direction = m.group(3)
            amt = parse_decimal_amount(m.group(4))
            memo = (m.group(5) or "").strip()
        except ValueError:
            continue
        if amt <= 0:
            continue
        if direction in ("支出", "提款", "轉出"):
            total_out += amt
            desc = memo or abstract
            outflows.append(
                ParsedTransaction(
                    date=tx_date,
                    posting_date=None,
                    store_name=desc,
                    amount=amt,
                    currency="TWD",
                    source_type="bank_stmt",
                    bank="永豐銀行",
                )
            )
        else:
            total_in += amt

    checksums: list[AccountChecksum] = []
    if open_bal is not None and close_bal is not None:
        computed_close = open_bal - total_out + total_in
        checksums.append(make_checksum("永豐台幣活存餘額", "TWD", close_bal, computed_close))

    return StatementResult(
        parser_id="sinopac_bank_stmt",
        owner=owner,
        statement_period=period,
        transactions=outflows,
        checksums=checksums,
    )
