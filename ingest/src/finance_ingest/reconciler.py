"""Bidirectional hybrid reconciliation engine (provisional <-> monthly statement <-> MOF e-invoice)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
import itertools
import re
from typing import Any
from rapidfuzz import fuzz

from finance_ingest.config import RulesConfig
from finance_ingest.parsers.base import (
    ParsedTransaction,
    build_recurring_fingerprint,
    compute_fingerprint,
    normalize_store_name,
)

SOURCE_PRIORITY = {
    "cc_instant": 1,
    "bank_tx": 1,
    "cc_stmt": 2,
    "bank_stmt": 2,
    "mof_einvoice": 3,
    "recurring": 4,
}


@dataclass
class ExistingExpense:
    id: str
    date: str
    store_name: str
    amount: Decimal
    paid_by: str
    is_reviewed: bool
    einvoice_id: str | None
    reconciliation_status: str
    metadata: dict[str, Any] = field(default_factory=dict)
    paid_for: str = "Both"
    is_duplicate: bool = False


@dataclass
class ReconciliationPlan:
    inserts: list[dict[str, Any]] = field(default_factory=list)
    reconciles: list[dict[str, Any]] = field(default_factory=list)


def sort_sources_for_processing(sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Enforce deterministic (source_date ASC, priority ASC) ordering."""
    return sorted(
        sources,
        key=lambda s: (
            str(s.get("source_date") or ""),
            SOURCE_PRIORITY.get(str(s.get("source_type") or ""), 99),
        ),
    )


def _date_diff_days(d1: str, d2: str) -> int:
    return abs((date.fromisoformat(d1) - date.fromisoformat(d2)).days)


def _same_sign(a: Decimal, b: Decimal) -> bool:
    return (a > 0 and b > 0) or (a < 0 and b < 0)


TW_ACQUIRER_PREFIX_RE = re.compile(
    r"^(?:連支|連加|全支付|街口|悠遊付|一卡通|聯信|優步|優食|a-)\s*[＊*－\-:：]\s*",
    re.IGNORECASE,
)
TW_LEGAL_SUFFIX_RE = re.compile(
    r"(?:股份有限公司.*$|有限公司.*$|第[一二三四五六七八九十百○〇0-9]+分公司.*$|分公司.*$|營業所.*$)"
)
TW_TRAILING_NOISE_RE = re.compile(
    r"(?:\b[goa]\d{4}\b|\btaichu(?:ng)?\b|\btaipei\b|\bmiaoli\b|\bkaohsi(?:ung)?\b|\btainan\b|\bhsinchu\b|\bnew\s*ta\w*\b|/tw|\btw\b)",
    re.IGNORECASE,
)
NON_MERGEABLE_FEE_RE = re.compile(r"(國外交易服務費|國外交易手續費|循環利息|違約金|回饋|利息)")
GENERIC_PLACEHOLDER_RE = re.compile(
    r"^(?:滙豐刷卡消費|匯豐刷卡消費|渣打活存支出|渣打網銀轉帳|網路|網路刷卡|line\s*pay|藍新|街口支付|全支付|綠界|ecpay)[\s\-－＊*]*$",
    re.IGNORECASE,
)
INSTALLMENT_SLASH_RE = re.compile(r"第?\s*(\d+)\s*/\s*(\d+)\s*期")
INSTALLMENT_DASH_RE = re.compile(r"(\d+)\s*[-－]\s*(\d+)\s*期")
UBER_EATS_CC_RE = re.compile(r"(?:優步|優食|uber\s*\*?\s*eats)", re.IGNORECASE)
UBER_TAXI_EXCLUDE_RE = re.compile(r"(?:trip|車隊|衛星車|taxi|皇冠|飛狗|中天|永保)", re.IGNORECASE)
UBER_EATS_FEE_INV_RE = re.compile(r"優食台灣")


def _has_cjk(text: str | None) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text or ""))


def _extract_installment(store_name: str, explicit: Any = None) -> str | None:
    if isinstance(explicit, str) and explicit.strip():
        s = explicit.strip()
        m_norm = re.match(r"^0*(\d+)\s*/\s*0*(\d+)$", s)
        if m_norm:
            return f"{int(m_norm.group(1))}/{int(m_norm.group(2))}"
        return s
    m_sl = INSTALLMENT_SLASH_RE.search(store_name or "")
    if m_sl:
        return f"{int(m_sl.group(1))}/{int(m_sl.group(2))}"
    m_da = INSTALLMENT_DASH_RE.search(store_name or "")
    if m_da:
        # SinoPac format "6- 4 期" => total=6, current=4 => normalize to "4/6"
        return f"{int(m_da.group(2))}/{int(m_da.group(1))}"
    return None


def _is_uber_eats_cc_charge(store_name: str | None) -> bool:
    s = (store_name or "").strip()
    if not s:
        return False
    return bool(UBER_EATS_CC_RE.search(s)) and not bool(UBER_TAXI_EXCLUDE_RE.search(s))


def _is_uber_eats_fee_invoice(store_name: str | None) -> bool:
    return bool(UBER_EATS_FEE_INV_RE.search(store_name or ""))


def _is_generic_store_name(name: str | None) -> bool:
    s = (name or "").strip()
    if not s:
        return True
    return bool(GENERIC_PLACEHOLDER_RE.match(s))


