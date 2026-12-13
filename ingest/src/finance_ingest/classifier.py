"""Two-layer classifier: deterministic rules.yaml overrides -> Gemini Few-Shot batch classifier."""

from __future__ import annotations

import json
import os
import re
from typing import Any

from finance_ingest.auto_lock import classify_and_evaluate_auto_lock, is_multi_category_store
from finance_ingest.config import RulesConfig
from finance_ingest.parsers.base import normalize_store_name


def _build_lookup(rows: list[dict[str, Any]]) -> dict[str, str]:
    return {str(r["name"]).strip(): str(r["id"]) for r in rows if r.get("name") and r.get("id")}


def _match_rule(tx: dict[str, Any], rules: RulesConfig) -> dict[str, Any] | None:
    store = normalize_store_name(str(tx.get("store_name") or ""), rules.store_aliases)
    items = (tx.get("metadata") or {}).get("items") or []
    items_text = " ".join(
        normalize_store_name(str(i.get("name") or ""), rules.store_aliases)
        for i in items
        if isinstance(i, dict)
    )
    for rule in rules.classification_rules:
        haystack = f"{store} {items_text}".strip() if rule.match_items else store
        if re.search(rule.pattern, haystack, re.IGNORECASE):
            return {
                "category": rule.category,
                "paid_for": rule.paid_for,
                "goal_name": rule.goal_name,
                "pattern": rule.pattern,
            }
    return None


def _build_few_shot_examples(
    recent_reviewed: list[dict[str, Any]],
    rules: RulesConfig,
    cat_id_to_name: dict[str, str],
    goal_id_to_name: dict[str, str],
    limit: int = 50,
) -> list[dict[str, Any]]:
    multi = [normalize_store_name(m, rules.store_aliases) for m in rules.multi_category_merchants]
    seen_stores: set[str] = set()
    examples: list[dict[str, Any]] = []
    for row in recent_reviewed:
        store = normalize_store_name(str(row.get("store_name") or ""), rules.store_aliases)
        if not store or store in seen_stores:
            continue
        if any(m in store for m in multi):
            continue
        seen_stores.add(store)
        examples.append({
            "store_name": row.get("store_name"),
            "category": cat_id_to_name.get(str(row.get("category_id") or "")),
            "paid_for": row.get("paid_for"),
            "goal": goal_id_to_name.get(str(row.get("goal_id") or "")),
        })
        if len(examples) >= limit:
            break
    return examples


def _call_gemini_batch(
    batch: list[dict[str, Any]],
    *,
    category_names: list[str],
    goal_names: list[str],
    few_shot: list[dict[str, Any]],
    api_key: str,
    model_name: str,
) -> dict[str, dict[str, Any]]:
    from google import genai  # lazy import so dry-run/tests need no network

    client = genai.Client(api_key=api_key)
    sanitized_payload = []
    for idx, tx in enumerate(batch):
        meta = tx.get("metadata") or {}
        raw_items = meta.get("items") or []
        sanitized_payload.append({
            "tx_id": f"tx_{idx}",
            "date": tx.get("date"),
            "store_name": tx.get("store_name"),
            "amount": tx.get("amount"),
            "currency": tx.get("currency", "TWD"),
            "paid_by": tx.get("paid_by"),
            "source_hint": meta.get("bank") or meta.get("source_type"),
            "items": [str(i.get("name", ""))[:40] for i in raw_items[:10] if isinstance(i, dict)],
        })

    prompt = (
        "你是台中雙薪兩寶家庭（Kigo 與 PY）的記帳分類器。\n"
        "請根據下方去識別化消費紀錄、品項明細與過往家庭習慣範例，為每筆交易回傳 JSON 陣列。\n"
        f"可用分類 category_name（必須完全符合其中之一，不確定請回 null）：{json.dumps(category_names, ensure_ascii=False)}\n"
        f"可用專案目標 goal_name（僅在明確屬於該目標時填寫，否則 null）：{json.dumps(goal_names, ensure_ascii=False)}\n"
        "paid_for 僅可為 'Both' | 'Kigo' | 'PY'（日常餐飲、採買、育兒、水電通常為 'Both'；個人 3C／軟體訂閱通常歸 paid_by 本人）。\n"
        f"過往已確認範例：{json.dumps(few_shot, ensure_ascii=False)}\n"
        f"待分類交易：{json.dumps(sanitized_payload, ensure_ascii=False)}\n"
        "只回傳純 JSON 陣列：[{\"tx_id\": \"tx_0\", \"category_name\": \"...\", \"paid_for\": \"Both\", \"goal_name\": null}]"
    )

    resp = client.models.generate_content(model=model_name, contents=prompt)
    text = resp.text or ""
    m = re.search(r"\[[\s\S]*\]", text)
    if not m:
        return {}
    parsed = json.loads(m.group(0))
    return {str(row["tx_id"]): row for row in parsed if isinstance(row, dict) and "tx_id" in row}


