"""V5 Conservative Auto-Lock, Invoice-Item Multi-Category Matching, and 2x Rule Learning."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
import re
from typing import Any

from finance_ingest.config import RulesConfig
from finance_ingest.parsers.base import normalize_store_name

DEFAULT_MAX_AUTO_AMOUNT = Decimal("3000")
AMOUNT_CAP_EXEMPT_CATEGORIES = {"居住維護", "水電瓦斯", "房貸"}
NON_LEARNABLE_CATEGORY_NAMES = {"雜項", "未辨識"}
CONFIRMED_RECURRING_SPIKE_RATIO = Decimal("1.5")

OPAQUE_BANK_DEBIT_RE = re.compile(
    r"(渣打活存支出|CD提款|ATM/跨行|CD轉出|數位跨行|跨行轉出|現金提款|活存轉出)",
    re.IGNORECASE,
)

# Ignorable noise lines on Taiwan e-invoices (plastic bags, carrier discounts, points)
NOISE_ITEM_RE = re.compile(
    r"(購物袋|塑膠袋|提袋|載具|折扣|折價|優惠折|點數折|滿額折|運費折|免稅|紅利折|贈品|發票捐|低溫促|印花|折價券|促銷)",
    re.IGNORECASE,
)

# Default deterministic item-level rules for multi-category stores (convenience stores / supermarkets / e-commerce)
DEFAULT_ITEM_SEED_SPECS: list[dict[str, Any]] = [
    {
        "rule_key": "item:baby_care",
        "display_label": "發票品項：育兒用品（尿布／奶粉／奶瓶／濕紙巾）",
        "pattern": r"幫寶適|滿意寶寶|妙而舒|好奇|麗貝樂|尿布|拉拉褲|紙尿褲|奶粉|奶瓶|奶嘴|嬰兒|寶寶|副食品|米餅|濕紙巾|濕巾|屁屁膏|嬰童",
        "category": "育兒用品",
        "paid_for": "Both",
        "priority": 70,
    },
    {
        "rule_key": "item:food_beverage",
        "display_label": "發票品項：餐飲外食（咖啡／便當／飯糰／飲料／麵包）",
        "pattern": r"拿鐵|美式|咖啡|便當|飯糰|御飯糰|三明治|涼麵|麵包|吐司|可頌|茶葉蛋|鮮奶茶|奶茶|紅茶|綠茶|烏龍茶|豆漿|豆奶|鮮奶|鮮乳|優酪|沙拉|雞胸|關東煮|茶碗蒸|壽司|手搖|飲料|礦泉水|汽水|霜淇淋|餅乾|洋芋片|巧克力|泡麵|漢堡|義大利麵|丼飯|鍋燒|滷味|湯品|熟食|水果|香蕉",
        "category": "餐飲外食",
        "paid_for": "Both",
        "priority": 80,
    },
    {
        "rule_key": "item:daily_groceries",
        "display_label": "發票品項：日常採買（衛生紙／清潔用品／貓砂貓糧）",
        "pattern": r"衛生紙|抽取式|抽衛|面紙|廚房紙巾|洗衣精|洗衣球|洗碗精|沐浴乳|洗髮精|潤髮乳|牙膏|牙刷|漱口水|垃圾袋|保鮮膜|鋁箔紙|貓砂|貓糧|貓罐|衛生棉|護墊|漂白水|清潔劑|菜瓜布|電池|口罩|綿花棒|化妝棉",
        "category": "日常採買",
        "paid_for": "Both",
        "priority": 85,
    },
    {
        "rule_key": "item:transport",
        "display_label": "發票品項：交通（加油／停車／eTag／悠遊卡）",
        "pattern": r"95無鉛|98無鉛|92無鉛|超級柴油|加油|停車費|停車時數|etag|悠遊卡|高鐵票",
        "category": "交通",
        "paid_for": "Both",
        "priority": 75,
    },
    {
        "rule_key": "item:medical",
        "display_label": "發票品項：生產醫療（掛號費／藥品／維他命／益生菌）",
        "pattern": r"掛號費|門診|處方|藥品|藥-|普拿疼|止痛藥|感冒藥|維他命|維生素|益生菌|葉酸|鈣片|魚油|產檢|體溫計|生理食鹽水",
        "category": "生產醫療",
        "paid_for": "Both",
        "priority": 72,
    },
]


def canonical_merchant_key(store_name: str, rules: RulesConfig) -> str:
    """Normalize store name cleanly for rule keys and multi-category checks."""
    norm = normalize_store_name(store_name or "", rules.store_aliases)
    # Strip trailing card/city suffixes like /tw, taipei, taichung, branch codes
    norm = re.sub(r"\s*/\s*tw$", "", norm).strip()
    return norm


def is_multi_category_store(store_name: str, rules: RulesConfig) -> bool:
    """Return True if merchant sells mixed categories (convenience store / supermarket / e-commerce)."""
    norm = canonical_merchant_key(store_name, rules)
    if not norm:
        return False
    for m in rules.multi_category_merchants:
        m_norm = normalize_store_name(m, rules.store_aliases)
        if m_norm and m_norm in norm:
            return True
    return False


def is_opaque_bank_debit(store_name: str) -> bool:
    """Return True for bank withdrawals/transfers lacking clear merchant context."""
    return bool(OPAQUE_BANK_DEBIT_RE.search(store_name or ""))


def _match_pattern(text: str, pattern: str, match_type: str) -> bool:
    if not text or not pattern:
        return False
    if match_type == "exact":
        return text.strip().lower() == pattern.strip().lower()
    if match_type == "contains":
        return pattern.strip().lower() in text.lower()
    # regex
    try:
        return bool(re.search(pattern, text, re.IGNORECASE))
    except re.error:
        return False


def build_seed_rules(
    rules: RulesConfig,
    categories: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Build idempotent DB seed payloads for item-level rules and non-multi-category yaml rules."""
    cat_map = {str(c["name"]).strip(): str(c["id"]) for c in categories if c.get("name") and c.get("id")}
    payloads: list[dict[str, Any]] = []

    for spec in DEFAULT_ITEM_SEED_SPECS:
        cat_id = cat_map.get(spec["category"])
        if not cat_id:
            continue
        payloads.append(
            {
                "rule_key": spec["rule_key"],
                "match_target": "item",
                "match_type": "regex",
                "pattern": spec["pattern"],
                "display_label": spec["display_label"],
                "category_id": cat_id,
                "paid_for": spec["paid_for"],
                "goal_id": None,
                "auto_approve": True,
                "max_auto_amount": None,
                "origin": "seed",
                "priority": spec["priority"],
                "enabled": True,
                "notes": "V5 內建發票品項規則（適用多通路雜貨與一般發票）",
            }
        )

    for idx, rule in enumerate(rules.classification_rules):
        if not rule.category:
            continue
        cat_id = cat_map.get(rule.category)
        if not cat_id:
            continue
        payloads.append(
            {
                "rule_key": f"yaml:rule_{idx}_{rule.category}",
                "match_target": "merchant",
                "match_type": "regex",
                "pattern": rule.pattern,
                "display_label": f"預設商戶規則：{rule.category}",
                "category_id": cat_id,
                "paid_for": rule.paid_for or "Both",
                "goal_id": None,
                "auto_approve": True,
                "max_auto_amount": None,
                "origin": "seed",
                "priority": 100 + idx,
                "enabled": True,
                "notes": "同步自 ingest/config/rules.yaml",
            }
        )
    return payloads


