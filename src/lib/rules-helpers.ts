import type {
    ClassificationRule,
    ExpenseLineItem,
    ExpenseMetadata,
    RecurringBill,
} from "../types/expenses.ts";

export const DEFAULT_MAX_AUTO_AMOUNT = 3000;
export const AMOUNT_CAP_EXEMPT_CATEGORIES = new Set(["居住維護", "水電瓦斯", "房貸"]);
export const NON_LEARNABLE_CATEGORY_NAMES = new Set(["雜項", "未辨識"]);
export const CONFIRMED_RECURRING_SPIKE_RATIO = 1.5;

const STORE_ALIASES: Record<string, string> = {
    "統一超商": "7-eleven",
    "統一超商股份": "7-eleven",
    "7-11": "7-eleven",
    "全家便利商店": "全家",
    "全聯實業": "全聯",
    "全聯福利中心": "全聯",
    "好市多": "costco",
    "星巴克": "starbucks",
    "優食台灣": "uber eats",
    "ubereats": "uber eats",
    "富胖達": "foodpanda",
    "富邦媒體科技": "momo",
    "富邦momo": "momo",
    "酷澎": "coupang",
};

const MULTI_CATEGORY_TOKENS = [
    "蝦皮",
    "momo",
    "富邦媒體",
    "pchome",
    "coupang",
    "酷澎",
    "全聯",
    "costco",
    "好市多",
    "家樂福",
    "大潤發",
    "7-eleven",
    "統一超商",
    "全家",
    "line pay",
    "linepay",
    "街口",
    "ecpay",
    "綠界",
];

const OPAQUE_BANK_DEBIT_RE =
    /(渣打活存支出|CD提款|ATM\/跨行|CD轉出|數位跨行|跨行轉出|現金提款|活存轉出)/i;

const NOISE_ITEM_RE =
    /(購物袋|塑膠袋|提袋|載具|折扣|折價|優惠折|點數折|滿額折|運費折|免稅|紅利折|贈品|發票捐|低溫促|印花|折價券|促銷)/i;

export function normalizeMerchantForRule(raw: string | null | undefined): string {
    let s = (raw || "").normalize("NFKC").toLowerCase().trim();
    s = s.replace(/\s+/g, " ");
    for (const [k, v] of Object.entries(STORE_ALIASES)) {
        s = s.replaceAll(k.toLowerCase(), v.toLowerCase());
    }
    s = s.replace(/\s*\/\s*tw$/i, "").trim();
    return s;
}

export function isMultiCategoryMerchant(storeName: string | null | undefined): boolean {
    const norm = normalizeMerchantForRule(storeName);
    if (!norm) return false;
    return MULTI_CATEGORY_TOKENS.some((tok) => norm.includes(tok.toLowerCase()));
}

export function isOpaqueBankDebitName(storeName: string | null | undefined): boolean {
    return OPAQUE_BANK_DEBIT_RE.test(storeName || "");
}

function matchPattern(text: string, pattern: string, matchType: string): boolean {
    if (!text || !pattern) return false;
    if (matchType === "exact") {
        return text.trim().toLowerCase() === pattern.trim().toLowerCase();
    }
    if (matchType === "contains") {
        return text.toLowerCase().includes(pattern.trim().toLowerCase());
    }
    try {
        return new RegExp(pattern, "i").test(text);
    } catch {
        return false;
    }
}

export function matchItemRulesDeterministically(
    items: ExpenseLineItem[] | null | undefined,
    rules: ClassificationRule[]
): { rule: ClassificationRule | null; conflict: boolean } {
    if (!items || items.length === 0) return { rule: null, conflict: false };
    const itemRules = rules
        .filter((r) => r.enabled && r.match_target === "item")
        .sort((a, b) => a.priority - b.priority || a.rule_key.localeCompare(b.rule_key));
    if (itemRules.length === 0) return { rule: null, conflict: false };

    const matchedCategories = new Set<string>();
    const matchedRules: ClassificationRule[] = [];

    for (const item of items) {
        const name = String(item?.name || "").trim();
        if (!name || NOISE_ITEM_RE.test(name)) continue;
        const normItem = normalizeMerchantForRule(name);
        for (const rule of itemRules) {
            if (matchPattern(normItem, rule.pattern, rule.match_type)) {
                matchedCategories.add(rule.category_id);
                matchedRules.push(rule);
                break;
            }
        }
    }

    if (matchedCategories.size > 1) return { rule: null, conflict: true };
    if (matchedCategories.size === 1 && matchedRules.length > 0) {
        return { rule: matchedRules[0], conflict: false };
    }
    return { rule: null, conflict: false };
}

