"""Ministry of Finance (財政部) monthly cloud e-invoice pipe-delimited UTF-8 parser."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from typing import Literal

from finance_ingest.parsers.base import (
    ParsedTransaction,
    StatementResult,
    parse_decimal_amount,
    parse_roc_or_ad_date,
)


def parse_mof_einvoice_bytes(raw_bytes: bytes, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse MOF `|` separated UTF-8 file containing M (header) and D (detail) rows."""
    text = raw_bytes.decode("utf-8-sig", errors="replace")
    headers: list[dict] = []
    details_by_inv: dict[str, list[dict]] = defaultdict(list)

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        cols = [c.strip() for c in line.split("|")]
        if not cols:
            continue

        row_type = cols[0].upper()
        if row_type == "M" and len(cols) >= 9:
            inv_date_raw = cols[3]
            store_name = cols[5] or "未知商店"
            inv_num = cols[6]
            total_raw = cols[7]
            status = cols[8]
            try:
                iso_date = parse_roc_or_ad_date(inv_date_raw)
                amount = parse_decimal_amount(total_raw)
            except ValueError:
                continue
            if amount == 0:
                continue
            headers.append({
                "date": iso_date,
                "store_name": store_name,
                "einvoice_id": inv_num,
                "amount": amount,
                "is_voided": "作廢" in status,
            })
        elif row_type == "D" and len(cols) >= 4:
            inv_num = cols[1]
            try:
                subtotal = float(parse_decimal_amount(cols[2]))
            except ValueError:
                subtotal = 0.0
            item_name = cols[3]
            if inv_num and item_name:
                details_by_inv[inv_num].append({"name": item_name, "subtotal": subtotal})

    txs: list[ParsedTransaction] = []
    period: str | None = None
    for h in headers:
        if period is None:
            period = h["date"][:7]
        inv_id = h["einvoice_id"]
        txs.append(
            ParsedTransaction(
                date=h["date"],
                posting_date=None,
                store_name=h["store_name"],
                amount=Decimal(h["amount"]),
                currency="TWD",
                source_type="mof_einvoice",
                bank=None,
                account_or_card_last4=None,
                einvoice_id=inv_id,
                items=details_by_inv.get(inv_id, []),
                fx_original=None,
                raw_category_hint=None,
                counterparty_account=None,
                counterparty_name=None,
                raw_flags={"is_voided": h["is_voided"]},
            )
        )

    return StatementResult(
        parser_id="mof_einvoice",
        owner=owner,
        statement_period=period,
        transactions=txs,
        checksums=[],
    )
