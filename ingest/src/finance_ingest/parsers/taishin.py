"""Taishin Bank (台新銀行) credit card monthly statement PDF text parser."""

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
)

SKIP_TAISHIN_LINE_RE = re.compile(r"(前期未繳|上期應繳|本期已繳|自動扣繳|繳款入帳|轉帳繳款|未到期分期)")
INSTALLMENT_RE = re.compile(r"第\s*(\d+\s*/\s*\d+)\s*期")


def parse_taishin_cc_stmt_text(text: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse decrypted Taishin credit card monthly statement PDF text + verify checksum."""
    m_p = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月", text)
    period = f"{int(m_p.group(1)):04d}-{int(m_p.group(2)):02d}" if m_p else None

    expected_total: Decimal | None = None
    m_tot = re.search(r"(?:本期新增消費|本期新增款項|本期消費總計)[^\d\-]*(-?[\d,]+(?:\.\d+)?)", text)
    if m_tot:
        expected_total = parse_decimal_amount(m_tot.group(1))

    txs: list[ParsedTransaction] = []
    line_re = re.compile(
        r"^\s*(\d{2,4}[/-]\d{1,2}[/-]\d{1,2})\s+(\d{2,4}[/-]\d{1,2}[/-]\d{1,2})\s+(.+?)\s+(-?[\d,]+(?:\.\d+)?)\s*$"
    )
    in_unbilled = False
    for line in text.splitlines():
        if "未到期分期" in line:
            in_unbilled = True
            continue
        if in_unbilled or SKIP_TAISHIN_LINE_RE.search(line):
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
                bank="台新銀行",
                raw_flags={"is_installment": inst_m.group(1).replace(" ", "") if inst_m else None},
            )
        )

    checksums: list[AccountChecksum] = []
    if expected_total is not None:
        computed = sum((t.amount for t in txs), Decimal("0"))
        checksums.append(make_checksum("台新信用卡本期新增", "TWD", expected_total, computed))

    return StatementResult(
        parser_id="taishin_cc_stmt",
        owner=owner,
        statement_period=period,
        transactions=txs,
        checksums=checksums,
    )
