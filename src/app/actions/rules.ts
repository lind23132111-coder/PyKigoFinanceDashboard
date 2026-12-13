"use server";

import { supabase } from "@/lib/supabase";
import type {
    ClassificationRule,
    ClassificationRuleMatchType,
    ClassificationRuleTarget,
    Expense,
    RecurringBill,
} from "@/types/expenses";
import {
    evaluateRuleAutoLock,
    isMultiCategoryMerchant,
    isOpaqueBankDebitName,
    normalizeMerchantForRule,
    shouldAutoLearnMerchantRule,
} from "@/lib/rules-helpers";

function isMissingRulesTableError(error: any): boolean {
    const msg = String(error?.message || error?.details || error?.hint || "");
    const code = String(error?.code || "");
    return code === "42P01" || code === "PGRST205" || msg.includes("classification_rules");
}

export async function getClassificationRules(): Promise<{
    rules: ClassificationRule[];
    migrationMissing: boolean;
}> {
    if (process.env.NEXT_PUBLIC_DEMO_MODE === "true") {
        return { rules: [], migrationMissing: false };
    }
    const { data, error } = await supabase
        .from("classification_rules")
        .select("*")
        .order("priority", { ascending: true })
        .order("created_at", { ascending: true });

    if (error) {
        if (isMissingRulesTableError(error)) {
            return { rules: [], migrationMissing: true };
        }
        throw error;
    }
    return { rules: (data || []) as ClassificationRule[], migrationMissing: false };
}

export async function lockMerchantRule(params: {
    store_name: string;
    category_id: string;
    paid_for: "Both" | "Kigo" | "PY";
    goal_id?: string | null;
    max_auto_amount?: number | null;
}): Promise<{ rule: ClassificationRule | null; autoLockedOthers: number; skippedReason?: string }> {
    if (process.env.NEXT_PUBLIC_DEMO_MODE === "true") {
        return { rule: null, autoLockedOthers: 0 };
    }
    const rawStore = String(params.store_name || "").trim();
    if (!rawStore || !params.category_id) {
        throw new Error("請先選擇分類再鎖定商戶規則");
    }
    if (isMultiCategoryMerchant(rawStore)) {
        return { rule: null, autoLockedOthers: 0, skippedReason: "多通路商戶請改用發票品項規則" };
    }
    if (isOpaqueBankDebitName(rawStore)) {
        return { rule: null, autoLockedOthers: 0, skippedReason: "銀行無摘要扣款不支援商戶自動鎖定" };
    }

    const norm = normalizeMerchantForRule(rawStore);
    if (norm.length < 2) {
        throw new Error("商戶名稱過短，無法建立規則");
    }

    const payload = {
        rule_key: `merchant:${norm}`,
        match_target: "merchant" as const,
        match_type: "exact" as const,
        pattern: norm,
        display_label: rawStore,
        category_id: params.category_id,
        paid_for: params.paid_for || "Both",
        goal_id: params.goal_id || null,
        auto_approve: true,
        max_auto_amount: params.max_auto_amount ?? null,
        origin: "user_locked" as const,
        priority: 10,
        enabled: true,
        notes: "使用者一鍵鎖定商戶",
        updated_at: new Date().toISOString(),
    };

    const { data, error } = await supabase
        .from("classification_rules")
        .upsert(payload, { onConflict: "rule_key" })
        .select()
        .single();

    if (error) {
        if (isMissingRulesTableError(error)) {
            return { rule: null, autoLockedOthers: 0, skippedReason: "尚未建立 classification_rules 資料表" };
        }
        throw error;
    }

    const applyRes = await applyRulesToUnreviewed();
    return {
        rule: data as ClassificationRule,
        autoLockedOthers: applyRes.autoLocked,
    };
}

