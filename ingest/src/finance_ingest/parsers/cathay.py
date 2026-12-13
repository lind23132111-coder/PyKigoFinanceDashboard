"""Cathay United Bank (國泰世華銀行) credit card monthly statement PDF text parser."""

from __future__ import annotations

from decimal import Decimal
import re
from typing import Literal

from finance_ingest.parsers.base import (
    AccountChecksum,
    ParsedTransaction,
    StatementResult,
    make_checksum,
    parse_decimal_amount,
    parse_roc_or_ad_date,
    parse_standard_cc_stmt_text,
)

SKIP_CATHAY_RE = re.compile(r"(上期帳單總額|正卡本期消費|附卡本期消費|本期應繳總額|自動扣繳|繳款入帳|轉帳繳款)")


def _parse_cathay_real_cc(text: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult | None:
    """Parse real Cathay United Bank PDF layout (115年1月, 正卡本期消費, MM/DD MM/DD desc amt last4)."""
    if "正卡本期消費" not in text and "您本月消費明細如下" not in text:
        return None

    stmt_year, stmt_month = 2026, 1
    period: str | None = None
    m_roc = re.search(r"信用卡帳單\s+(\d{2,3})\s*年\s*(\d{1,2})\s*月", text)
    if m_roc:
        stmt_year = int(m_roc.group(1)) + 1911
        stmt_month = int(m_roc.group(2))
        period = f"{stmt_year:04d}-{stmt_month:02d}"

    expected_total: Decimal | None = None
    m_tot = re.search(r"正卡本期消費\s+(-?[\d,]+(?:\.\d+)?)", text)
    if m_tot:
        expected_total = parse_decimal_amount(m_tot.group(1))

    row_re = re.compile(
        r"^\s*(\d{2}/\d{2})\s+(\d{2}/\d{2})\s+(.+?)\s+(-?[\d,]+(?:\.\d+)?)\s+(\d{4})(?:\s+(.*))?$"
    )
    txs: list[ParsedTransaction] = []
    in_table = False
    for ln in text.splitlines():
        if "您本月消費明細如下" in ln:
            in_table = True
            continue
        if not in_table:
            continue
        if "-----------------END-----------------" in ln or "正卡本期消費" in ln:
            break
        if SKIP_CATHAY_RE.search(ln):
            continue
        m = row_re.match(ln)
        if not m:
            continue
        mm1, dd1 = map(int, m.group(1).split("/"))
        mm2, dd2 = map(int, m.group(2).split("/"))
        yr1 = stmt_year - 1 if mm1 > stmt_month + 1 else stmt_year
        yr2 = stmt_year - 1 if mm2 > stmt_month + 1 else stmt_year
        try:
            tx_date = parse_roc_or_ad_date(f"{yr1:04d}/{mm1:02d}/{dd1:02d}")
            post_date = parse_roc_or_ad_date(f"{yr2:04d}/{mm2:02d}/{dd2:02d}")
            amount = parse_decimal_amount(m.group(4))
        except ValueError:
            continue
        if amount == 0:
            continue
        store = re.sub(r"\s+", " ", m.group(3)).strip()
        last4 = m.group(5)
        tail = (m.group(6) or "").strip()
        fx_original = None
        m_fx = re.search(r"\b([A-Z]{3})\s+([\d,]+(?:\.\d+)?)", tail)
        if m_fx:
            try:
                fx_original = {"currency": m_fx.group(1), "amount": float(parse_decimal_amount(m_fx.group(2)))}
            except ValueError:
                fx_original = None
        txs.append(
            ParsedTransaction(
                date=tx_date,
                posting_date=post_date,
                store_name=store,
                amount=amount,
                currency="TWD",
                source_type="cc_stmt",
                bank="國泰世華銀行",
                account_or_card_last4=last4,
                fx_original=fx_original,
            )
        )

    checksums: list[AccountChecksum] = []
    if expected_total is not None:
        computed = sum((t.amount for t in txs), Decimal("0"))
        checksums.append(make_checksum("國泰世華信用卡本期新增", "TWD", expected_total, computed))

    return StatementResult(
        parser_id="cathay_cc_stmt",
        owner=owner,
        statement_period=period,
        transactions=txs,
        checksums=checksums,
    )


def parse_cathay_cc_stmt_text(text: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse decrypted Cathay United Bank credit card monthly statement PDF text + verify checksum."""
    real_res = _parse_cathay_real_cc(text, owner=owner)
    if real_res is not None:
        return real_res
    return parse_standard_cc_stmt_text(
        text,
        parser_id="cathay_cc_stmt",
        owner=owner,
        bank="國泰世華銀行",
        checksum_label="國泰世華信用卡本期新增",
    )
