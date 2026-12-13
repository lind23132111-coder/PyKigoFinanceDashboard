"""TDD tests for V5 conservative auto-lock, item-based multi-category matching, and 2x rule learning."""

from __future__ import annotations

from pathlib import Path

from finance_ingest.auto_lock import (
    DEFAULT_MAX_AUTO_AMOUNT,
    build_seed_rules,
    classify_and_evaluate_auto_lock,
    detect_auto_learned_rules,
    is_multi_category_store,
    is_opaque_bank_debit,
    match_items_deterministically,
)
from finance_ingest.classifier import classify_transactions
from finance_ingest.config import ClassificationRule, RulesConfig, load_rules_config


CATEGORIES = [
    {"id": "cat-food", "name": "餐飲外食"},
    {"id": "cat-groceries", "name": "日常採買"},
    {"id": "cat-baby", "name": "育兒用品"},
    {"id": "cat-transport", "name": "交通"},
    {"id": "cat-util", "name": "居住維護"},
    {"id": "cat-mortgage", "name": "房貸"},
    {"id": "cat-medical", "name": "生產醫療"},
    {"id": "cat-fun", "name": "休閒娛樂"},
]


def _base_rules() -> RulesConfig:
    return RulesConfig(
        store_aliases={"統一超商": "7-eleven", "全家便利商店": "全家", "全聯實業": "全聯", "星巴克": "starbucks"},
        multi_category_merchants=["蝦皮", "momo", "全聯", "costco", "7-eleven", "統一超商", "全家"],
        classification_rules=[
            ClassificationRule(pattern=r"starbucks|麥當勞|壽司郎", match_items=False, category="餐飲外食", paid_for="Both"),
            ClassificationRule(pattern=r"(?<![a-z])uber(?![a-z])(?!\s*eats)|優步|高鐵|停車|etag", match_items=False, category="交通", paid_for="Both"),
            ClassificationRule(pattern=r"台電|台灣電力|台水|省自來水|欣中|中華電信|管理費", match_items=False, category="居住維護", paid_for="Both"),
        ],
    )


def test_conservative_mode_auto_locks_deterministic_rules_but_never_gemini():
    rules = _base_rules()
    db_rules = [
        {
            "id": "r-1",
            "rule_key": "merchant:starbucks",
            "match_target": "merchant",
            "match_type": "contains",
            "pattern": "starbucks",
            "category_id": "cat-food",
            "paid_for": "Both",
            "goal_id": None,
            "auto_approve": True,
            "max_auto_amount": None,
            "origin": "user_locked",
            "priority": 10,
            "enabled": True,
        }
    ]
    txs = [
        {
            "date": "2026-12-01",
            "store_name": "星巴克台中門市",
            "amount": 185,
            "paid_by": "Kigo",
            "paid_for": "Both",
            "is_reviewed": False,
            "metadata": {"bank": "永豐銀行"},
        },
        {
            "date": "2026-12-01",
            "store_name": "未知新餐廳",
            "amount": 420,
            "paid_by": "Kigo",
            "paid_for": "Both",
            "category_id": "cat-food",
            "is_reviewed": False,
            "metadata": {"classification": {"method": "gemini_batch", "model": "gemini-2.5-flash"}},
        },
    ]

    out = classify_and_evaluate_auto_lock(
        txs,
        rules=rules,
        categories=CATEGORIES,
        goals=[],
        db_rules=db_rules,
        confirmed_recurring=[],
    )

    assert out[0]["category_id"] == "cat-food"
    assert out[0]["is_reviewed"] is True
    assert out[0]["metadata"]["auto_approved"] is True
    assert out[0]["metadata"]["classification"]["method"] == "db_rule"

    # Conservative A1: Gemini prediction stays unreviewed
    assert out[1]["category_id"] == "cat-food"
    assert out[1]["is_reviewed"] is False
    assert out[1]["metadata"].get("auto_approved") is not True


