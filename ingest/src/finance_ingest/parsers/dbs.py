"""DBS Taiwan (星展銀行) credit card monthly statement PDF text parser."""

from __future__ import annotations

from typing import Literal

from finance_ingest.parsers.base import StatementResult, parse_standard_cc_stmt_text


def parse_dbs_cc_stmt_text(text: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse decrypted DBS Taiwan credit card monthly statement PDF text + verify checksum."""
    return parse_standard_cc_stmt_text(
        text,
        parser_id="dbs_cc_stmt",
        owner=owner,
        bank="星展銀行",
        checksum_label="星展信用卡本期新增",
    )
