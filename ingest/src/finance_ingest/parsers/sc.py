"""Standard Chartered Taiwan (渣打銀行) parsers: instant TWD transfer HTML + consolidated statement PDF."""

from __future__ import annotations

from decimal import Decimal
import re
from typing import Literal
from bs4 import BeautifulSoup

from finance_ingest.parsers.base import (
    AccountChecksum,
    ParsedTransaction,
    StatementResult,
    log_layout_mismatch,
    make_checksum,
    parse_decimal_amount,
    parse_roc_or_ad_date,
    parse_standard_cc_stmt_text,
)


def parse_sc_transfer_tx_html(html: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse Standard Chartered online banking TWD transfer HTML notification."""
    soup = BeautifulSoup(html, "html.parser")
    kv: dict[str, str] = {}
    for tr in soup.find_all("tr"):
        tds = tr.find_all("td")
        if len(tds) >= 2:
            k = re.sub(r"[\s：:]+", "", tds[0].get_text(" "))
            v = re.sub(r"\s+", " ", tds[1].get_text(" ")).strip()
            if k:
                kv[k] = v

    date_raw = kv.get("交易時間") or kv.get("日期與週期") or ""
    amt_raw = kv.get("轉帳金額") or ""
    txs: list[ParsedTransaction] = []
    period: str | None = None

    if date_raw and amt_raw:
        m_date = re.search(r"(\d{4}[/-]\d{1,2}[/-]\d{1,2})", date_raw)
        if m_date:
            try:
                iso_date = parse_roc_or_ad_date(m_date.group(1))
                amount = parse_decimal_amount(amt_raw)
            except ValueError:
                return StatementResult(parser_id="sc_transfer_tx", owner=owner, statement_period=None, transactions=[])
            period = iso_date[:7]
            bank_code = kv.get("台幣轉入銀行") or kv.get("轉入銀行") or ""
            in_acc = kv.get("台幣轉入帳號") or ""
            cp_acc = f"{bank_code}:{in_acc}" if bank_code and in_acc else (in_acc or None)
            cp_name = kv.get("轉入戶名") or None
            memo = kv.get("附言欄") or cp_name or "渣打網銀轉帳"
            out_acc = kv.get("台幣轉出帳號") or ""
            last4 = out_acc[-4:] if len(out_acc) >= 4 else None
            if amount != 0:
                txs.append(
                    ParsedTransaction(
                        date=iso_date,
                        posting_date=None,
                        store_name=memo,
                        amount=amount,
                        currency="TWD",
                        source_type="bank_tx",
                        bank="渣打銀行",
                        account_or_card_last4=last4,
                        counterparty_account=cp_acc,
                        counterparty_name=cp_name,
                    )
                )

    return StatementResult(parser_id="sc_transfer_tx", owner=owner, statement_period=period, transactions=txs)


def parse_sc_bank_stmt_text(text: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse decrypted Standard Chartered consolidated monthly statement PDF text + verify balance checksum."""
    period: str | None = None
    m_p = re.search(r"(\d{2,3})\s*年\s*(\d{1,2})\s*月", text)
    if m_p:
        period = f"{int(m_p.group(1)) + 1911:04d}-{int(m_p.group(2)):02d}"
    else:
        m_ad = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月", text)
        if m_ad:
            period = f"{int(m_ad.group(1)):04d}-{int(m_ad.group(2)):02d}"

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
            outflows.append(
                ParsedTransaction(
                    date=tx_date,
                    posting_date=None,
                    store_name=memo or abstract,
                    amount=amt,
                    currency="TWD",
                    source_type="bank_stmt",
                    bank="渣打銀行",
                )
            )
        else:
            total_in += amt

    checksums: list[AccountChecksum] = []
    if open_bal is not None and close_bal is not None:
        computed_close = open_bal - total_out + total_in
        checksums.append(make_checksum("渣打台幣活存餘額", "TWD", close_bal, computed_close))

    if not outflows or not checksums:
        log_layout_mismatch("sc_bank_stmt", text, len(outflows), len(checksums))

    return StatementResult(
        parser_id="sc_bank_stmt",
        owner=owner,
        statement_period=period,
        transactions=outflows,
        checksums=checksums,
    )


def parse_sc_cc_stmt_text(text: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse decrypted Standard Chartered credit card monthly statement PDF text."""
    return parse_standard_cc_stmt_text(
        text,
        parser_id="sc_cc_stmt",
        owner=owner,
        bank="渣打銀行",
        checksum_label="渣打信用卡本期新增",
    )
