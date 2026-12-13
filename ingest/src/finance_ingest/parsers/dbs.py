"""DBS Taiwan (星展銀行) credit card monthly statement PDF text parser."""

from __future__ import annotations

from decimal import Decimal
import re
from typing import Literal

from finance_ingest.parsers.base import (
    StatementResult,
    make_checksum,
    parse_decimal_amount,
    parse_standard_cc_stmt_text,
)


def parse_dbs_cc_stmt_text(text: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse decrypted DBS Taiwan credit card monthly statement PDF text + verify checksum."""
    res = parse_standard_cc_stmt_text(
        text,
        parser_id="dbs_cc_stmt",
        owner=owner,
        bank="星展銀行",
        checksum_label="星展信用卡本期新增",
    )
    # Real DBS PDF page-1 summary row has 5 positional figures under 帳務明細:
    #   <上期應繳> <本期繳款/退貨> <本期新增消費> <本期應繳總額> <最低應繳金額>
    # When no label precedes those 5 numbers, extract column #3 (本期新增消費) as expected_total.
    if not res.checksums and "帳務明細" in text and "您本期的消費明細如下" in text:
        m_five = re.search(
            r"帳務明細.*?^\s*(-?[\d,]+)\s+(-?[\d,]+)\s+(-?[\d,]+)\s+(-?[\d,]+)\s+(-?[\d,]+)\s*$",
            text,
            re.MULTILINE | re.DOTALL,
        )
        if m_five:
            expected_new = parse_decimal_amount(m_five.group(3))
            computed = sum((t.amount for t in res.transactions), Decimal("0"))
            res.checksums.append(make_checksum("星展信用卡本期新增", "TWD", expected_new, computed))
    return res