def test_amount_cap_3000_blocks_normal_rules_but_exempts_utilities_and_confirmed_recurring():
    rules = _base_rules()
    confirmed_recurring = [
        {
            "id": "rb-1",
            "name": "示範托嬰月費",
            "owner": "Kigo",
            "bill_group": "living",
            "status": "confirmed",
            "expected_amount": 18000,
            "category_id": "cat-baby",
        }
    ]
    txs = [
        # Normal rule >= 3000 -> blocked from auto-lock
        {
            "date": "2026-12-02",
            "store_name": "壽司郎台中店",
            "amount": DEFAULT_MAX_AUTO_AMOUNT,
            "paid_by": "Kigo",
            "paid_for": "Both",
            "is_reviewed": False,
            "metadata": {},
        },
        # Utility >= 3000 -> EXEMPT -> auto-locks!
        {
            "date": "2026-12-02",
            "store_name": "台電公司電費 00000XXX000",
            "amount": 5228,
            "paid_by": "Kigo",
            "paid_for": "Both",
            "is_reviewed": False,
            "metadata": {},
        },
        # Confirmed recurring bill >= 3000 -> EXEMPT -> auto-locks!
        {
            "date": "2026-12-05",
            "store_name": "示範托嬰月費",
            "amount": 18000,
            "paid_by": "Kigo",
            "paid_for": "Both",
            "is_reviewed": False,
            "metadata": {},
        },
        # Confirmed recurring bill with sudden 2.5x spike -> blocked!
        {
            "date": "2026-12-06",
            "store_name": "示範托嬰月費",
            "amount": 45000,
            "paid_by": "Kigo",
            "paid_for": "Both",
            "is_reviewed": False,
            "metadata": {},
        },
    ]

    out = classify_and_evaluate_auto_lock(
        txs,
        rules=rules,
        categories=CATEGORIES,
        goals=[],
        db_rules=[],
        confirmed_recurring=confirmed_recurring,
    )

    assert out[0]["category_id"] == "cat-food"
    assert out[0]["is_reviewed"] is False
    assert out[0]["metadata"]["auto_approve_blocked_reason"] == "amount_above_cap"

    assert out[1]["category_id"] == "cat-util"
    assert out[1]["is_reviewed"] is True
    assert out[1]["metadata"]["auto_approved"] is True

    assert out[2]["category_id"] == "cat-baby"
    assert out[2]["is_reviewed"] is True
    assert out[2]["metadata"]["auto_approved"] is True

    assert out[3]["is_reviewed"] is False
    assert out[3]["metadata"]["auto_approve_blocked_reason"] == "amount_above_cap"