def match_items_deterministically(
    items: list[dict[str, Any]],
    db_rules: list[dict[str, Any]],
    rules: RulesConfig | None = None,
) -> tuple[dict[str, Any] | None, bool]:
    """Match e-invoice line items against enabled item rules.

    Returns (winning_rule_or_None, has_conflict).
    - Ignores bag/discount noise items.
    - Succeeds ONLY when >=1 item matches and ALL matched items agree on ONE category_id.
    - If items match 2+ distinct categories, returns (None, True) so the transaction stays unreviewed.
    """
    if not items:
        return None, False

    item_rules = sorted(
        [r for r in db_rules if r.get("enabled", True) and r.get("match_target") == "item"],
        key=lambda r: (int(r.get("priority", 100)), str(r.get("rule_key", ""))),
    )
    if not item_rules:
        return None, False

    aliases = rules.store_aliases if rules else {}
    matched_rules: list[dict[str, Any]] = []
    matched_categories: set[str] = set()

    for raw_item in items:
        if not isinstance(raw_item, dict):
            continue
        name = str(raw_item.get("name") or "").strip()
        if not name or NOISE_ITEM_RE.search(name):
            continue
        norm_item = normalize_store_name(name, aliases)
        for rule in item_rules:
            if _match_pattern(norm_item, str(rule.get("pattern") or ""), str(rule.get("match_type") or "regex")):
                cat_id = str(rule.get("category_id") or "")
                if cat_id:
                    matched_categories.add(cat_id)
                    matched_rules.append(rule)
                break

    if len(matched_categories) > 1:
        return None, True
    if len(matched_categories) == 1 and matched_rules:
        return matched_rules[0], False
    return None, False


