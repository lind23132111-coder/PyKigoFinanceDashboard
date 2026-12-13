import test from "node:test";
import assert from "node:assert/strict";
import {
    DEFAULT_MAX_AUTO_AMOUNT,
    normalizeMerchantForRule,
    isMultiCategoryMerchant,
    isOpaqueBankDebitName,
    matchItemRulesDeterministically,
    evaluateRuleAutoLock,
    shouldAutoLearnMerchantRule,
} from "../rules-helpers.ts";
import type { ClassificationRule } from "../../types/expenses.ts";

const makeRule = (overrides: Partial<ClassificationRule>): ClassificationRule => ({
    id: "r1",
    rule_key: "merchant:starbucks",
    match_target: "merchant",
    match_type: "contains",
    pattern: "starbucks",
    display_label: "星巴克",
    category_id: "cat-food",
    paid_for: "Both",
    goal_id: null,
    auto_approve: true,
    max_auto_amount: null,
    origin: "user_locked",
    priority: 10,
    enabled: true,
    hit_count: 0,
    last_matched_at: null,
    notes: null,
    created_at: "2026-12-13T00:00:00Z",
    updated_at: "2026-12-13T00:00:00Z",
    ...overrides,
});

test("normalizeMerchantForRule normalizes aliases and multi-category guard blocks convenience/ecommerce", () => {
    assert.equal(normalizeMerchantForRule("統一超商股份有限公司"), "7-eleven股份有限公司");
    assert.equal(isMultiCategoryMerchant("統一超商股份有限公司"), true);
    assert.equal(isMultiCategoryMerchant("樂購蝦皮"), true);
    assert.equal(isMultiCategoryMerchant("富邦媒體科技股份有限公司"), true);
    assert.equal(isMultiCategoryMerchant("星巴克台中門市"), false);
    assert.equal(isOpaqueBankDebitName("渣打活存支出"), true);
    assert.equal(isOpaqueBankDebitName("CD提款 ATM/跨行交易"), true);
    assert.equal(isOpaqueBankDebitName("星巴克"), false);
});

test("matchItemRulesDeterministically locks unanimous invoice items and rejects mixed categories", () => {
    const itemRules: ClassificationRule[] = [
        makeRule({
            id: "i-food",
            rule_key: "item:food",
            match_target: "item",
            match_type: "regex",
            pattern: "拿鐵|鮮乳|飯糰",
            category_id: "cat-food",
        }),
        makeRule({
            id: "i-baby",
            rule_key: "item:baby",
            match_target: "item",
            match_type: "regex",
            pattern: "幫寶適|尿布|濕紙巾",
            category_id: "cat-baby",
        }),
    ];

    const ok = matchItemRulesDeterministically(
        [{ name: "大熱拿鐵", subtotal: 55 }, { name: "購物袋", subtotal: 2 }],
        itemRules
    );
    assert.equal(ok.conflict, false);
    assert.equal(ok.rule?.category_id, "cat-food");

    const mixed = matchItemRulesDeterministically(
        [{ name: "大熱拿鐵", subtotal: 55 }, { name: "幫寶適尿布", subtotal: 450 }],
        itemRules
    );
    assert.equal(mixed.conflict, true);
    assert.equal(mixed.rule, null);
});