def _maybe_upgrade_store_name(existing_name: str, incoming_name: str) -> str | None:
    """Upgrade a generic placeholder store name when a later source supplies a concrete merchant name."""
    if not _is_generic_store_name(existing_name):
        return None
    candidate = (incoming_name or "").strip()
    if not candidate or _is_generic_store_name(candidate):
        return None
    if len(candidate) < 2 or candidate.endswith(("－", "-", "＊", "*")):
        return None
    return candidate


def _canonicalize_tw_merchant(name: str, aliases: dict[str, str]) -> str:
    s = normalize_store_name(name, aliases)
    if not s:
        return ""
    s = TW_ACQUIRER_PREFIX_RE.sub("", s)
    s = TW_TRAILING_NOISE_RE.sub(" ", s)
    s = TW_LEGAL_SUFFIX_RE.sub("", s)
    s = re.sub(r"[\s\-－＊*·・、()（）:：]+", " ", s).strip()
    return s


def _store_similarity(a: str, b: str, aliases: dict[str, str]) -> float:
    na = normalize_store_name(a, aliases)
    nb = normalize_store_name(b, aliases)
    if not na or not nb:
        return 0.0
    if na == nb or (min(len(na), len(nb)) >= 3 and (na in nb or nb in na)):
        return 100.0
    ca = _canonicalize_tw_merchant(a, aliases)
    cb = _canonicalize_tw_merchant(b, aliases)
    if ca and cb:
        if ca == cb or (min(len(ca), len(cb)) >= 3 and (ca in cb or cb in ca)):
            return 100.0
        best = max(
            float(fuzz.token_set_ratio(na, nb)),
            float(fuzz.token_set_ratio(ca, cb)),
            float(fuzz.partial_ratio(ca, cb)) if min(len(ca), len(cb)) >= 3 else 0.0,
        )
        return best
    return float(fuzz.token_set_ratio(na, nb))


def _find_same_day_unique_candidate(
    tx: ParsedTransaction,
    candidates: list[ExistingExpense],
    consumed_ids: set[str],
    incoming_same_day_counts: dict[tuple[str, int], int],
    *,
    min_amount: Decimal = Decimal("50"),
) -> ExistingExpense | None:
    """Taiwan legal-name vs brand-name fallback: strictly 1-to-1 exact same date + exact amount."""
    if tx.amount < min_amount:
        return None
    if NON_MERGEABLE_FEE_RE.search(tx.store_name):
        return None
    amt_cents = int((tx.amount * Decimal("100")).quantize(Decimal("1")))
    if incoming_same_day_counts.get((tx.date, amt_cents), 0) != 1:
        return None
    matches = [
        c
        for c in candidates
        if c.id not in consumed_ids
        and _same_sign(tx.amount, c.amount)
        and c.date == tx.date
        and abs(tx.amount - c.amount) == Decimal("0")
        and not NON_MERGEABLE_FEE_RE.search(c.store_name)
    ]
    if len(matches) == 1:
        return matches[0]
    return None


def _within_fx_or_twd_tolerance(stmt_amt: Decimal, target_amt: Decimal, is_fx: bool) -> bool:
    if not _same_sign(stmt_amt, target_amt):
        return False
    diff = abs(stmt_amt - target_amt)
    if diff <= Decimal("1"):
        return True
    if is_fx:
        max_tol = max(Decimal("50"), abs(stmt_amt) * Decimal("0.05"))
        return diff <= max_tol
    return False


def _base_metadata(tx: ParsedTransaction, parser_id: str, period_or_ext: str) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "schema_version": 1,
        "source_type": tx.source_type,
        "parser_id": parser_id,
        "bank": tx.bank,
        "account_or_card_last4": tx.account_or_card_last4,
        "statement_period": period_or_ext if len(period_or_ext) == 7 else None,
        "posting_date": tx.posting_date,
        "is_refund_or_credit": tx.amount < 0,
    }
    if tx.items:
        meta["items"] = tx.items
    if tx.fx_original:
        meta["fx_original"] = tx.fx_original
    if tx.raw_flags.get("is_installment"):
        meta["installment"] = tx.raw_flags["is_installment"]
    if tx.raw_flags.get("hsbc_alert_kind"):
        meta["hsbc_alert_kind"] = tx.raw_flags["hsbc_alert_kind"]
    if tx.raw_flags.get("ocr_uncertain"):
        meta["ocr_uncertain"] = True
    return {k: v for k, v in meta.items() if v is not None}


def _find_best_candidate(
    tx: ParsedTransaction,
    candidates: list[ExistingExpense],
    consumed_ids: set[str],
    *,
    max_days: int,
    allow_fx: bool,
    min_similarity: float,
    require_bank: str | None,
    aliases: dict[str, str],
) -> tuple[ExistingExpense, float] | None:
    scored: list[tuple[tuple[int, Decimal, float], ExistingExpense, float]] = []
    for cand in candidates:
        if cand.id in consumed_ids:
            continue
        if not _same_sign(tx.amount, cand.amount):
            continue
        if require_bank and cand.metadata.get("bank") and cand.metadata.get("bank") != require_bank:
            continue
        dd = _date_diff_days(tx.date, cand.date)
        if dd > max_days:
            continue
        if not _within_fx_or_twd_tolerance(tx.amount, cand.amount, allow_fx):
            continue
        sim = _store_similarity(tx.store_name, cand.store_name, aliases)
        if sim < min_similarity:
            continue
        amt_diff = abs(tx.amount - cand.amount)
        scored.append(((dd, amt_diff, -sim), cand, sim))

    if not scored:
        return None
    scored.sort(key=lambda item: item[0])
    _, best, best_sim = scored[0]
    return best, best_sim