def test_multi_category_stores_use_invoice_items_and_reject_mixed_or_missing_items():
    rules = _base_rules()
    item_rules = build_seed_rules(rules, CATEGORIES)
    # Also inject a hostile merchant rule for 7-eleven to prove multi-category guard blocks it
    db_rules = [
        {
            "id": "r-bad-711",
            "rule_key": "merchant:7-eleven",
            "match_target": "merchant",
            "match_type": "contains",
            "pattern": "7-eleven",
            "category_id": "cat-food",
            "paid_for": "Both",
            "goal_id": None,
            "auto_approve": True,
            "max_auto_amount": None,
            "origin": "user_locked",
            "priority": 1,
            "enabled": True,
        },
        *item_rules,
    ]
    txs = [
        # 1. 7-11 with unanimous coffee items (+ ignored plastic bag) -> auto-lock 餐飲外食!
        {
            "date": "2026-12-03",
            "store_name": "統一超商股份有限公司",
            "amount": 115,
            "paid_by": "PY",
            "paid_for": "Both",
            "is_reviewed": False,
            "metadata": {"items": [{"name": "大杯冰拿鐵"}, {"name": "茶葉蛋"}, {"name": "購物袋"}]},
        },
        # 2. 全聯 with unanimous baby items -> auto-lock 育兒用品!
        {
            "date": "2026-12-03",
            "store_name": "全聯實業台中門市",
            "amount": 680,
            "paid_by": "PY",
            "paid_for": "Both",
            "is_reviewed": False,
            "metadata": {"items": [{"name": "幫寶適一級幫拉拉褲"}, {"name": "純水濕紙巾"}]},
        },
        # 3. 7-11 with MIXED categories (coffee + tissue) -> MUST stay unreviewed!
        {
            "date": "2026-12-03",
            "store_name": "統一超商股份有限公司",
            "amount": 250,
            "paid_by": "PY",
            "paid_for": "Both",
            "is_reviewed": False,
            "metadata": {"items": [{"name": "大杯冰拿鐵"}, {"name": "抽取式衛生紙"}]},
        },
        # 4. 蝦皮 with NO invoice items -> MUST stay unreviewed (never auto-locked by merchant)!
        {
            "date": "2026-12-03",
            "store_name": "樂購蝦皮",
            "amount": 499,
            "paid_by": "Kigo",
            "paid_for": "Both",
            "is_reviewed": False,
            "metadata": {},
        },
    ]

    assert is_multi_category_store("統一超商股份有限公司", rules) is True
    assert is_multi_category_store("樂購蝦皮", rules) is True
    assert is_multi_category_store("星巴克台中門市", rules) is False

    out = classify_and_evaluate_auto_lock(
        txs,
        rules=rules,
        categories=CATEGORIES,
        goals=[],
        db_rules=db_rules,
        confirmed_recurring=[],
    )

    assert out[0]["category_id"] == "cat-food"
    assert out[0]["is_reviewed"] is True
    assert out[0]["metadata"]["classification"]["method"] == "item_rule"

    assert out[1]["category_id"] == "cat-baby"
    assert out[1]["is_reviewed"] is True
    assert out[1]["metadata"]["classification"]["method"] == "item_rule"

    assert out[2]["is_reviewed"] is False
    assert out[3]["is_reviewed"] is False


def test_hard_safety_rejects_refunds_duplicates_and_opaque_bank_debits():
    rules = _base_rules()
    txs = [
        {
            "date": "2026-12-04",
            "store_name": "星巴克退款",
            "amount": -150,
            "paid_by": "Kigo",
            "paid_for": "Both",
            "is_reviewed": False,
            "metadata": {},
        },
        {
            "date": "2026-12-04",
            "store_name": "星巴克重複",
            "amount": 150,
            "paid_by": "Kigo",
            "paid_for": "Both",
            "is_reviewed": False,
            "is_duplicate": True,
            "metadata": {},
        },
        {
            "date": "2026-12-04",
            "store_name": "渣打活存支出",
            "amount": 1000,
            "paid_by": "Kigo",
            "paid_for": "Both",
            "is_reviewed": False,
            "metadata": {},
        },
        {
            "date": "2026-12-04",
            "store_name": "CD提款 ATM/跨行交易",
            "amount": 2000,
            "paid_by": "Kigo",
            "paid_for": "Both",
            "is_reviewed": False,
            "metadata": {},
        },
    ]

    assert is_opaque_bank_debit("渣打活存支出") is True
    assert is_opaque_bank_debit("CD提款 ATM/跨行交易") is True
    assert is_opaque_bank_debit("星巴克") is False

    out = classify_and_evaluate_auto_lock(
        txs,
        rules=rules,
        categories=CATEGORIES,
        goals=[],
        db_rules=[],
        confirmed_recurring=[],
    )
    assert all(r["is_reviewed"] is False for r in out)


