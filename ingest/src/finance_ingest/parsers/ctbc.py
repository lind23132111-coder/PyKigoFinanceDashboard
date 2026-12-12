"""CTBC Bank (中國信託銀行) mortgage event parser & recurring mortgage generator."""

from __future__ import annotations

import calendar
from datetime import date
from decimal import Decimal
import re
from typing import Literal
from bs4 import BeautifulSoup

from finance_ingest.config import RecurringRule
from finance_ingest.parsers.base import (
    ParsedTransaction,
    StatementResult,
    parse_decimal_amount,
    parse_roc_or_ad_date,
)


def parse_ctbc_mortgage_event_html(html: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse CTBC mortgage insurance auto-debit event HTML; return 0 tx for rate/disbursement notices."""
    soup = BeautifulSoup(html or "", "html.parser")
    for tag in soup(["style", "script"]):
        tag.decompose()
    text = re.sub(r"\s+", " ", soup.get_text(" ")).strip()

    m = re.search(
        r"於\s*(\d{2,4}[/-]\d{1,2}[/-]\d{1,2})\s*自貸款自動扣繳帳戶扣繳保費\s*(?:NT\$|TWD|新台幣|\$)?\s*([\d,]+(?:\.\d+)?)\s*完成",
        text,
    )
    txs: list[ParsedTransaction] = []
    period: str | None = None
    if m:
        try:
            iso_date = parse_roc_or_ad_date(m.group(1))
            amount = parse_decimal_amount(m.group(2))
            period = iso_date[:7]
            if amount != 0:
                txs.append(
                    ParsedTransaction(
                        date=iso_date,
                        posting_date=None,
                        store_name="中國信託房貸火險地震險保費",
                        amount=amount,
                        currency="TWD",
                        source_type="bank_tx",
                        bank="中國信託銀行",
                    )
                )
        except ValueError:
            pass

    return StatementResult(
        parser_id="ctbc_mortgage",
        owner=owner,
        statement_period=period,
        transactions=txs,
    )


def generate_recurring_mortgage_transactions(
    rule: RecurringRule,
    *,
    as_of_date: date | None = None,
) -> list[StatementResult]:
    """Generate monthly StatementResults for an enabled recurring mortgage rule up to as_of_date."""
    if not rule.enabled or Decimal(str(rule.amount)) <= 0:
        return []
    if rule.owner not in ("Kigo", "PY"):
        raise ValueError(f"Unsupported recurring rule owner: {rule.owner!r}")
    owner_lit: Literal["Kigo", "PY"] = "PY" if rule.owner == "PY" else "Kigo"

    as_of = as_of_date or date.today()
    start_parts = rule.start_month.split("-", 1)
    y, m = int(start_parts[0]), int(start_parts[1])
    end_ym = (as_of.year, as_of.month)

    results: list[StatementResult] = []
    amount_dec = Decimal(str(rule.amount))

    while (y, m) <= end_ym:
        max_day = calendar.monthrange(y, m)[1]
        clamped_day = min(max(1, rule.day_of_month), max_day)
        tx_date = date(y, m, clamped_day)
        if tx_date <= as_of:
            ym = f"{y:04d}-{m:02d}"
            results.append(
                StatementResult(
                    parser_id=rule.id,
                    owner=owner_lit,
                    statement_period=ym,
                    transactions=[
                        ParsedTransaction(
                            date=tx_date.isoformat(),
                            posting_date=None,
                            store_name=rule.store_name,
                            amount=amount_dec,
                            currency="TWD",
                            source_type="recurring",
                            bank="中國信託銀行",
                            raw_flags={
                                "rule_id": rule.id,
                                "paid_for": rule.paid_for,
                                "category": rule.category,
                                "goal_name": rule.goal_name,
                            },
                        )
                    ],
                    checksums=[],
                )
            )
        if m == 12:
            y += 1
            m = 1
        else:
            m += 1

    return results