def _match_confirmed_recurring(
    tx: dict[str, Any],
    confirmed_recurring: list[dict[str, Any]],
    rules: RulesConfig,
) -> tuple[dict[str, Any] | None, bool]:
    """Match transaction against user-confirmed recurring_bills.

    Returns (bill_or_None, amount_within_tolerance).
    """
    store_norm = canonical_merchant_key(str(tx.get("store_name") or ""), rules)
    if not store_norm:
        return None, False
    amt = Decimal(str(tx.get("amount") or 0))
    if amt <= 0:
        return None, False

    for bill in confirmed_recurring:
        if bill.get("status") != "confirmed":
            continue
        b_name = canonical_merchant_key(str(bill.get("name") or ""), rules)
        if not b_name or len(b_name) < 2:
            continue
        if b_name in store_norm or store_norm in b_name:
            expected = Decimal(str(bill.get("expected_amount") or 0))
            if expected <= 0:
                return bill, True
            within = amt <= expected * CONFIRMED_RECURRING_SPIKE_RATIO
            return bill, within
    return None, False


def _match_yaml_non_multi(
    tx: dict[str, Any],
    rules: RulesConfig,
    cat_map: dict[str, str],
    goal_map: dict[str, str],
) -> dict[str, Any] | None:
    store_norm = canonical_merchant_key(str(tx.get("store_name") or ""), rules)
    items = (tx.get("metadata") or {}).get("items") or []
    items_text = " ".join(
        normalize_store_name(str(i.get("name") or ""), rules.store_aliases)
        for i in items
        if isinstance(i, dict)
    )
    for rule in rules.classification_rules:
        if not rule.category:
            continue
        cat_id = cat_map.get(rule.category)
        if not cat_id:
            continue
        haystack = f"{store_norm} {items_text}".strip() if rule.match_items else store_norm
        if re.search(rule.pattern, haystack, re.IGNORECASE):
            return {
                "category_id": cat_id,
                "paid_for": rule.paid_for or "Both",
                "goal_id": goal_map.get(rule.goal_name) if rule.goal_name else None,
                "pattern": rule.pattern,
                "auto_approve": True,
                "max_auto_amount": None,
                "method": "rules_yaml",
            }
    return None