export async function createClassificationRule(params: {
    match_target: ClassificationRuleTarget;
    match_type: ClassificationRuleMatchType;
    pattern: string;
    display_label?: string;
    category_id: string;
    paid_for: "Both" | "Kigo" | "PY";
    goal_id?: string | null;
    auto_approve?: boolean;
    max_auto_amount?: number | null;
    notes?: string;
}): Promise<ClassificationRule> {
    const cleanPattern = String(params.pattern || "").trim();
    if (!cleanPattern) throw new Error("請輸入比對關鍵字或商戶名稱");
    if (!params.category_id) throw new Error("請選擇目標分類");
    if (params.match_target === "merchant" && isMultiCategoryMerchant(cleanPattern)) {
        throw new Error("蝦皮／momo／超商／全聯等雜貨通路不可鎖定商戶名，請改選「發票品項」規則");
    }

    const normalizedKey = normalizeMerchantForRule(cleanPattern) || cleanPattern.toLowerCase();
    const ruleKey = `${params.match_target}:${normalizedKey.slice(0, 64)}`;

    const { data, error } = await supabase
        .from("classification_rules")
        .upsert(
            {
                rule_key: ruleKey,
                match_target: params.match_target,
                match_type: params.match_type,
                pattern: params.match_type === "exact" ? normalizedKey : cleanPattern,
                display_label: params.display_label?.trim() || cleanPattern,
                category_id: params.category_id,
                paid_for: params.paid_for || "Both",
                goal_id: params.goal_id || null,
                auto_approve: params.auto_approve ?? true,
                max_auto_amount: params.max_auto_amount ?? null,
                origin: "user_locked",
                priority: params.match_target === "item" ? 60 : 10,
                enabled: true,
                notes: params.notes?.trim() || "使用者手動建立規則",
                updated_at: new Date().toISOString(),
            },
            { onConflict: "rule_key" }
        )
        .select()
        .single();

    if (error) throw error;
    return data as ClassificationRule;
}

export async function toggleClassificationRule(id: string, enabled: boolean): Promise<ClassificationRule> {
    const { data, error } = await supabase
        .from("classification_rules")
        .update({ enabled, updated_at: new Date().toISOString() })
        .eq("id", id)
        .select()
        .single();
    if (error) throw error;
    return data as ClassificationRule;
}

export async function deleteClassificationRule(id: string): Promise<void> {
    const { error } = await supabase.from("classification_rules").delete().eq("id", id);
    if (error) throw error;
}

export async function applyRulesToUnreviewed(): Promise<{
    scanned: number;
    autoLocked: number;
    categoryUpdated: number;
}> {
    if (process.env.NEXT_PUBLIC_DEMO_MODE === "true") {
        return { scanned: 0, autoLocked: 0, categoryUpdated: 0 };
    }

    const [rulesRes, catRes, recRes, expRes] = await Promise.all([
        getClassificationRules(),
        supabase.from("expense_categories").select("id, name"),
        supabase.from("recurring_bills").select("*").eq("status", "confirmed"),
        supabase
            .from("expenses")
            .select("id, store_name, amount, category_id, paid_for, goal_id, project_label, is_reviewed, is_duplicate, is_dismissed, metadata")
            .eq("is_automated", true)
            .eq("is_reviewed", false)
            .eq("is_dismissed", false)
            .limit(1000),
    ]);

    if (rulesRes.migrationMissing || expRes.error || !expRes.data) {
        return { scanned: 0, autoLocked: 0, categoryUpdated: 0 };
    }

    const categoryNamesById: Record<string, string> = {};
    for (const c of catRes.data || []) {
        categoryNamesById[c.id] = c.name;
    }
    const confirmedRecurring = (recRes.error ? [] : recRes.data || []) as RecurringBill[];
    const unreviewed = expRes.data as Expense[];

    let autoLocked = 0;
    let categoryUpdated = 0;

    for (const exp of unreviewed) {
        const ev = evaluateRuleAutoLock(exp, rulesRes.rules, categoryNamesById, confirmedRecurring);
        const catChanged = Boolean(ev.categoryId && ev.categoryId !== exp.category_id);
        const paidForChanged = Boolean(ev.paidFor && ev.paidFor !== exp.paid_for);
        if (!ev.autoApprove && !catChanged && !paidForChanged) continue;

        const nextMeta: Record<string, unknown> = {
            ...(exp.metadata || {}),
            ...(ev.method
                ? {
                      classification: {
                          method: ev.method,
                          pattern: ev.matchedRule?.pattern,
                          rule_id: ev.matchedRule?.rule_key,
                      },
                  }
                : {}),
            ...(ev.autoApprove
                ? { auto_approved: true, auto_approve_reason: ev.method }
                : { auto_approve_blocked_reason: ev.blockedReason }),
        };
        if (ev.autoApprove) {
            delete nextMeta.auto_approve_blocked_reason;
        }

        const patch: Record<string, unknown> = {
            category_id: ev.categoryId ?? exp.category_id,
            paid_for: ev.paidFor ?? exp.paid_for ?? "Both",
            goal_id: ev.goalId ?? exp.goal_id ?? null,
            project_label: (ev.goalId ?? exp.goal_id) ? "goal" : exp.project_label || "general",
            metadata: nextMeta,
            updated_at: new Date().toISOString(),
        };
        if (ev.autoApprove) {
            patch.is_reviewed = true;
        }

        const { error } = await supabase
            .from("expenses")
            .update(patch)
            .eq("id", exp.id)
            .eq("is_reviewed", false);

        if (!error) {
            if (ev.autoApprove) autoLocked += 1;
            if (catChanged) categoryUpdated += 1;
        }
    }

    return { scanned: unreviewed.length, autoLocked, categoryUpdated };
}