export interface AutoLockEvaluation {
    matchedRule: ClassificationRule | null;
    categoryId: string | null;
    paidFor: "Both" | "Kigo" | "PY" | null;
    goalId: string | null;
    method: "db_rule" | "item_rule" | "confirmed_recurring" | null;
    autoApprove: boolean;
    blockedReason: string | null;
}

export function evaluateRuleAutoLock(
    expense: {
        store_name: string;
        amount: number;
        is_duplicate?: boolean;
        is_dismissed?: boolean;
        category_id?: string | null;
        paid_for?: string | null;
        goal_id?: string | null;
        metadata?: ExpenseMetadata | null;
    },
    rules: ClassificationRule[],
    categoryNamesById: Record<string, string>,
    confirmedRecurring: RecurringBill[] = [],
    maxAutoAmount: number = DEFAULT_MAX_AUTO_AMOUNT
): AutoLockEvaluation {
    const storeName = String(expense.store_name || "");
    const storeNorm = normalizeMerchantForRule(storeName);
    const amt = Number(expense.amount) || 0;
    const isMulti = isMultiCategoryMerchant(storeName);
    const isOpaque = isOpaqueBankDebitName(storeName);
    const items = Array.isArray(expense.metadata?.items) ? expense.metadata!.items! : [];

    let matchedRule: ClassificationRule | null = null;
    let categoryId: string | null = null;
    let paidFor: "Both" | "Kigo" | "PY" | null = null;
    let goalId: string | null = null;
    let method: AutoLockEvaluation["method"] = null;
    let exemptCap = false;
    let blockedReason: string | null = null;

    // 1. Confirmed recurring bills
    if (amt > 0 && storeNorm) {
        for (const bill of confirmedRecurring) {
            if (bill.status !== "confirmed") continue;
            const bNorm = normalizeMerchantForRule(bill.name);
            if (!bNorm || bNorm.length < 2) continue;
            if (storeNorm.includes(bNorm) || bNorm.includes(storeNorm)) {
                const cat = bill.category_id || expense.category_id || null;
                if (cat) {
                    categoryId = cat;
                    paidFor = (expense.paid_for as "Both" | "Kigo" | "PY") || "Both";
                    goalId = expense.goal_id || null;
                    method = "confirmed_recurring";
                    const expected = Number(bill.expected_amount) || 0;
                    if (expected <= 0 || amt <= expected * CONFIRMED_RECURRING_SPIKE_RATIO) {
                        exemptCap = true;
                    } else {
                        blockedReason = "amount_above_cap";
                    }
                    break;
                }
            }
        }
    }

    // 2. Multi-category -> item rules ONLY
    if (!method && isMulti) {
        const { rule, conflict } = matchItemRulesDeterministically(items, rules);
        if (rule) {
            matchedRule = rule;
            categoryId = rule.category_id;
            paidFor = rule.paid_for;
            goalId = rule.goal_id || null;
            method = "item_rule";
        } else {
            blockedReason = conflict ? "mixed_invoice_items" : "multi_category_no_item_match";
        }
    }

    // 3. Non-multi-category -> merchant rules first, then item rules
    if (!method && !isMulti && !isOpaque) {
        const merchantRules = rules
            .filter((r) => r.enabled && r.match_target === "merchant")
            .sort((a, b) => a.priority - b.priority || a.rule_key.localeCompare(b.rule_key));
        for (const rule of merchantRules) {
            if (matchPattern(storeNorm, rule.pattern, rule.match_type) || matchPattern(storeName, rule.pattern, rule.match_type)) {
                matchedRule = rule;
                categoryId = rule.category_id;
                paidFor = rule.paid_for;
                goalId = rule.goal_id || null;
                method = "db_rule";
                break;
            }
        }
        if (!method && items.length > 0) {
            const { rule } = matchItemRulesDeterministically(items, rules);
            if (rule) {
                matchedRule = rule;
                categoryId = rule.category_id;
                paidFor = rule.paid_for;
                goalId = rule.goal_id || null;
                method = "item_rule";
            }
        }
    }

    // Safety gates
    let autoApprove = false;
    if (expense.is_duplicate) {
        blockedReason = "duplicate_flagged";
    } else if (expense.is_dismissed) {
        blockedReason = "dismissed";
    } else if (amt <= 0) {
        blockedReason = "non_positive_amount";
    } else if (isOpaque && method !== "confirmed_recurring") {
        blockedReason = "opaque_bank_debit";
    } else if (!method || !categoryId) {
        blockedReason = blockedReason || "non_deterministic_classification";
    } else if (matchedRule && !matchedRule.auto_approve) {
        blockedReason = "rule_auto_approve_disabled";
    } else if (blockedReason !== null) {
        autoApprove = false;
    } else {
        const catName = categoryNamesById[categoryId] || "";
        const cap = matchedRule?.max_auto_amount != null ? Number(matchedRule.max_auto_amount) : maxAutoAmount;
        if (exemptCap || AMOUNT_CAP_EXEMPT_CATEGORIES.has(catName) || amt < cap) {
            autoApprove = true;
        } else {
            blockedReason = "amount_above_cap";
        }
    }

    return {
        matchedRule,
        categoryId,
        paidFor,
        goalId,
        method,
        autoApprove,
        blockedReason,
    };
}

