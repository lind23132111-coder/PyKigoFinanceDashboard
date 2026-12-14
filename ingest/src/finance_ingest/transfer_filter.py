"""Filter own-account internal transfers, credit card bill payments, and securities settlements."""

from __future__ import annotations

import re
from finance_ingest.config import AccountsConfig
from finance_ingest.parsers.base import ParsedTransaction

CARD_PAYMENT_RE = re.compile(
    r"(信用卡費|卡費|信用卡自動扣繳|繳納信用卡款|信用卡扣款|信用卡繳款|/CCP/|"
    r"(?:聯邦|台新|永豐|台北富邦|富邦|國泰世華?|滙豐|匯豐|渣打|星展|玉山|中信|中國信託)信用卡(?:\s|$|繳|扣|帳))",
    re.IGNORECASE,
)
SECURITIES_RE = re.compile(
    r"(證券交割|國泰證券|國泰綜合證券|元大證券|複委託|定期定額(?:基金|etf)|交割款)",
    re.IGNORECASE,
)


def _extract_digits(raw: str | None) -> str:
    if not raw:
        return ""
    return re.sub(r"\D+", "", raw)


def is_non_expense_transaction(tx: ParsedTransaction, accounts: AccountsConfig) -> tuple[bool, str | None]:
    """Return (True, reason) if a bank transfer/statement debit is an internal transfer or non-expense."""
    if tx.source_type not in ("bank_tx", "bank_stmt"):
        return False, None

    if tx.raw_flags.get("is_credit_card_payment") or CARD_PAYMENT_RE.search(tx.store_name):
        return True, "credit_card_payment"

    if SECURITIES_RE.search(tx.store_name):
        return True, "securities_settlement"

    # Collect all couple own-account patterns and masked names
    all_masked_names: set[str] = set()
    own_acct_patterns: list[tuple[str, str, str]] = []
    for owner_cfg in accounts.owners.values():
        for name in owner_cfg.masked_names:
            if name.strip():
                all_masked_names.add(name.strip())
        for acc in owner_cfg.own_accounts:
            if acc.role == "mortgage":
                # Shared mortgage loan accounts represent real housing outflow, not internal self-transfers
                continue
            if acc.last4 and acc.last4 != "0000":
                own_acct_patterns.append((acc.bank_code, acc.prefix, acc.last4))

    cp_name = (tx.counterparty_name or "").strip()
    if cp_name and cp_name in all_masked_names:
        return True, "own_holder_name_transfer"

    raw_cp = tx.counterparty_account or ""
    # Split optional "<bank_code>:<account>" prefix cleanly
    cp_bank: str | None = None
    cp_acct_raw = raw_cp
    if ":" in raw_cp:
        maybe_bank, rest = raw_cp.split(":", 1)
        if maybe_bank.strip().isdigit():
            cp_bank = maybe_bank.strip()
            cp_acct_raw = rest

    cp_digits = _extract_digits(cp_acct_raw)
    if cp_digits:
        for bank_code, prefix, suffix in own_acct_patterns:
            bank_ok = (not bank_code) or (cp_bank == bank_code) or (cp_bank is None and cp_digits.startswith(bank_code))
            if not bank_ok:
                continue
            if len(suffix) >= 4 and cp_digits.endswith(suffix):
                return True, f"own_account_transfer:{bank_code}-{suffix}"
            if prefix and len(suffix) >= 2 and cp_digits.startswith(prefix) and cp_digits.endswith(suffix):
                return True, f"own_account_transfer:{bank_code}-{prefix}...{suffix}"

    return False, None


def filter_non_expenses(
    transactions: list[ParsedTransaction],
    accounts: AccountsConfig,
) -> tuple[list[ParsedTransaction], list[tuple[ParsedTransaction, str]]]:
    """Partition transactions into (real_expenses, skipped_with_reason)."""
    kept: list[ParsedTransaction] = []
    skipped: list[tuple[ParsedTransaction, str]] = []
    for tx in transactions:
        skip, reason = is_non_expense_transaction(tx, accounts)
        if skip and reason:
            skipped.append((tx, reason))
        else:
            kept.append(tx)
    return kept, skipped