test("evaluateRuleAutoLock enforces NT$3,000 cap, utility exemption, and multi-category item-only rule", () => {
    const rules: ClassificationRule[] = [
        makeRule({ id: "r-star", rule_key: "merchant:starbucks", pattern: "starbucks", category_id: "cat-food" }),
        makeRule({ id: "r-util", rule_key: "merchant:taipower", match_type: "regex", pattern: "台電|自來水", category_id: "cat-util" }),
        makeRule({ id: "r-bad-711", rule_key: "merchant:7-eleven", pattern: "7-eleven", category_id: "cat-food" }),
        makeRule({ id: "i-food", rule_key: "item:food", match_target: "item", match_type: "regex", pattern: "拿鐵|鮮乳", category_id: "cat-food" }),
    ];
    const categoryNamesById = { "cat-food": "餐飲外食", "cat-util": "水電瓦斯" };

    // Normal merchant under 3000 -> auto lock
    const r1 = evaluateRuleAutoLock(
        { store_name: "星巴克", amount: 180, is_duplicate: false, is_dismissed: false, metadata: {} },
        rules,
        categoryNamesById
    );
    assert.equal(r1.autoApprove, true);
    assert.equal(r1.categoryId, "cat-food");

    // Normal merchant >= 3000 -> category matched, NOT auto locked
    const r2 = evaluateRuleAutoLock(
        { store_name: "星巴克", amount: DEFAULT_MAX_AUTO_AMOUNT, is_duplicate: false, is_dismissed: false, metadata: {} },
        rules,
        categoryNamesById
    );
    assert.equal(r2.autoApprove, false);
    assert.equal(r2.categoryId, "cat-food");
    assert.equal(r2.blockedReason, "amount_above_cap");

    // Utility >= 3000 -> exempt -> auto lock (both legacy 水電瓦斯 and renamed 居住維護)
    const r3 = evaluateRuleAutoLock(
        { store_name: "台電公司電費", amount: 4550, is_duplicate: false, is_dismissed: false, metadata: {} },
        rules,
        categoryNamesById
    );
    assert.equal(r3.autoApprove, true);
    assert.equal(r3.categoryId, "cat-util");

    const r3b = evaluateRuleAutoLock(
        { store_name: "台電公司電費", amount: 4550, is_duplicate: false, is_dismissed: false, metadata: {} },
        rules,
        { "cat-food": "餐飲外食", "cat-util": "居住維護" }
    );
    assert.equal(r3b.autoApprove, true);
    assert.equal(r3b.categoryId, "cat-util");

    // 7-11 without items -> blocked despite hostile merchant rule
    const r4 = evaluateRuleAutoLock(
        { store_name: "統一超商", amount: 120, is_duplicate: false, is_dismissed: false, metadata: {} },
        rules,
        categoryNamesById
    );
    assert.equal(r4.autoApprove, false);

    // 7-11 with unanimous item -> auto lock via item rule
    const r5 = evaluateRuleAutoLock(
        { store_name: "統一超商", amount: 120, is_duplicate: false, is_dismissed: false, metadata: { items: [{ name: "光泉鮮乳", subtotal: 120 }] } },
        rules,
        categoryNamesById
    );
    assert.equal(r5.autoApprove, true);
    assert.equal(r5.method, "item_rule");
});