export interface AutoLearnPayload {
    rule_key: string;
    match_target: "merchant";
    match_type: "exact";
    pattern: string;
    display_label: string;
    category_id: string;
    paid_for: "Both" | "Kigo" | "PY";
    goal_id: string | null;
    auto_approve: true;
    origin: "auto_learned";
    priority: number;
    enabled: true;
    notes: string;
}

export function shouldAutoLearnMerchantRule(params: {
    storeName: string;
    categoryId: string | null | undefined;
    categoryName?: string | null;
    paidFor: string | null | undefined;
    goalId?: string | null;
    recentHumanReviewsForStore: Array<{
        date?: string;
        created_at?: string;
        amount?: number;
        category_id?: string | null;
        paid_for?: string | null;
        is_reviewed?: boolean;
        is_dismissed?: boolean;
        metadata?: ExpenseMetadata | null;
    }>;
    existingRuleKeys: Set<string>;
    minConsecutive?: number;
}): AutoLearnPayload | null {
    const minConsecutive = params.minConsecutive ?? 2;
    const rawStore = String(params.storeName || "").trim();
    if (!rawStore || !params.categoryId) return null;
    if (params.categoryName && NON_LEARNABLE_CATEGORY_NAMES.has(params.categoryName.trim())) return null;
    if (isMultiCategoryMerchant(rawStore) || isOpaqueBankDebitName(rawStore)) return null;

    const norm = normalizeMerchantForRule(rawStore);
    if (norm.length < 2) return null;

    const ruleKey = `merchant:${norm}`;
    if (params.existingRuleKeys.has(ruleKey)) return null;

    const humanOnly = params.recentHumanReviewsForStore
        .filter(
            (r) =>
                r.is_reviewed &&
                !r.is_dismissed &&
                r.category_id &&
                !r.metadata?.auto_approved &&
                (r.amount === undefined || Number(r.amount) > 0)
        )
        .sort(
            (a, b) =>
                String(a.date || "").localeCompare(String(b.date || "")) ||
                String(a.created_at || "").localeCompare(String(b.created_at || ""))
        );

    if (humanOnly.length < minConsecutive) return null;
    const tail = humanOnly.slice(-minConsecutive);
    const paidForNorm = (params.paidFor === "Kigo" || params.paidFor === "PY" ? params.paidFor : "Both") as
        | "Both"
        | "Kigo"
        | "PY";

    const allMatch = tail.every(
        (r) => r.category_id === params.categoryId && (r.paid_for || "Both") === paidForNorm
    );
    if (!allMatch) return null;

    return {
        rule_key: ruleKey,
        match_target: "merchant",
        match_type: "exact",
        pattern: norm,
        display_label: rawStore,
        category_id: params.categoryId,
        paid_for: paidForNorm,
        goal_id: params.goalId || null,
        auto_approve: true,
        origin: "auto_learned",
        priority: 50,
        enabled: true,
        notes: `連續 ${minConsecutive} 次人工確認一致自動學習`,
    };
}