def classify_and_evaluate_auto_lock(
    transactions: list[dict[str, Any]],
    *,
    rules: RulesConfig,
    categories: list[dict[str, Any]],
    goals: list[dict[str, Any]],
    db_rules: list[dict[str, Any]],
    confirmed_recurring: list[dict[str, Any]],
    max_auto_amount: Decimal = DEFAULT_MAX_AUTO_AMOUNT,
) -> list[dict[str, Any]]:
    """Apply deterministic DB rules / item rules / confirmed recurring bills & evaluate conservative auto-lock.

    Policy (confirmed by user):
    - Conservative mode: ONLY deterministic rules or confirmed recurring bills can set is_reviewed=True.
      Gemini predictions (gemini_batch) are NEVER auto-approved.
    - Default amount cap: amount >= NT$3,000 stays is_reviewed=False unless exempt
      (confirmed recurring bill within tolerance, 水電瓦斯/房貸, or explicit rule max_auto_amount).
    - Multi-category stores (蝦皮/momo/全聯/Costco/7-11/全家/...): NEVER auto-locked by merchant rules;
      ONLY auto-locked when invoice line items unanimously match a single item rule.
    - Hard rejects: refunds (<=0), duplicates, dismissed, opaque bank debits, or missing category.
    """
    cat_map = {str(c["name"]).strip(): str(c["id"]) for c in categories if c.get("name") and c.get("id")}
    cat_id_to_name = {v: k for k, v in cat_map.items()}
    goal_map = {str(g["name"]).strip(): str(g["id"]) for g in goals if g.get("name") and g.get("id")}

    enabled_merchant_rules = sorted(
        [r for r in db_rules if r.get("enabled", True) and r.get("match_target") == "merchant"],
        key=lambda r: (int(r.get("priority", 100)), str(r.get("rule_key", ""))),
    )

    results: list[dict[str, Any]] = []
    for raw_tx in transactions:
        tx = dict(raw_tx)
        meta = dict(tx.get("metadata") or {})
        store_name = str(tx.get("store_name") or "")
        store_norm = canonical_merchant_key(store_name, rules)
        amt = Decimal(str(tx.get("amount") or 0))
        items = meta.get("items") if isinstance(meta.get("items"), list) else []
        is_multi = is_multi_category_store(store_name, rules)
        is_opaque = is_opaque_bank_debit(store_name)

        # Already human-reviewed -> never downgrade
        if tx.get("is_reviewed") is True and not meta.get("auto_approved"):
            results.append(tx)
            continue

        # 1. Check confirmed recurring bills first
        rec_bill, rec_within_tol = _match_confirmed_recurring(tx, confirmed_recurring, rules)
        deterministic_hit: dict[str, Any] | None = None
        exempt_amount_cap = False
        blocked_reason: str | None = None

        if rec_bill is not None:
            cat_id = rec_bill.get("category_id") or tx.get("category_id")
            if cat_id:
                deterministic_hit = {
                    "category_id": str(cat_id),
                    "paid_for": tx.get("paid_for") or "Both",
                    "goal_id": tx.get("goal_id"),
                    "auto_approve": True,
                    "max_auto_amount": None,
                    "method": "confirmed_recurring",
                    "rule_key": f"recurring:{rec_bill.get('id')}",
                    "pattern": str(rec_bill.get("name") or ""),
                }
                if rec_within_tol:
                    exempt_amount_cap = True
                else:
                    blocked_reason = "amount_above_cap"

        # 2. Item rules (mandatory path for multi-category stores; fallback for non-multi)
        if deterministic_hit is None and is_multi:
            item_hit, item_conflict = match_items_deterministically(items, db_rules, rules)
            if item_hit is not None:
                deterministic_hit = {
                    "category_id": str(item_hit["category_id"]),
                    "paid_for": item_hit.get("paid_for") or tx.get("paid_for") or "Both",
                    "goal_id": item_hit.get("goal_id"),
                    "auto_approve": bool(item_hit.get("auto_approve", True)),
                    "max_auto_amount": item_hit.get("max_auto_amount"),
                    "method": "item_rule",
                    "rule_key": str(item_hit.get("rule_key") or ""),
                    "pattern": str(item_hit.get("pattern") or ""),
                }
            elif item_conflict:
                blocked_reason = "mixed_invoice_items"
            else:
                blocked_reason = "multi_category_no_item_match"

        # 3. Non-multi-category merchant rules (DB first, then YAML, then item rules)
        if deterministic_hit is None and not is_multi and not is_opaque:
            for rule in enabled_merchant_rules:
                pat = str(rule.get("pattern") or "")
                mtype = str(rule.get("match_type") or "contains")
                if _match_pattern(store_norm, pat, mtype) or _match_pattern(store_name, pat, mtype):
                    deterministic_hit = {
                        "category_id": str(rule["category_id"]),
                        "paid_for": rule.get("paid_for") or tx.get("paid_for") or "Both",
                        "goal_id": rule.get("goal_id"),
                        "auto_approve": bool(rule.get("auto_approve", True)),
                        "max_auto_amount": rule.get("max_auto_amount"),
                        "method": "db_rule",
                        "rule_key": str(rule.get("rule_key") or ""),
                        "pattern": pat,
                    }
                    break

            if deterministic_hit is None:
                yaml_hit = _match_yaml_non_multi(tx, rules, cat_map, goal_map)
                if yaml_hit is not None:
                    deterministic_hit = yaml_hit

            if deterministic_hit is None and items:
                item_hit, _ = match_items_deterministically(items, db_rules, rules)
                if item_hit is not None:
                    deterministic_hit = {
                        "category_id": str(item_hit["category_id"]),
                        "paid_for": item_hit.get("paid_for") or tx.get("paid_for") or "Both",
                        "goal_id": item_hit.get("goal_id"),
                        "auto_approve": bool(item_hit.get("auto_approve", True)),
                        "max_auto_amount": item_hit.get("max_auto_amount"),
                        "method": "item_rule",
                        "rule_key": str(item_hit.get("rule_key") or ""),
                        "pattern": str(item_hit.get("pattern") or ""),
                    }

        # Apply classification fields from deterministic hit
        if deterministic_hit is not None:
            tx["category_id"] = deterministic_hit["category_id"]
            tx["paid_for"] = deterministic_hit.get("paid_for") or tx.get("paid_for") or "Both"
            if deterministic_hit.get("goal_id"):
                tx["goal_id"] = deterministic_hit["goal_id"]
                tx["project_label"] = "goal"
            elif not tx.get("project_label"):
                tx["project_label"] = "goal" if tx.get("goal_id") else "general"
            meta["classification"] = {
                "method": deterministic_hit["method"],
                "rule_key": deterministic_hit.get("rule_key"),
                "pattern": deterministic_hit.get("pattern"),
            }

        # Evaluate conservative auto-approve safety gate
        can_approve = False
        if tx.get("is_duplicate") is True:
            blocked_reason = "duplicate_flagged"
        elif tx.get("is_dismissed") is True:
            blocked_reason = "dismissed"
        elif amt <= 0:
            blocked_reason = "non_positive_amount"
        elif meta.get("ocr_uncertain") is True:
            blocked_reason = "ocr_uncertain"
        elif is_opaque and rec_bill is None:
            blocked_reason = "opaque_bank_debit"
        elif deterministic_hit is None:
            blocked_reason = blocked_reason or "non_deterministic_classification"
        elif not deterministic_hit.get("auto_approve", True):
            blocked_reason = "rule_auto_approve_disabled"
        elif not tx.get("category_id"):
            blocked_reason = "missing_category"
        elif blocked_reason is not None:
            can_approve = False
        else:
            cat_name = cat_id_to_name.get(str(tx["category_id"]), "")
            rule_cap = deterministic_hit.get("max_auto_amount")
            effective_cap = Decimal(str(rule_cap)) if rule_cap is not None else max_auto_amount
            if exempt_amount_cap or cat_name in AMOUNT_CAP_EXEMPT_CATEGORIES:
                can_approve = True
            elif amt < effective_cap:
                can_approve = True
            else:
                blocked_reason = "amount_above_cap"

        if can_approve:
            tx["is_reviewed"] = True
            meta["auto_approved"] = True
            meta["auto_approve_reason"] = deterministic_hit["method"]
            meta.pop("auto_approve_blocked_reason", None)
        else:
            tx["is_reviewed"] = False
            meta.pop("auto_approved", None)
            if blocked_reason:
                meta["auto_approve_blocked_reason"] = blocked_reason

        tx["metadata"] = meta
        results.append(tx)

    return results


