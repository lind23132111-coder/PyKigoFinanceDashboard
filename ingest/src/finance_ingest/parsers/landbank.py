"""Land Bank of Taiwan (土地銀行) digital savings statement PDF text parser."""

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
    parse_multi_subaccount_bank_stmt_text,
    parse_roc_or_ad_date,
)


def _parse_roc_dot_date(raw: str) -> str:
    return parse_roc_or_ad_date(raw.replace(".", "/"))


def _parse_landbank_real_table(text: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult | None:
    """Parse real Land Bank PDF layout: 交易期間：115.11.01 - 115.11.30 & 日期 摘要 支出金額 存入金額 餘額 備註."""
    if "數位存款帳戶交易明細" not in text and "交易期間" not in text:
        return None

    period: str | None = None
    m_per = re.search(r"(\d{2,3})\.(\d{1,2})\.(\d{1,2})\s*-\s*(\d{2,3})\.(\d{1,2})\.(\d{1,2})", text)
    if m_per:
        period = f"{int(m_per.group(4)) + 1911:04d}-{int(m_per.group(5)):02d}"

    acct_last4: str | None = None
    m_acct = re.search(r"數位存帳號[:：]\s*([0-9\s*●]+)\(", text)
    if m_acct:
        digits = re.sub(r"\D+", "", m_acct.group(1))
        if len(digits) >= 4:
            acct_last4 = digits[-4:]

    row_re = re.compile(
        r"^\s*(\d{2,3}\.\d{1,2}\.\d{1,2})\s+(\S+)\s+([\d,]+(?:\.\d+)?)\s+([\d,]+(?:\.\d+)?)\s+([\d,]+(?:\.\d+)?)(?:\s+(.*))?$"
    )
    outflows: list[ParsedTransaction] = []
    prev_bal: Decimal | None = None
    last_bal: Decimal | None = None
    running_ok = True
    matched_any = False

    for ln in text.splitlines():
        m = row_re.match(ln)
        if not m:
            continue
        matched_any = True
        try:
            tx_date = _parse_roc_dot_date(m.group(1))
            abstract = m.group(2).strip()
            out_amt = parse_decimal_amount(m.group(3))
            in_amt = parse_decimal_amount(m.group(4))
            bal = parse_decimal_amount(m.group(5))
            memo = (m.group(6) or "").strip()
        except ValueError:
            continue
        if prev_bal is not None and (prev_bal - out_amt + in_amt) != bal:
            running_ok = False
        prev_bal = bal
        last_bal = bal
        if out_amt > 0:
            desc = f"{abstract} {memo}".strip() if memo else abstract
            outflows.append(
                ParsedTransaction(
                    date=tx_date,
                    posting_date=None,
                    store_name=desc,
                    amount=out_amt,
                    currency="TWD",
                    source_type="bank_stmt",
                    bank="土地銀行",
                    account_or_card_last4=acct_last4,
                )
            )

    if not matched_any:
        return None

    checksums: list[AccountChecksum] = []
    if last_bal is not None:
        computed = last_bal if running_ok else Decimal("-1")
        checksums.append(make_checksum("土地銀行台幣活存餘額", "TWD", last_bal, computed))

    return StatementResult(
        parser_id="landbank_bank_stmt",
        owner=owner,
        statement_period=period,
        transactions=outflows,
        checksums=checksums,
    )


def parse_landbank_bank_stmt_text(text: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse decrypted Land Bank digital account monthly statement PDF text (single/multi subaccounts)."""
    real_res = _parse_landbank_real_table(text, owner=owner)
    if real_res is not None:
        return real_res
    return parse_multi_subaccount_bank_stmt_text(
        text,
        parser_id="landbank_bank_stmt",
        owner=owner,
        bank="土地銀行",
        default_label="土地銀行台幣活存餘額",
    )
