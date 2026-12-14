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


def _match_owner_target(
    tx: ParsedTransaction,
    accounts: AccountsConfig,
) -> tuple[str | None, str | None]:
    """Return (matched_owner, reason) if tx targets a known non-mortgage account or official holder name."""
    cp_name = (tx.counterparty_name or "").strip()
    if cp_name:
        for owner_key, owner_cfg in accounts.owners.items():
            for name in owner_cfg.masked_names:
                if name.strip() and cp_name == name.strip():
                    return owner_key, "holder_name_transfer"

    raw_cp = tx.counterparty_account or ""
    cp_bank: str | None = None
    cp_acct_raw = raw_cp
    if ":" in raw_cp:
        maybe_bank, rest = raw_cp.split(":", 1)
        if maybe_bank.strip().isdigit():
            cp_bank = maybe_bank.strip()
            cp_acct_raw = rest

    cp_digits = _extract_digits(cp_acct_raw)
    if cp_digits:
        for owner_key, owner_cfg in accounts.owners.items():
            for acc in owner_cfg.own_accounts:
                if acc.role == "mortgage":
                    # Shared mortgage loan accounts represent real housing outflow, not internal transfers
                    continue
                if not acc.last4 or acc.last4 == "0000":
                    continue
                bank_ok = (
                    (not acc.bank_code)
                    or (cp_bank == acc.bank_code)
                    or (cp_bank is None and cp_digits.startswith(acc.bank_code))
                )
                if not bank_ok:
                    continue
                if len(acc.last4) >= 4 and cp_digits.endswith(acc.last4):
                    return owner_key, f"account_transfer:{acc.bank_code}-{acc.last4}"
                if acc.prefix and len(acc.last4) >= 2:
                    norm_digits = cp_digits.lstrip("0")
                    norm_prefix = acc.prefix.lstrip("0")
                    if norm_prefix and (cp_digits.startswith(acc.prefix) or norm_digits.startswith(norm_prefix)) and cp_digits.endswith(acc.last4):
                        return owner_key, f"account_transfer:{acc.bank_code}-{acc.prefix}...{acc.last4}"

    return None, None


def classify_transfer(
    tx: ParsedTransaction,
    accounts: AccountsConfig,
    *,
    owner: str | None = None,
) -> tuple[str, str | None, str | None]:
    """Classify a transaction as ('expense' | 'self_transfer' | 'couple_settlement', reason, partner_owner)."""
    if tx.source_type not in ("bank_tx", "bank_stmt"):
        return "expense", None, None

    if tx.raw_flags.get("is_credit_card_payment"):
        return "self_transfer", "credit_card_payment", None

    if SECURITIES_RE.search(tx.store_name):
        return "self_transfer", "securities_settlement", None

    # Check exact partner / self account match BEFORE memo-based CARD_PAYMENT_RE
    # so couple transfers with memos like "大戶卡費" route to couple_settlement rather than self card-pay.
    matched_owner, match_reason = _match_owner_target(tx, accounts)
    if matched_owner is not None:
        if owner and matched_owner != owner:
            return "couple_settlement", f"couple_{match_reason}", matched_owner
        return "self_transfer", f"own_{match_reason}", None

    if CARD_PAYMENT_RE.search(tx.store_name):
        return "self_transfer", "credit_card_payment", None

    return "expense", None, None


def is_non_expense_transaction(tx: ParsedTransaction, accounts: AccountsConfig) -> tuple[bool, str | None]:
    """Return (True, reason) if a bank transfer/statement debit is an internal transfer or non-expense."""
    disposition, reason, _ = classify_transfer(tx, accounts, owner=None)
    if disposition != "expense":
        return True, reason
    return False, None


def partition_transactions(
    transactions: list[ParsedTransaction],
    accounts: AccountsConfig,
    *,
    owner: str,
) -> tuple[
    list[ParsedTransaction],
    list[tuple[ParsedTransaction, str]],
    list[tuple[ParsedTransaction, str, str]],
]:
    """Partition transactions into (real_expenses, self_skips, couple_settlements)."""
    kept: list[ParsedTransaction] = []
    self_skips: list[tuple[ParsedTransaction, str]] = []
    couple_settlements: list[tuple[ParsedTransaction, str, str]] = []
    for tx in transactions:
        disp, reason, partner = classify_transfer(tx, accounts, owner=owner)
        if disp == "couple_settlement" and partner and reason:
            couple_settlements.append((tx, reason, partner))
        elif disp == "self_transfer" and reason:
            self_skips.append((tx, reason))
        else:
            kept.append(tx)
    return kept, self_skips, couple_settlements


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