/**
 * Best-effort dual-track auto-learning hook called after human confirmations.
 * Promotes a non-multi-category merchant when its latest 2 human-reviewed expenses share identical (category_id, paid_for).
 */
export async function tryAutoLearnFromConfirmedExpenses(confirmedRows: Expense[]): Promise<number> {
    if (process.env.NEXT_PUBLIC_DEMO_MODE === "true" || !confirmedRows || confirmedRows.length === 0) {
        return 0;
    }
    try {
        const eligible = confirmedRows.filter(
            (r) =>
                r &&
                r.is_reviewed &&
                !r.is_dismissed &&
                r.category_id &&
                Number(r.amount) > 0 &&
                !r.metadata?.auto_approved &&
                !isMultiCategoryMerchant(r.store_name) &&
                !isOpaqueBankDebitName(r.store_name)
        );
        if (eligible.length === 0) return 0;

        const uniqueStores = Array.from(new Set(eligible.map((r) => r.store_name).filter(Boolean)));
        if (uniqueStores.length === 0) return 0;

        // Targeted parallel fetch: only fetch rules, categories, and rows matching the confirmed store names
        const [{ rules, migrationMissing }, catRes, recentRes] = await Promise.all([
            getClassificationRules(),
            supabase.from("expense_categories").select("id, name"),
            supabase
                .from("expenses")
                .select("date, created_at, amount, store_name, category_id, paid_for, is_reviewed, is_dismissed, metadata")
                .eq("is_reviewed", true)
                .eq("is_dismissed", false)
                .gt("amount", 0)
                .in("store_name", uniqueStores)
                .order("date", { ascending: false })
                .limit(50),
        ]);

        if (migrationMissing) return 0;
        const recentReviewed = recentRes.data;
        if (!recentReviewed || recentReviewed.length === 0) return 0;

        const existingKeys = new Set(rules.map((r) => r.rule_key));
        const catNameById = new Map<string, string>();
        for (const c of catRes.data || []) {
            catNameById.set(c.id, c.name);
        }

        const byNormStore = new Map<string, typeof recentReviewed>();
        for (const row of recentReviewed) {
            const norm = normalizeMerchantForRule(row.store_name);
            if (!norm) continue;
            const list = byNormStore.get(norm) || [];
            list.push(row);
            byNormStore.set(norm, list);
        }

        const toInsert: any[] = [];
        for (const row of eligible) {
            const norm = normalizeMerchantForRule(row.store_name);
            const candidate = shouldAutoLearnMerchantRule({
                storeName: row.store_name,
                categoryId: row.category_id,
                categoryName: row.category_id ? catNameById.get(row.category_id) : null,
                paidFor: row.paid_for,
                goalId: row.goal_id,
                recentHumanReviewsForStore: byNormStore.get(norm) || [],
                existingRuleKeys: existingKeys,
            });
            if (candidate) {
                existingKeys.add(candidate.rule_key);
                toInsert.push(candidate);
            }
        }

        if (toInsert.length === 0) return 0;

        const { error } = await supabase
            .from("classification_rules")
            .upsert(toInsert, { onConflict: "rule_key", ignoreDuplicates: true });

        return error ? 0 : toInsert.length;
    } catch {
        return 0;
    }
}