def test_auto_learning_promotes_only_2x_consecutive_human_reviews_and_respects_guards():
    rules = _base_rules()
    reviewed_history = [
        # Eligible: 2 consecutive consistent human reviews
        {"date": "2026-12-01", "store_name": "示範早午餐", "category_id": "cat-food", "paid_for": "Both", "amount": 220, "is_reviewed": True, "is_dismissed": False, "metadata": {}},
        {"date": "2026-12-08", "store_name": "示範早午餐", "category_id": "cat-food", "paid_for": "Both", "amount": 260, "is_reviewed": True, "is_dismissed": False, "metadata": {}},
        # Ineligible: latest 2 disagree on category
        {"date": "2026-11-01", "store_name": "示範百貨", "category_id": "cat-food", "paid_for": "Both", "amount": 500, "is_reviewed": True, "is_dismissed": False, "metadata": {}},
        {"date": "2026-12-01", "store_name": "示範百貨", "category_id": "cat-groceries", "paid_for": "Both", "amount": 800, "is_reviewed": True, "is_dismissed": False, "metadata": {}},
        # Ineligible: auto-approved rows must NOT trigger auto-learning
        {"date": "2026-12-01", "store_name": "示範自動店", "category_id": "cat-food", "paid_for": "Both", "amount": 100, "is_reviewed": True, "is_dismissed": False, "metadata": {"auto_approved": True}},
        {"date": "2026-12-02", "store_name": "示範自動店", "category_id": "cat-food", "paid_for": "Both", "amount": 100, "is_reviewed": True, "is_dismissed": False, "metadata": {"auto_approved": True}},
        # Ineligible: multi-category merchant
        {"date": "2026-12-01", "store_name": "7-ELEVEN", "category_id": "cat-food", "paid_for": "PY", "amount": 90, "is_reviewed": True, "is_dismissed": False, "metadata": {}},
        {"date": "2026-12-03", "store_name": "7-ELEVEN", "category_id": "cat-food", "paid_for": "PY", "amount": 110, "is_reviewed": True, "is_dismissed": False, "metadata": {}},
        # Ineligible: existing user_locked or disabled rule must not be overwritten
        {"date": "2026-12-01", "store_name": "示範已鎖店", "category_id": "cat-food", "paid_for": "Both", "amount": 300, "is_reviewed": True, "is_dismissed": False, "metadata": {}},
        {"date": "2026-12-04", "store_name": "示範已鎖店", "category_id": "cat-food", "paid_for": "Both", "amount": 320, "is_reviewed": True, "is_dismissed": False, "metadata": {}},
    ]
    existing_rules = [
        {"rule_key": "merchant:示範已鎖店", "origin": "user_locked", "enabled": False}
    ]

    learned = detect_auto_learned_rules(reviewed_history, rules=rules, existing_rules=existing_rules)
    assert len(learned) == 1
    assert learned[0]["rule_key"] == "merchant:示範早午餐"
    assert learned[0]["category_id"] == "cat-food"
    assert learned[0]["paid_for"] == "Both"
    assert learned[0]["origin"] == "auto_learned"
    assert learned[0]["match_target"] == "merchant"


def test_auto_learning_skips_misc_and_unidentified_categories():
    rules = _base_rules()
    cats_with_misc = CATEGORIES + [
        {"id": "cat-misc", "name": "雜項"},
        {"id": "cat-unk", "name": "未辨識"},
    ]
    reviewed_history = [
        {"date": "2026-12-01", "store_name": "示範雜店", "category_id": "cat-misc", "paid_for": "Both", "amount": 200, "is_reviewed": True, "is_dismissed": False, "metadata": {}},
        {"date": "2026-12-05", "store_name": "示範雜店", "category_id": "cat-misc", "paid_for": "Both", "amount": 250, "is_reviewed": True, "is_dismissed": False, "metadata": {}},
        {"date": "2026-12-01", "store_name": "示範未知店", "category_id": "cat-unk", "paid_for": "Both", "amount": 300, "is_reviewed": True, "is_dismissed": False, "metadata": {}},
        {"date": "2026-12-05", "store_name": "示範未知店", "category_id": "cat-unk", "paid_for": "Both", "amount": 350, "is_reviewed": True, "is_dismissed": False, "metadata": {}},
    ]
    learned = detect_auto_learned_rules(
        reviewed_history,
        rules=rules,
        existing_rules=[],
        categories=cats_with_misc,
    )
    assert learned == []