def _find_weak_duplicate(
    tx: ParsedTransaction,
    candidates: list[ExistingExpense],
    consumed_ids: set[str],
    *,
    max_days: int = 2,
    aliases: dict[str, str] | None = None,
    period_or_ext: str = "",
) -> ExistingExpense | None:
    """Defense 4: conservative fallback catching cross-channel duplicates while guarding installments, fees, and distinct merchants."""
    if NON_MERGEABLE_FEE_RE.search(tx.store_name):
        return None
    tx_inst = _extract_installment(tx.store_name, tx.raw_flags.get("is_installment"))
    tx_period = period_or_ext if len(period_or_ext) == 7 else None
    tx_generic = _is_generic_store_name(tx.store_name)
    alias_map = aliases or {}

    for cand in candidates:
        if cand.id in consumed_ids:
            continue
        if not _same_sign(tx.amount, cand.amount):
            continue
        if NON_MERGEABLE_FEE_RE.search(cand.store_name):
            continue

        # Never collide distinct installments (e.g., 01/12 vs 02/12 or 6-1期 vs 6-2期)
        cand_inst = _extract_installment(cand.store_name, cand.metadata.get("installment"))
        if (tx_inst or cand_inst) and tx_inst != cand_inst:
            continue

        dd = _date_diff_days(tx.date, cand.date)
        if dd > max_days:
            continue
        amt_diff = abs(tx.amount - cand.amount)
        if amt_diff > Decimal("1"):
            continue

        cand_src = cand.metadata.get("source_type")
        cand_period = cand.metadata.get("statement_period")

        # Authoritative monthly statement rows across different billing periods or different dates are distinct real charges
        if tx.source_type in ("cc_stmt", "bank_stmt") and cand_src == tx.source_type:
            if tx_period and cand_period and tx_period != cand_period:
                continue
            if dd >= 1:
                continue

        # Guard unrelated concrete merchants (e.g., two different food shops or two different charities on same day)
        cand_generic = _is_generic_store_name(cand.store_name)
        if not tx_generic and not cand_generic:
            sim = _store_similarity(tx.store_name, cand.store_name, alias_map)
            if sim < 35.0:
                if cand_src == tx.source_type:
                    continue
                if amt_diff > Decimal("0") or dd > 0:
                    continue

        return cand
    return None


def _prematch_uber_eats_einvoices(
    transactions: list[ParsedTransaction],
    same_owner: list[ExistingExpense],
) -> dict[int, ExistingExpense]:
    """3-way Uber Eats dedup: map (restaurant + 優食台灣 fee) or solo fee invoices onto existing Uber Eats CC charges."""
    uber_cc_pool = [
        e
        for e in same_owner
        if e.reconciliation_status in ("provisional", "statement_only", "reconciled")
        and _is_uber_eats_cc_charge(e.store_name)
        and e.amount > 0
    ]
    if not uber_cc_pool:
        return {}

    matched: dict[int, ExistingExpense] = {}
    paired_cc_ids: set[str] = set()

    fee_indices = [
        idx
        for idx, tx in enumerate(transactions)
        if tx.source_type == "mof_einvoice"
        and not tx.raw_flags.get("is_voided")
        and Decimal("0") < tx.amount <= Decimal("120")
        and _is_uber_eats_fee_invoice(tx.store_name)
    ]
    non_fee_indices = [
        idx
        for idx, tx in enumerate(transactions)
        if tx.source_type == "mof_einvoice"
        and not tx.raw_flags.get("is_voided")
        and tx.amount > 0
        and idx not in fee_indices
    ]

    # Pass 1: exact 3-way split sum (restaurant + platform fee == Uber CC total within +-1 TWD, dd <= 1)
    for fi in fee_indices:
        fee_tx = transactions[fi]
        best_pair: tuple[tuple[int, Decimal], int, ExistingExpense] | None = None
        for cc in uber_cc_pool:
            if cc.id in paired_cc_ids:
                continue
            dd_fee = _date_diff_days(fee_tx.date, cc.date)
            if dd_fee > 1:
                continue
            for ri in non_fee_indices:
                if ri in matched:
                    continue
                rest_tx = transactions[ri]
                dd_rest = _date_diff_days(rest_tx.date, cc.date)
                if dd_rest > 1:
                    continue
                diff = abs((rest_tx.amount + fee_tx.amount) - cc.amount)
                if diff <= Decimal("1"):
                    score = (dd_fee + dd_rest, diff)
                    if best_pair is None or score < best_pair[0]:
                        best_pair = (score, ri, cc)
        if best_pair is not None:
            _, ri, cc = best_pair
            matched[fi] = cc
            matched[ri] = cc
            paired_cc_ids.add(cc.id)

    # Pass 2: solo 優食台灣 platform fee invoice when an Uber Eats CC charge (> fee) exists within dd <= 1
    for fi in fee_indices:
        if fi in matched:
            continue
        fee_tx = transactions[fi]
        best_solo: tuple[int, ExistingExpense] | None = None
        for cc in uber_cc_pool:
            if cc.amount <= fee_tx.amount:
                continue
            dd = _date_diff_days(fee_tx.date, cc.date)
            if dd <= 1:
                if best_solo is None or dd < best_solo[0]:
                    best_solo = (dd, cc)
        if best_solo is not None:
            matched[fi] = best_solo[1]

    return matched


