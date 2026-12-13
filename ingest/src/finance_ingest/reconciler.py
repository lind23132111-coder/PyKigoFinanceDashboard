"""Bidirectional hybrid reconciliation engine (provisional <-> monthly statement <-> MOF e-invoice)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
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
    r"^(?:滙豐刷卡消費|匯豐刷卡消費|渣打活存支出|渣打網銀轉帳|line\s*pay|藍新|街口支付|全支付|綠界|ecpay)[\s\-－＊*]*$",
    re.IGNORECASE,
)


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
) -> ExistingExpense | None:
    """Defense 4: same sign & exact amount within <=2 days even when merchant name doesn't match."""
    for cand in candidates:
        if cand.id in consumed_ids:
            continue
        if not _same_sign(tx.amount, cand.amount):
            continue
        if abs(tx.amount - cand.amount) <= Decimal("1") and _date_diff_days(tx.date, cand.date) <= max_days:
            return cand
    return None


def reconcile_source(
    *,
    parser_id: str,
    owner: str,
    period_or_ext: str,
    transactions: list[ParsedTransaction],
    existing_expenses: list[ExistingExpense],
    rules: RulesConfig,
) -> ReconciliationPlan:
    """Compute atomic inserts + in-place reconciliations for one parsed source."""
    plan = ReconciliationPlan()
    consumed_ids: set[str] = set()
    seq_counter: dict[tuple[str, int, str], int] = defaultdict(int)
    aliases = rules.store_aliases

    same_owner = [e for e in existing_expenses if e.paid_by == owner]
    other_owner = [e for e in existing_expenses if e.paid_by != owner]

    incoming_same_day_counts: dict[tuple[str, int], int] = defaultdict(int)
    for tx in transactions:
        if tx.amount != 0:
            c = int((tx.amount * Decimal("100")).quantize(Decimal("1")))
            incoming_same_day_counts[(tx.date, c)] += 1

    for tx in transactions:
        if tx.amount == 0:
            continue
        amount_cents = int((tx.amount * Decimal("100")).quantize(Decimal("1")))
        norm_key = normalize_store_name(tx.store_name, aliases)
        seq_key = (tx.date, amount_cents, norm_key)
        seq_index = seq_counter[seq_key]
        seq_counter[seq_key] += 1

        fp = compute_fingerprint(parser_id, owner, period_or_ext, tx.date, tx.amount, tx.store_name, seq_index)
        meta = _base_metadata(tx, parser_id, period_or_ext)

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

        # Case 1: Provisional instant alert / transfer checks if monthly statement already covered it
        if tx.source_type in ("cc_instant", "bank_tx"):
            covered_pool = [e for e in same_owner if e.reconciliation_status in ("reconciled", "statement_only")]
            hit = _find_best_candidate(
                tx, covered_pool, consumed_ids,
                max_days=5 if tx.source_type == "cc_instant" else 2,
                allow_fx=tx.source_type == "cc_instant",
                min_similarity=60.0,
                require_bank=tx.bank,
                aliases=aliases,
            )
            if not hit and not _is_generic_store_name(tx.store_name):
                # Secondary named alert (e.g. HSBC installment notice) or SC transfer memo arriving
                # after a generic placeholder ("滙豐刷卡消費" / "渣打活存支出") upgrades in-place.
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
            if hit:
                target, _ = hit
                consumed_ids.add(target.id)
                upgraded_name = _maybe_upgrade_store_name(target.store_name, tx.store_name)
                new_status = (
                    "reconciled"
                    if tx.source_type == "bank_tx" and target.reconciliation_status == "statement_only"
                    else target.reconciliation_status
                )
                rec_entry: dict[str, Any] = {
                    "source_fingerprint": fp,
                    "source_type": tx.source_type,
                    "target_expense_id": target.id,
                    "new_amount": None,
                    "einvoice_id": None,
                    "new_status": new_status,
                    "metadata_patch": {
                        "reconciled_sources": target.metadata.get("reconciled_sources", [])
                        + [{"type": tx.source_type, "amount": float(tx.amount), "store_name": tx.store_name}]
                    },
                }
                if upgraded_name:
                    rec_entry["new_store_name"] = upgraded_name
                plan.reconciles.append(rec_entry)
                continue

            dup = _find_weak_duplicate(tx, same_owner, consumed_ids)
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

        # Case 2: Credit card monthly statement reconciles BOTH provisional AND invoice_only
        if tx.source_type == "cc_stmt":
            is_fx = bool(tx.fx_original) or tx.currency.upper() != "TWD"
            prov_pool = [e for e in same_owner if e.reconciliation_status == "provisional"]
            inv_pool = [e for e in same_owner if e.reconciliation_status == "invoice_only"]

            hit = _find_best_candidate(
                tx, prov_pool, consumed_ids,
                max_days=5, allow_fx=True, min_similarity=60.0,
                require_bank=tx.bank, aliases=aliases,
            )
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
                if target.is_reviewed and abs(delta) > Decimal("1"):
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

            dup = _find_weak_duplicate(tx, same_owner, consumed_ids)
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

            dup = _find_weak_duplicate(tx, same_owner, consumed_ids)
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
            if tx.einvoice_id and any(e.einvoice_id == tx.einvoice_id for e in existing_expenses):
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
            weak_same = _find_weak_duplicate(tx, same_owner, consumed_ids) if not partner_hit else None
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
