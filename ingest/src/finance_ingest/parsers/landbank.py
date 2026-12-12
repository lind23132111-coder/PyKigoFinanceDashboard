"""Land Bank of Taiwan (土地銀行) digital savings statement PDF text parser."""

from __future__ import annotations

from typing import Literal

from finance_ingest.parsers.base import StatementResult, parse_multi_subaccount_bank_stmt_text


def parse_landbank_bank_stmt_text(text: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse decrypted Land Bank digital account monthly statement PDF text (single/multi subaccounts)."""
    return parse_multi_subaccount_bank_stmt_text(
        text,
        parser_id="landbank_bank_stmt",
        owner=owner,
        bank="土地銀行",
        default_label="土地銀行台幣活存餘額",
    )
