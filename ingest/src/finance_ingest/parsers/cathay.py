"""Cathay United Bank (國泰世華銀行) credit card monthly statement PDF text parser."""

from __future__ import annotations

from typing import Literal

from finance_ingest.parsers.base import StatementResult, parse_standard_cc_stmt_text


def parse_cathay_cc_stmt_text(text: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse decrypted Cathay United Bank credit card monthly statement PDF text + verify checksum."""
    return parse_standard_cc_stmt_text(
        text,
        parser_id="cathay_cc_stmt",
        owner=owner,
        bank="國泰世華銀行",
        checksum_label="國泰世華信用卡本期新增",
    )