test("shouldAutoLearnMerchantRule promotes after 2 consecutive identical human reviews and blocks multi-category/auto-approved", () => {
    const candidate = shouldAutoLearnMerchantRule({
        storeName: "示範早午餐",
        categoryId: "cat-food",
        paidFor: "Both",
        recentHumanReviewsForStore: [
            { date: "2026-12-01", category_id: "cat-food", paid_for: "Both", is_reviewed: true, is_dismissed: false, metadata: {} },
            { date: "2026-12-10", category_id: "cat-food", paid_for: "Both", is_reviewed: true, is_dismissed: false, metadata: {} },
        ],
        existingRuleKeys: new Set(),
    });
    assert.ok(candidate);
    assert.equal(candidate.rule_key, "merchant:示範早午餐");
    assert.equal(candidate.origin, "auto_learned");

    // Blocked when store is multi-category
    const blockedMulti = shouldAutoLearnMerchantRule({
        storeName: "統一超商",
        categoryId: "cat-food",
        paidFor: "Both",
        recentHumanReviewsForStore: [
            { date: "2026-12-01", category_id: "cat-food", paid_for: "Both", is_reviewed: true, is_dismissed: false, metadata: {} },
            { date: "2026-12-10", category_id: "cat-food", paid_for: "Both", is_reviewed: true, is_dismissed: false, metadata: {} },
        ],
        existingRuleKeys: new Set(),
    });
    assert.equal(blockedMulti, null);

    // Blocked when prior row was auto_approved
    const blockedAuto = shouldAutoLearnMerchantRule({
        storeName: "示範咖啡",
        categoryId: "cat-food",
        paidFor: "Both",
        recentHumanReviewsForStore: [
            { date: "2026-12-01", category_id: "cat-food", paid_for: "Both", is_reviewed: true, is_dismissed: false, metadata: { auto_approved: true } },
            { date: "2026-12-10", category_id: "cat-food", paid_for: "Both", is_reviewed: true, is_dismissed: false, metadata: {} },
        ],
        existingRuleKeys: new Set(),
    });
    assert.equal(blockedAuto, null);

    // Blocked when a prior row was a negative refund
    const blockedRefund = shouldAutoLearnMerchantRule({
        storeName: "示範退款店",
        categoryId: "cat-food",
        paidFor: "Both",
        recentHumanReviewsForStore: [
            { date: "2026-12-01", amount: -150, category_id: "cat-food", paid_for: "Both", is_reviewed: true, is_dismissed: false, metadata: {} },
            { date: "2026-12-10", amount: 150, category_id: "cat-food", paid_for: "Both", is_reviewed: true, is_dismissed: false, metadata: {} },
        ],
        existingRuleKeys: new Set(),
    });
    assert.equal(blockedRefund, null);

    // Blocked when category is 雜項 or 未辨識
    const blockedMisc = shouldAutoLearnMerchantRule({
        storeName: "示範雜項店",
        categoryId: "cat-misc",
        categoryName: "雜項",
        paidFor: "Both",
        recentHumanReviewsForStore: [
            { date: "2026-12-01", amount: 150, category_id: "cat-misc", paid_for: "Both", is_reviewed: true, is_dismissed: false, metadata: {} },
            { date: "2026-12-10", amount: 180, category_id: "cat-misc", paid_for: "Both", is_reviewed: true, is_dismissed: false, metadata: {} },
        ],
        existingRuleKeys: new Set(),
    });
    assert.equal(blockedMisc, null);

    const blockedUnk = shouldAutoLearnMerchantRule({
        storeName: "示範未辨識店",
        categoryId: "cat-unk",
        categoryName: "未辨識",
        paidFor: "Both",
        recentHumanReviewsForStore: [
            { date: "2026-12-01", amount: 150, category_id: "cat-unk", paid_for: "Both", is_reviewed: true, is_dismissed: false, metadata: {} },
            { date: "2026-12-10", amount: 180, category_id: "cat-unk", paid_for: "Both", is_reviewed: true, is_dismissed: false, metadata: {} },
        ],
        existingRuleKeys: new Set(),
    });
    assert.equal(blockedUnk, null);
});

test("evaluateRuleAutoLock exempts confirmed recurring bills within 1.5x tolerance and blocks spikes", () => {
    const confirmedRecurring = [
        {
            id: "rb-1",
            fingerprint: "fp-1",
            name: "示範托嬰月費",
            owner: "Kigo" as const,
            bill_group: "living" as const,
            cadence: "monthly" as const,
            status: "confirmed" as const,
            expected_amount: 18000,
            category_id: "cat-baby",
            observed_count: 3,
            created_at: "2026-12-01T00:00:00Z",
            updated_at: "2026-12-01T00:00:00Z",
        },
    ];
    const catNames = { "cat-baby": "育兒用品" };

    const ok = evaluateRuleAutoLock(
        { store_name: "示範托嬰月費", amount: 18500, is_duplicate: false, is_dismissed: false, metadata: {} },
        [],
        catNames,
        confirmedRecurring
    );
    assert.equal(ok.autoApprove, true);
    assert.equal(ok.method, "confirmed_recurring");

    const spike = evaluateRuleAutoLock(
        { store_name: "示範托嬰月費", amount: 45000, is_duplicate: false, is_dismissed: false, metadata: {} },
        [],
        catNames,
        confirmedRecurring
    );
    assert.equal(spike.autoApprove, false);
    assert.equal(spike.blockedReason, "amount_above_cap");
});