def test_real_rules_yaml_fixes_transport_category_and_uber_word_boundary():
    repo_root = Path(__file__).resolve().parents[2]
    real_rules = load_rules_config(repo_root / "ingest" / "config" / "rules.yaml")

    txs = [
        {"date": "2026-12-01", "store_name": "Uber優步福爾摩沙", "amount": 320, "paid_by": "Kigo", "paid_for": "PY", "metadata": {}},
        {"date": "2026-12-01", "store_name": "優步福爾摩沙股份有限公司", "amount": 280, "paid_by": "Kigo", "paid_for": "Both", "metadata": {}},
        {"date": "2026-12-01", "store_name": "優步－示範燒臘 示範店", "amount": 350, "paid_by": "Kigo", "paid_for": "Both", "metadata": {}},
        {"date": "2026-12-01", "store_name": "優步－飛狗衛星車隊", "amount": 210, "paid_by": "Kigo", "paid_for": "Both", "metadata": {}},
        {"date": "2026-12-01", "store_name": "優步福爾摩沙股份有限公司－中天Taipei", "amount": 328, "paid_by": "Kigo", "paid_for": "Both", "metadata": {}},
        {"date": "2026-12-01", "store_name": "優步福爾摩沙股份有限公司－Ｑ Taipei", "amount": 225, "paid_by": "Kigo", "paid_for": "Both", "metadata": {}},
        {"date": "2026-12-01", "store_name": "UBER *TRIP HELP.UBER.C", "amount": 345, "paid_by": "Kigo", "paid_for": "Both", "metadata": {}},
        {"date": "2026-12-01", "store_name": "優步－全聯福利中心 示範店", "amount": 557, "paid_by": "Kigo", "paid_for": "Both", "metadata": {}},
        {"date": "2026-12-01", "store_name": "樂購蝦皮－shubert001TAIPEI", "amount": 2390, "paid_by": "Kigo", "paid_for": "Both", "metadata": {}},
        {"date": "2026-12-01", "store_name": "省自來水公司水費", "amount": 336, "paid_by": "Kigo", "paid_for": "Both", "metadata": {}},
    ]
    out = classify_transactions(txs, rules=real_rules, categories=CATEGORIES, goals=[], recent_reviewed=[], use_llm=False)

    assert out[0]["category_id"] == "cat-food"
    assert out[0]["paid_for"] == "Both"
    assert out[1]["category_id"] == "cat-food"
    assert out[2]["category_id"] == "cat-food"
    assert out[3]["category_id"] == "cat-transport"
    assert out[4]["category_id"] == "cat-transport"
    assert out[5]["category_id"] == "cat-transport"
    assert out[6]["category_id"] == "cat-transport"
    assert out[7]["category_id"] is None  # multi-category store (全聯) must not auto-classify as food
    assert out[8]["category_id"] is None  # 'hubert' must NOT match 'uber'
    assert out[9]["category_id"] == "cat-util"


def test_match_items_deterministically_ignores_noise_and_flags_conflict():
    item_rules = build_seed_rules(_base_rules(), CATEGORIES)
    hit, conflict = match_items_deterministically(
        [{"name": "塑膠袋"}, {"name": "美式咖啡"}, {"name": "載具折扣"}],
        item_rules,
    )
    assert conflict is False
    assert hit is not None
    assert hit["category_id"] == "cat-food"

    hit2, conflict2 = match_items_deterministically(
        [{"name": "美式咖啡"}, {"name": "幫寶適尿布"}],
        item_rules,
    )
    assert conflict2 is True
    assert hit2 is None