def detect_auto_learned_rules(
    reviewed_expenses: list[dict[str, Any]],
    *,
    rules: RulesConfig,
    existing_rules: list[dict[str, Any]],
    categories: list[dict[str, Any]] | None = None,
    min_consecutive: int = 2,
) -> list[dict[str, Any]]:
    """Promote non-multi-category merchants with >=2 consecutive identical human reviews to DB rules.

    Guards:
    - Learns ONLY from human-reviewed rows (skips metadata.auto_approved == True to prevent feedback loops).
    - Skips multi-category stores, opaque bank debits, refunds (<=0), dismissed, uncategorized, or 雜項/未辨識 rows.
    - Never overwrites existing rules (preserving user_locked or disabled overrides).
    """
    existing_keys = {str(r.get("rule_key") or "") for r in existing_rules}
    blocked_cat_ids = {
        str(c["id"])
        for c in (categories or [])
        if str(c.get("name") or "").strip() in NON_LEARNABLE_CATEGORY_NAMES and c.get("id")
    }

    by_store: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in reviewed_expenses:
        if not row.get("is_reviewed") or row.get("is_dismissed"):
            continue
        meta = row.get("metadata") or {}
        if meta.get("auto_approved") is True:
            continue
        if not row.get("category_id"):
            continue
        try:
            if Decimal(str(row.get("amount") or 0)) <= 0:
                continue
        except Exception:
            continue

        raw_store = str(row.get("store_name") or "").strip()
        if not raw_store or is_opaque_bank_debit(raw_store) or is_multi_category_store(raw_store, rules):
            continue
        key = canonical_merchant_key(raw_store, rules)
        if len(key) < 2:
            continue
        by_store[key].append(row)

    learned: list[dict[str, Any]] = []
    for norm_store, rows in sorted(by_store.items()):
        rule_key = f"merchant:{norm_store}"
        if rule_key in existing_keys:
            continue
        # Sort by date ascending, inspect the latest `min_consecutive` human reviews
        ordered = sorted(rows, key=lambda r: (str(r.get("date") or ""), str(r.get("created_at") or "")))
        if len(ordered) < min_consecutive:
            continue
        tail = ordered[-min_consecutive:]
        cats = {str(r["category_id"]) for r in tail}
        paid_fors = {str(r.get("paid_for") or "Both") for r in tail}
        if len(cats) != 1 or len(paid_fors) != 1:
            continue

        cat_id = next(iter(cats))
        if cat_id in blocked_cat_ids:
            continue
        paid_for = next(iter(paid_fors))
        if paid_for not in ("Both", "Kigo", "PY"):
            paid_for = "Both"
        display_name = str(tail[-1].get("store_name") or norm_store).strip()

        learned.append(
            {
                "rule_key": rule_key,
                "match_target": "merchant",
                "match_type": "exact",
                "pattern": norm_store,
                "display_label": display_name,
                "category_id": cat_id,
                "paid_for": paid_for,
                "goal_id": None,
                "auto_approve": True,
                "max_auto_amount": None,
                "origin": "auto_learned",
                "priority": 50,
                "enabled": True,
                "notes": f"連續 {min_consecutive} 次人工確認一致自動學習",
            }
        )

    return learned
