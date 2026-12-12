"""Taipei Fubon Bank (台北富邦銀行) local credit card monthly statement PDF text parser."""

from __future__ import annotations

import re
from typing import Literal

from finance_ingest.parsers.base import StatementResult, parse_standard_cc_stmt_text

_FUBON_MARKER_RE = re.compile(r"台北富邦")
_FUBON_CC_HINT_RE = re.compile(r"(信用卡|對帳單|電子帳單|本期新增)")


def is_fubon_cc_pdf_text(text: str) -> bool:
    """Return True if decrypted PDF text matches Taipei Fubon credit card statement layout."""
    if not text:
        return False
    return bool(_FUBON_MARKER_RE.search(text) and _FUBON_CC_HINT_RE.search(text))


def parse_fubon_cc_stmt_text(text: str, *, owner: Literal["Kigo", "PY"]) -> StatementResult:
    """Parse decrypted Taipei Fubon credit card monthly statement PDF text + verify checksum."""
    return parse_standard_cc_stmt_text(
        text,
        parser_id="fubon_cc_local",
        owner=owner,
        bank="台北富邦銀行",
        checksum_label="台北富邦信用卡本期新增",
    )