def classify_transactions(
    transactions: list[dict[str, Any]],
    *,
    rules: RulesConfig,
    categories: list[dict[str, Any]],
    goals: list[dict[str, Any]],
    recent_reviewed: list[dict[str, Any]],
    use_llm: bool = True,
    gemini_api_key: str | None = None,
    model_name: str | None = None,
    db_rules: list[dict[str, Any]] | None = None,
    confirmed_recurring: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Enrich insert dicts with category_id, paid_for, goal_id, project_label, and conservative auto-lock."""
    cat_map = _build_lookup(categories)
    goal_map = _build_lookup(goals)
    cat_id_to_name = {v: k for k, v in cat_map.items()}
    goal_id_to_name = {v: k for k, v in goal_map.items()}

    llm_candidates: list[tuple[int, dict[str, Any]]] = []
    results: list[dict[str, Any]] = [dict(tx) for tx in transactions]

    use_v5_auto_lock = db_rules is not None or confirmed_recurring is not None
    v5_pending: list[tuple[int, dict[str, Any]]] = []

    for idx, tx in enumerate(results):
        tx.setdefault("category_id", None)
        meta = dict(tx.get("metadata") or {})
        rec_rule = meta.get("recurring_rule")
        if isinstance(rec_rule, dict) or meta.get("source_type") == "recurring":
            rule_cfg = rec_rule if isinstance(rec_rule, dict) else {}
            rec_cat = rule_cfg.get("category")
            rec_goal = rule_cfg.get("goal_name")
            rule_id = str(rule_cfg.get("rule_id") or meta.get("parser_id") or "recurring")
            cat_id = cat_map.get(rec_cat) if isinstance(rec_cat, str) and rec_cat else None
            goal_id = goal_map.get(rec_goal) if isinstance(rec_goal, str) and rec_goal else None
            tx["category_id"] = cat_id
            tx["paid_for"] = tx.get("paid_for") or "Both"
            tx["goal_id"] = goal_id
            tx["project_label"] = "goal" if goal_id else "general"
            meta["classification"] = {"method": "recurring_rule", "rule_id": rule_id}
            tx["metadata"] = meta
            continue

        if use_v5_auto_lock:
            v5_pending.append((idx, tx))
            continue

        hit = _match_rule(tx, rules)
        if hit and (not is_multi_category_store(str(tx.get("store_name") or ""), rules) or (tx.get("metadata") or {}).get("items")):
            cat_id = cat_map.get(hit["category"]) if hit.get("category") else None
            goal_id = goal_map.get(hit["goal_name"]) if hit.get("goal_name") else None
            tx["category_id"] = cat_id
            tx["paid_for"] = hit.get("paid_for") or tx.get("paid_for") or "Both"
            tx["goal_id"] = goal_id
            tx["project_label"] = "goal" if goal_id else "general"
            meta["classification"] = {"method": "rules_yaml", "pattern": hit["pattern"]}
            tx["metadata"] = meta
        else:
            llm_candidates.append((idx, tx))

    if use_v5_auto_lock and v5_pending:
        evaluated = classify_and_evaluate_auto_lock(
            [t for _, t in v5_pending],
            rules=rules,
            categories=categories,
            goals=goals,
            db_rules=db_rules or [],
            confirmed_recurring=confirmed_recurring or [],
        )
        for (orig_idx, _), ev in zip(v5_pending, evaluated):
            results[orig_idx] = ev
            if not ev.get("category_id"):
                llm_candidates.append((orig_idx, ev))

    if use_llm and llm_candidates:
        api_key = gemini_api_key or os.environ.get("GEMINI_API_KEY")
        model = model_name or os.environ.get("INGEST_GEMINI_MODEL", "gemini-2.5-flash")
        if api_key:
            few_shot = _build_few_shot_examples(recent_reviewed, rules, cat_id_to_name, goal_id_to_name)
            for start in range(0, len(llm_candidates), 30):
                chunk = llm_candidates[start : start + 30]
                try:
                    preds = _call_gemini_batch(
                        [t for _, t in chunk],
                        category_names=list(cat_map.keys()),
                        goal_names=list(goal_map.keys()),
                        few_shot=few_shot,
                        api_key=api_key,
                        model_name=model,
                    )
                except Exception as exc:
                    for orig_idx, _ in chunk:
                        m = dict(results[orig_idx].get("metadata") or {})
                        m["classification"] = {"method": "fallback_default", "error": str(exc)[:120]}
                        results[orig_idx]["metadata"] = m
                    continue

                for local_idx, (orig_idx, _) in enumerate(chunk):
                    pred = preds.get(f"tx_{local_idx}") or {}
                    cat_name = pred.get("category_name")
                    goal_name = pred.get("goal_name")
                    paid_for = pred.get("paid_for")
                    cat_id = cat_map.get(cat_name) if isinstance(cat_name, str) else None
                    goal_id = goal_map.get(goal_name) if isinstance(goal_name, str) else None
                    if paid_for not in ("Both", "Kigo", "PY"):
                        paid_for = "Both"
                    results[orig_idx]["category_id"] = cat_id
                    results[orig_idx]["paid_for"] = paid_for
                    results[orig_idx]["goal_id"] = goal_id
                    results[orig_idx]["project_label"] = "goal" if goal_id else "general"
                    # Conservative mode: Gemini predictions NEVER auto-approve
                    if use_v5_auto_lock:
                        results[orig_idx]["is_reviewed"] = False
                    m = dict(results[orig_idx].get("metadata") or {})
                    m["classification"] = {"method": "gemini_batch", "model": model}
                    results[orig_idx]["metadata"] = m

    return results