def _shared_cjk_stem(a: str, b: str) -> bool:
    """Return True if two strings share any contiguous 2+ CJK character substring."""
    a_cjk = "".join(re.findall(r"[\u4e00-\u9fff]", a or ""))
    b_cjk = "".join(re.findall(r"[\u4e00-\u9fff]", b or ""))
    if len(a_cjk) < 2 or len(b_cjk) < 2:
        return False
    for i in range(len(a_cjk) - 1):
        if a_cjk[i : i + 2] in b_cjk:
            return True
    return False


def _prematch_cc_stmt_manual_splits(
    transactions: list[ParsedTransaction],
    same_owner: list[ExistingExpense],
) -> tuple[dict[int, ExistingExpense], set[str]]:
    """Pre-match 2..3 same-date cc_stmt charges whose exact sum equals one manual ('none') expense."""
    manual_pool = [
        e
        for e in same_owner
        if e.reconciliation_status == "none"
        and not e.is_duplicate
        and not getattr(e, "is_dismissed", False)
        and e.amount > 0
    ]
    if not manual_pool:
        return {}, set()

    by_date: dict[str, list[int]] = defaultdict(list)
    for idx, tx in enumerate(transactions):
        if tx.source_type == "cc_stmt" and tx.amount > 0:
            by_date[tx.date].append(idx)

    matched_tx_to_manual: dict[int, ExistingExpense] = {}
    matched_manual_ids: set[str] = set()

    for m_exp in sorted(manual_pool, key=lambda e: -e.amount):
        day_indices = [
            i
            for i in by_date.get(m_exp.date, [])
            if i not in matched_tx_to_manual and Decimal("0") < transactions[i].amount < m_exp.amount
        ]
        if len(day_indices) < 2 or len(day_indices) > 12:
            continue

        found_combo: tuple[int, ...] | None = None
        for r in (2, 3):
            if len(day_indices) < r:
                continue
            for combo in itertools.combinations(day_indices, r):
                if sum((transactions[i].amount for i in combo), Decimal("0")) == m_exp.amount:
                    if m_exp.amount >= Decimal("5000") or any(
                        _shared_cjk_stem(transactions[i].store_name, m_exp.store_name) for i in combo
                    ):
                        found_combo = combo
                        break
            if found_combo is not None:
                break

        if found_combo is not None:
            for i in found_combo:
                matched_tx_to_manual[i] = m_exp
            matched_manual_ids.add(m_exp.id)

    return matched_tx_to_manual, matched_manual_ids


def reconcile_source(
    *,
    parser_id: str,
    owner: str,
    period_or_ext: str,
    transactions: list[ParsedTransaction],
    existing_expenses: list[ExistingExpense],
    rules: RulesConfig,
    known_einvoice_ids: set[str] | None = None,
) -> ReconciliationPlan:
    """Compute atomic inserts + in-place reconciliations for one parsed source."""
    plan = ReconciliationPlan()
    consumed_ids: set[str] = set()
    seq_counter: dict[tuple[str, int, str], int] = defaultdict(int)
    aliases = rules.store_aliases
    all_known_einvs: set[str] = set(known_einvoice_ids or set()) | {
        e.einvoice_id for e in existing_expenses if e.einvoice_id
    }

    same_owner = [e for e in existing_expenses if e.paid_by == owner]
    other_owner = [e for e in existing_expenses if e.paid_by != owner]

    incoming_same_day_counts: dict[tuple[str, int], int] = defaultdict(int)
    for tx in transactions:
        if tx.amount != 0:
            c = int((tx.amount * Decimal("100")).quantize(Decimal("1")))
            incoming_same_day_counts[(tx.date, c)] += 1

    uber_prematched = (
        _prematch_uber_eats_einvoices(transactions, same_owner)
        if parser_id == "mof_einvoice" or any(t.source_type == "mof_einvoice" for t in transactions)
        else {}
    )
    manual_split_prematched, manual_split_target_ids = (
        _prematch_cc_stmt_manual_splits(transactions, same_owner)
        if any(t.source_type == "cc_stmt" for t in transactions)
        else ({}, set())
    )

    for tx_idx, tx in enumerate(transactions):
        if tx.amount == 0:
            continue
        amount_cents = int((tx.amount * Decimal("100")).quantize(Decimal("1")))
        norm_key = normalize_store_name(tx.store_name, aliases)
        seq_key = (tx.date, amount_cents, norm_key)
        seq_index = seq_counter[seq_key]
        seq_counter[seq_key] += 1

        fp_period = tx.date[:7] if parser_id == "taishin_richart_xls" else period_or_ext
        fp = compute_fingerprint(parser_id, owner, fp_period, tx.date, tx.amount, tx.store_name, seq_index)
        meta = _base_metadata(tx, parser_id, fp_period)

        # Case 0: Voided e-invoice marks existing row rather than inserting
        if tx.source_type == "mof_einvoice" and tx.raw_flags.get("is_voided"):
            if tx.einvoice_id:
                match = next((e for e in existing_expenses if e.einvoice_id == tx.einvoice_id), None)
                if match:
                    plan.reconciles.append({
                        "source_fingerprint": fp,
                        "source_type": tx.source_type,
                        "target_expense_id": match.id,
                        "new_amount": None,
                        "einvoice_id": tx.einvoice_id,
                        "new_status": match.reconciliation_status,
                        "metadata_patch": {"invoice_voided": True},
                    })
            continue

        # Case 1: Provisional instant alert / transfer checks if monthly statement OR sibling instant alert already covered it
        if tx.source_type in ("cc_instant", "bank_tx"):
            covered_pool = [e for e in same_owner if e.reconciliation_status in ("reconciled", "statement_only")]
            prov_pool = [e for e in same_owner if e.reconciliation_status == "provisional"]
            hit = _find_best_candidate(
                tx, covered_pool, consumed_ids,
                max_days=5 if tx.source_type == "cc_instant" else 2,
                allow_fx=tx.source_type == "cc_instant",
                min_similarity=60.0,
                require_bank=tx.bank,
                aliases=aliases,
            )
            # Check sibling provisional alert with same merchant (e.g., HSBC online alert + 好匯分 installment offer)
            if not hit and tx.source_type == "cc_instant":
                hit = _find_best_candidate(
                    tx, prov_pool, consumed_ids,
                    max_days=2,
                    allow_fx=False,
                    min_similarity=60.0,
                    require_bank=tx.bank,
                    aliases=aliases,
                )
            # Check generic <-> named upgrade or dedup in EITHER arrival order
            if not hit:
                if _is_generic_store_name(tx.store_name):
                    # Generic alert arriving after an already-named provisional/statement row: reconcile without overwriting name
                    same_bank_pool = [
                        e
                        for e in same_owner
                        if e.reconciliation_status in ("provisional", "statement_only", "reconciled")
                        and abs(tx.amount - e.amount) == Decimal("0")
                    ]
                    hit = _find_best_candidate(
                        tx, same_bank_pool, consumed_ids,
                        max_days=2,
                        allow_fx=False,
                        min_similarity=0.0,
                        require_bank=tx.bank,
                        aliases=aliases,
                    )
                else:
                    generic_pool = [
                        e
                        for e in same_owner
                        if not e.is_reviewed
                        and _is_generic_store_name(e.store_name)
                        and e.reconciliation_status in ("provisional", "statement_only", "reconciled")
                    ]
                    hit = _find_best_candidate(
                        tx, generic_pool, consumed_ids,
                        max_days=2,
                        allow_fx=False,
                        min_similarity=0.0,
                        require_bank=tx.bank,
                        aliases=aliases,
                    )
            # HSBC English realtime_auth <-> Chinese installment_offer same-day exact-amount dedup
            hsbc_cjk_upgrade: str | None = None
            if not hit and parser_id == "hsbc_cc_instant":
                incoming_kind = tx.raw_flags.get("hsbc_alert_kind")
                hsbc_pair_pool = [
                    e
                    for e in prov_pool
                    if e.id not in consumed_ids
                    and e.date == tx.date
                    and abs(tx.amount - e.amount) <= Decimal("1")
                    and (not e.metadata.get("bank") or e.metadata.get("bank") == tx.bank)
                    and incoming_kind
                    and e.metadata.get("hsbc_alert_kind")
                    and e.metadata.get("hsbc_alert_kind") != incoming_kind
                ]
                if len(hsbc_pair_pool) == 1:
                    target_pair = hsbc_pair_pool[0]
                    hit = (target_pair, 0.0)
                    if (
                        incoming_kind == "installment_offer"
                        and not target_pair.is_reviewed
                        and _has_cjk(tx.store_name)
                        and not _has_cjk(target_pair.store_name)
                    ):
                        hsbc_cjk_upgrade = tx.store_name

            # Backfill support: cc_instant arriving AFTER mof_einvoice (invoice_only) reconciles in-place
            if not hit and tx.source_type == "cc_instant":
                inv_pool = [e for e in same_owner if e.reconciliation_status == "invoice_only"]
                hit = _find_best_candidate(
                    tx, inv_pool, consumed_ids,
                    max_days=3,
                    allow_fx=False,
                    min_similarity=60.0,
                    require_bank=None,
                    aliases=aliases,
                )
                if not hit:
                    same_day_inv = _find_same_day_unique_candidate(tx, inv_pool, consumed_ids, incoming_same_day_counts)
                    if same_day_inv:
                        hit = (same_day_inv, 0.0)

            if hit:
                target, _ = hit
                consumed_ids.add(target.id)
                upgraded_name = hsbc_cjk_upgrade or _maybe_upgrade_store_name(target.store_name, tx.store_name)
                if tx.source_type == "bank_tx" and target.reconciliation_status == "statement_only":
                    new_status = "reconciled"
                elif tx.source_type == "cc_instant" and target.reconciliation_status == "invoice_only":
                    new_status = "provisional"
                else:
                    new_status = target.reconciliation_status
                meta_patch: dict[str, Any] = {
                    "reconciled_sources": target.metadata.get("reconciled_sources", [])
                    + [{"type": tx.source_type, "amount": float(tx.amount), "store_name": tx.store_name}]
                }
                if tx.source_type == "cc_instant" and target.reconciliation_status == "invoice_only":
                    if tx.bank:
                        meta_patch["bank"] = tx.bank
                    if tx.account_or_card_last4:
                        meta_patch["account_or_card_last4"] = tx.account_or_card_last4
                    if tx.raw_flags.get("hsbc_alert_kind"):
                        meta_patch["hsbc_alert_kind"] = tx.raw_flags["hsbc_alert_kind"]
                rec_entry: dict[str, Any] = {
                    "source_fingerprint": fp,
                    "source_type": tx.source_type,
                    "target_expense_id": target.id,
                    "new_amount": None,
                    "einvoice_id": None,
                    "new_status": new_status,
                    "metadata_patch": meta_patch,
                }
                if upgraded_name:
                    rec_entry["new_store_name"] = upgraded_name
                plan.reconciles.append(rec_entry)
                continue

            dup = _find_weak_duplicate(tx, same_owner, consumed_ids, aliases=aliases, period_or_ext=period_or_ext)
            if dup:
                meta["duplicate_of_id"] = dup.id
            plan.inserts.append({
                "source_fingerprint": fp,
                "source_type": tx.source_type,
                "date": tx.date,
                "store_name": tx.store_name,
                "amount": float(tx.amount),
                "currency": tx.currency,
                "paid_by": owner,
                "paid_for": "Both",
                "project_label": "general",
                "goal_id": None,
                "category_id": None,
                "is_duplicate": dup is not None,
                "einvoice_id": None,
                "reconciliation_status": "provisional",
                "metadata": meta,
            })
            continue

        # Case 2: Credit card monthly statement reconciles provisional, invoice_only, and manual ('none')
        if tx.source_type == "cc_stmt":
            if tx_idx in manual_split_prematched:
                target = manual_split_prematched[tx_idx]
                plan.reconciles.append({
                    "source_fingerprint": fp,
                    "source_type": tx.source_type,
                    "target_expense_id": target.id,
                    "new_amount": None,
                    "einvoice_id": None,
                    "new_status": "reconciled",
                    "metadata_patch": {
                        "bank": tx.bank,
                        "account_or_card_last4": tx.account_or_card_last4,
                        "statement_period": period_or_ext,
                        "posting_date": tx.posting_date,
                        "reconciled_sources": target.metadata.get("reconciled_sources", []) + [
                            {
                                "type": "cc_stmt_split",
                                "parser_id": parser_id,
                                "store_name": tx.store_name,
                                "final_amount": float(tx.amount),
                            }
                        ],
                    },
                })
                continue

            is_fx = bool(tx.fx_original) or tx.currency.upper() != "TWD"
            prov_pool = [e for e in same_owner if e.reconciliation_status == "provisional"]
            inv_pool = [e for e in same_owner if e.reconciliation_status == "invoice_only"]

            hit = _find_best_candidate(
                tx, prov_pool, consumed_ids,
                max_days=5, allow_fx=True, min_similarity=60.0,
                require_bank=tx.bank, aliases=aliases,
            )
            # Same-bank provisional fallback when OCR merchant language/spacing differs from instant alert
            if not hit and tx.bank:
                prov_exact = [
                    e
                    for e in prov_pool
                    if e.id not in consumed_ids
                    and e.metadata.get("bank") == tx.bank
                    and _same_sign(tx.amount, e.amount)
                    and abs(tx.amount - e.amount) == Decimal("0")
                    and _date_diff_days(tx.date, e.date) <= 2
                ]
                prov_same_day = [e for e in prov_exact if _date_diff_days(tx.date, e.date) == 0]
                if len(prov_same_day) == 1 and incoming_same_day_counts.get((tx.date, amount_cents), 0) == 1:
                    hit = (prov_same_day[0], 0.0)
                elif len(prov_same_day) >= 1 and all(_is_generic_store_name(e.store_name) for e in prov_same_day):
                    hit = (prov_same_day[0], 0.0)
                elif len(prov_exact) == 1 and incoming_same_day_counts.get((tx.date, amount_cents), 0) == 1:
                    hit = (prov_exact[0], 0.0)
                else:
                    # Generic placeholder (e.g. 網路刷卡) on same bank within ±2d and <= 1 TWD FX rounding
                    generic_prov = sorted(
                        (
                            e
                            for e in prov_pool
                            if e.id not in consumed_ids
                            and e.metadata.get("bank") == tx.bank
                            and _is_generic_store_name(e.store_name)
                            and _same_sign(tx.amount, e.amount)
                            and abs(tx.amount - e.amount) <= Decimal("1")
                            and _date_diff_days(tx.date, e.date) <= 2
                        ),
                        key=lambda e: (_date_diff_days(tx.date, e.date), abs(tx.amount - e.amount)),
                    )
                    if generic_prov:
                        hit = (generic_prov[0], 0.0)
            if not hit:
                hit = _find_best_candidate(
                    tx, inv_pool, consumed_ids,
                    max_days=3, allow_fx=is_fx, min_similarity=60.0,
                    require_bank=None, aliases=aliases,
                )
            if not hit:
                same_day = _find_same_day_unique_candidate(tx, inv_pool, consumed_ids, incoming_same_day_counts)
                if same_day:
                    hit = (same_day, 0.0)
            if not hit:
                inv_cjk = [
                    e
                    for e in inv_pool
                    if e.id not in consumed_ids
                    and _same_sign(tx.amount, e.amount)
                    and abs(tx.amount - e.amount) == Decimal("0")
                    and _date_diff_days(tx.date, e.date) == 0
                    and _shared_cjk_stem(tx.store_name, e.store_name)
                ]
                if len(inv_cjk) == 1:
                    hit = (inv_cjk[0], 0.0)

            # Single-row manual ('none') exact-amount match within ±1 day (preserves manual amount & name)
            matched_manual = False
            if not hit:
                manual_exact = [
                    e
                    for e in same_owner
                    if e.reconciliation_status == "none"
                    and not e.is_duplicate
                    and not getattr(e, "is_dismissed", False)
                    and e.id not in consumed_ids
                    and e.id not in manual_split_target_ids
                    and _same_sign(tx.amount, e.amount)
                    and abs(tx.amount - e.amount) == Decimal("0")
                    and _date_diff_days(tx.date, e.date) <= 1
                ]
                if len(manual_exact) == 1 and incoming_same_day_counts.get((tx.date, amount_cents), 0) == 1:
                    hit = (manual_exact[0], 0.0)
                    matched_manual = True

            if hit:
                target, _ = hit
                consumed_ids.add(target.id)
                delta = tx.amount - target.amount
                patch = {
                    "bank": tx.bank,
                    "account_or_card_last4": tx.account_or_card_last4,
                    "statement_period": period_or_ext,
                    "posting_date": tx.posting_date,
                    "card_store_name": tx.store_name,
                    "reconciled_sources": target.metadata.get("reconciled_sources", []) + [
                        {"type": "cc_stmt", "parser_id": parser_id, "final_amount": float(tx.amount)}
                    ],
                }
                if matched_manual:
                    plan.reconciles.append({
                        "source_fingerprint": fp,
                        "source_type": tx.source_type,
                        "target_expense_id": target.id,
                        "new_amount": None,
                        "einvoice_id": None,
                        "new_status": "reconciled",
                        "metadata_patch": patch,
                    })
                elif target.is_reviewed and abs(delta) > Decimal("1"):
                    # Keep reviewed expense intact; emit standalone FX adjustment delta row
                    plan.reconciles.append({
                        "source_fingerprint": fp,
                        "source_type": tx.source_type,
                        "target_expense_id": target.id,
                        "new_amount": None,
                        "einvoice_id": None,
                        "new_status": "reconciled",
                        "metadata_patch": {**patch, "fx_delta_emitted": float(delta)},
                    })
                    delta_fp = compute_fingerprint(
                        f"{parser_id}_fx_delta", owner, period_or_ext, tx.date, delta, tx.store_name, seq_index
                    )
                    plan.inserts.append({
                        "source_fingerprint": delta_fp,
                        "source_type": "cc_stmt",
                        "date": tx.date,
                        "store_name": f"{tx.store_name} (匯差調整)",
                        "amount": float(delta),
                        "currency": tx.currency,
                        "paid_by": owner,
                        "paid_for": "Both",
                        "project_label": "general",
                        "goal_id": None,
                        "category_id": None,
                        "is_duplicate": False,
                        "einvoice_id": None,
                        "reconciliation_status": "statement_only",
                        "metadata": {**meta, "fx_adjustment_for_id": target.id},
                    })
                else:
                    rec_entry = {
                        "source_fingerprint": fp,
                        "source_type": tx.source_type,
                        "target_expense_id": target.id,
                        "new_amount": float(tx.amount) if abs(delta) > Decimal("0") else None,
                        "einvoice_id": None,
                        "new_status": "reconciled",
                        "metadata_patch": patch,
                    }
                    upgraded_name = _maybe_upgrade_store_name(target.store_name, tx.store_name)
                    if upgraded_name:
                        rec_entry["new_store_name"] = upgraded_name
                    plan.reconciles.append(rec_entry)
                continue

            dup = _find_weak_duplicate(tx, same_owner, consumed_ids, aliases=aliases, period_or_ext=period_or_ext)
            if dup:
                meta["duplicate_of_id"] = dup.id
            plan.inserts.append({
                "source_fingerprint": fp,
                "source_type": tx.source_type,
                "date": tx.date,
                "store_name": tx.store_name,
                "amount": float(tx.amount),
                "currency": tx.currency,
                "paid_by": owner,
                "paid_for": "Both",
                "project_label": "general",
                "goal_id": None,
                "category_id": None,
                "is_duplicate": dup is not None,
                "einvoice_id": None,
                "reconciliation_status": "statement_only",
                "metadata": meta,
            })
            continue

        # Case 3: Bank monthly statement reconciles provisional transfers
        if tx.source_type == "bank_stmt":
            # Rolling multi-month exports (e.g. taishin_richart_xls) overlap prior exports: skip already-ingested rows
            if parser_id == "taishin_richart_xls":
                prior_richart_pool = [
                    e
                    for e in same_owner
                    if e.metadata.get("parser_id") == "taishin_richart_xls"
                    and abs(tx.amount - e.amount) == Decimal("0")
                ]
                prior_hit = _find_best_candidate(
                    tx,
                    prior_richart_pool,
                    consumed_ids,
                    max_days=0,
                    allow_fx=False,
                    min_similarity=95.0,
                    require_bank=tx.bank,
                    aliases=aliases,
                )
                if prior_hit:
                    consumed_ids.add(prior_hit[0].id)
                    continue

            prov_pool = [e for e in same_owner if e.reconciliation_status == "provisional"]
            # SC /Type3 PDF lacks CJK descriptions ("渣打活存支出"), so allow same-bank exact amount match
            bank_min_sim = 0.0 if parser_id == "sc_bank_stmt" else 40.0
            hit = _find_best_candidate(
                tx, prov_pool, consumed_ids,
                max_days=1 if parser_id == "sc_bank_stmt" else 2,
                allow_fx=False, min_similarity=bank_min_sim,
                require_bank=tx.bank, aliases=aliases,
            )
            if hit:
                target, _ = hit
                consumed_ids.add(target.id)
                plan.reconciles.append({
                    "source_fingerprint": fp,
                    "source_type": tx.source_type,
                    "target_expense_id": target.id,
                    "new_amount": None,
                    "einvoice_id": None,
                    "new_status": "reconciled",
                    "metadata_patch": {"statement_period": period_or_ext, "bank": tx.bank},
                })
                continue

            dup = _find_weak_duplicate(tx, same_owner, consumed_ids, aliases=aliases, period_or_ext=period_or_ext)
            if dup:
                meta["duplicate_of_id"] = dup.id
            plan.inserts.append({
                "source_fingerprint": fp,
                "source_type": tx.source_type,
                "date": tx.date,
                "store_name": tx.store_name,
                "amount": float(tx.amount),
                "currency": tx.currency,
                "paid_by": owner,
                "paid_for": "Both",
                "project_label": "general",
                "goal_id": None,
                "category_id": None,
                "is_duplicate": dup is not None,
                "einvoice_id": None,
                "reconciliation_status": "statement_only",
                "metadata": meta,
            })
            continue

        # Case 4: MOF E-Invoice enriches existing card/bank expense (WITHOUT changing provisional status!)
        if tx.source_type == "mof_einvoice":
            if tx.einvoice_id and tx.einvoice_id in all_known_einvs:
                continue

            # 3-way Uber Eats split reconciliation (restaurant + 優食台灣 fee, or solo platform fee -> Uber Eats CC charge)
            if tx_idx in uber_prematched:
                target = uber_prematched[tx_idx]
                is_fee = _is_uber_eats_fee_invoice(tx.store_name)
                patch: dict[str, Any] = {
                    "reconciled_sources": target.metadata.get("reconciled_sources", []) + [
                        {
                            "type": "mof_einvoice_uber_split",
                            "role": "platform_fee" if is_fee else "restaurant",
                            "einvoice_id": tx.einvoice_id,
                            "store_name": tx.store_name,
                            "amount": float(tx.amount),
                        }
                    ],
                }
                if not is_fee and tx.items:
                    patch["items"] = tx.items
                    patch["einvoice_store_name"] = tx.store_name
                plan.reconciles.append({
                    "source_fingerprint": fp,
                    "source_type": tx.source_type,
                    "target_expense_id": target.id,
                    "new_amount": None,
                    "einvoice_id": tx.einvoice_id,
                    "new_status": target.reconciliation_status,
                    "metadata_patch": patch,
                })
                continue

            enrich_pool = [
                e for e in same_owner
                if e.einvoice_id is None and e.reconciliation_status in ("provisional", "statement_only", "reconciled")
            ]
            hit = _find_best_candidate(
                tx, enrich_pool, consumed_ids,
                max_days=3, allow_fx=False, min_similarity=60.0,
                require_bank=None, aliases=aliases,
            )
            if not hit:
                same_day = _find_same_day_unique_candidate(tx, enrich_pool, consumed_ids, incoming_same_day_counts)
                if same_day:
                    hit = (same_day, 0.0)
            if hit:
                target, _ = hit
                consumed_ids.add(target.id)
                rec_entry = {
                    "source_fingerprint": fp,
                    "source_type": tx.source_type,
                    "target_expense_id": target.id,
                    "new_amount": None,
                    "einvoice_id": tx.einvoice_id,
                    # CRITICAL: preserve target.reconciliation_status so provisional stays provisional for monthly stmt
                    "new_status": target.reconciliation_status,
                    "metadata_patch": {
                        "items": tx.items,
                        "einvoice_store_name": tx.store_name,
                        "reconciled_sources": target.metadata.get("reconciled_sources", []) + [
                            {"type": "mof_einvoice", "einvoice_id": tx.einvoice_id}
                        ],
                    },
                }
                upgraded_name = _maybe_upgrade_store_name(target.store_name, tx.store_name)
                if upgraded_name:
                    rec_entry["new_store_name"] = upgraded_name
                plan.reconciles.append(rec_entry)
                continue

            # Soft-check partner's expenses (e.g. Kigo swiped card, PY scanned carrier) -> flag DUP
            partner_hit = _find_best_candidate(
                tx, other_owner, consumed_ids,
                max_days=3, allow_fx=False, min_similarity=60.0,
                require_bank=None, aliases=aliases,
            )
            weak_same = (
                _find_weak_duplicate(tx, same_owner, consumed_ids, aliases=aliases, period_or_ext=period_or_ext)
                if not partner_hit
                else None
            )
            dup_target = partner_hit[0] if partner_hit else weak_same
            if dup_target:
                meta["duplicate_of_id"] = dup_target.id
                if partner_hit:
                    meta["cross_owner_duplicate"] = True

            plan.inserts.append({
                "source_fingerprint": fp,
                "source_type": tx.source_type,
                "date": tx.date,
                "store_name": tx.store_name,
                "amount": float(tx.amount),
                "currency": tx.currency,
                "paid_by": owner,
                "paid_for": "Both",
                "project_label": "general",
                "goal_id": None,
                "category_id": None,
                "is_duplicate": dup_target is not None,
                "einvoice_id": tx.einvoice_id,
                "reconciliation_status": "invoice_only",
                "metadata": meta,
            })
            continue

        # Case 5: Recurring scheduled rules (idempotent via v1:recurring:{rule_id}:{owner}:{YYYY-MM})
        if tx.source_type == "recurring":
            rule_id = str(tx.raw_flags.get("rule_id") or parser_id)
            rec_fp = build_recurring_fingerprint(rule_id, owner, period_or_ext)
            meta["recurring_rule"] = {
                "rule_id": rule_id,
                "category": tx.raw_flags.get("category"),
                "goal_name": tx.raw_flags.get("goal_name"),
            }
            plan.inserts.append({
                "source_fingerprint": rec_fp,
                "source_type": tx.source_type,
                "date": tx.date,
                "store_name": tx.store_name,
                "amount": float(tx.amount),
                "currency": tx.currency,
                "paid_by": owner,
                "paid_for": tx.raw_flags.get("paid_for") or "Both",
                "project_label": "general",
                "goal_id": None,
                "category_id": None,
                "is_duplicate": False,
                "einvoice_id": None,
                "reconciliation_status": "none",
                "metadata": meta,
            })

    return plan
