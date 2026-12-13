"use client";

import React, { useMemo, useState } from "react";
import {
    Lock,
    Sparkles,
    Tag,
    Trash2,
    Plus,
    Play,
    CheckCircle2,
    ShieldCheck,
    PauseCircle,
} from "lucide-react";
import { cn } from "@/lib/utils";
import type {
    ClassificationRule,
    ClassificationRuleMatchType,
    ClassificationRuleTarget,
    ExpenseCategory,
} from "@/types/expenses";
import {
    applyRulesToUnreviewed,
    createClassificationRule,
    deleteClassificationRule,
    toggleClassificationRule,
} from "@/app/actions/rules";

interface ClassificationRulesPanelProps {
    rules: ClassificationRule[];
    categories: ExpenseCategory[];
    migrationMissing: boolean;
    onRefresh: () => Promise<void> | void;
    onExpensesChanged: () => Promise<void> | void;
}

const ORIGIN_META: Record<
    ClassificationRule["origin"],
    { label: string; badgeClass: string }
> = {
    user_locked: {
        label: "手動鎖定",
        badgeClass: "bg-emerald-50 text-emerald-700 border-emerald-200",
    },
    auto_learned: {
        label: "連續 2 次自動學習",
        badgeClass: "bg-indigo-50 text-indigo-700 border-indigo-200",
    },
    seed: {
        label: "內建預設",
        badgeClass: "bg-slate-100 text-slate-600 border-slate-200",
    },
};

export function ClassificationRulesPanel({
    rules,
    categories,
    migrationMissing,
    onRefresh,
    onExpensesChanged,
}: ClassificationRulesPanelProps) {
    const [busyId, setBusyId] = useState<string | null>(null);
    const [applying, setApplying] = useState(false);
    const [applyMsg, setApplyMsg] = useState<string | null>(null);
    const [filterTarget, setFilterTarget] = useState<"all" | "merchant" | "item">("all");

    // Quick-add state
    const [showAdd, setShowAdd] = useState(false);
    const [matchTarget, setMatchTarget] = useState<ClassificationRuleTarget>("merchant");
    const [matchType, setMatchType] = useState<ClassificationRuleMatchType>("contains");
    const [pattern, setPattern] = useState("");
    const [displayLabel, setDisplayLabel] = useState("");
    const [categoryId, setCategoryId] = useState("");
    const [paidFor, setPaidFor] = useState<"Both" | "Kigo" | "PY">("Both");
    const [maxAmount, setMaxAmount] = useState("");
    const [saving, setSaving] = useState(false);

    const catById = useMemo(() => {
        const map = new Map<string, ExpenseCategory>();
        for (const c of categories) map.set(c.id, c);
        return map;
    }, [categories]);

    const filteredRules = useMemo(() => {
        return rules.filter((r) => filterTarget === "all" || r.match_target === filterTarget);
    }, [rules, filterTarget]);

    const stats = useMemo(() => {
        const enabled = rules.filter((r) => r.enabled).length;
        const itemCount = rules.filter((r) => r.enabled && r.match_target === "item").length;
        const learnedCount = rules.filter((r) => r.enabled && r.origin === "auto_learned").length;
        const lockedCount = rules.filter((r) => r.enabled && r.origin === "user_locked").length;
        return { enabled, itemCount, learnedCount, lockedCount };
    }, [rules]);

    const handleApplyAll = async () => {
        setApplying(true);
        setApplyMsg(null);
        try {
            const res = await applyRulesToUnreviewed();
            setApplyMsg(
                `已掃描 ${res.scanned} 筆待審：自動鎖定 ${res.autoLocked} 筆、更新分類 ${res.categoryUpdated} 筆。`
            );
            await Promise.all([onRefresh(), onExpensesChanged()]);
        } catch (err: any) {
            alert(`套用規則失敗：${err?.message || "未知錯誤"}`);
        } finally {
            setApplying(false);
        }
    };

    const handleToggle = async (rule: ClassificationRule) => {
        setBusyId(rule.id);
        try {
            await toggleClassificationRule(rule.id, !rule.enabled);
            await onRefresh();
        } catch (err: any) {
            alert(`更新規則狀態失敗：${err?.message || "未知錯誤"}`);
        } finally {
            setBusyId(null);
        }
    };

    const handleDelete = async (rule: ClassificationRule) => {
        if (!confirm(`確定要刪除規則「${rule.display_label || rule.pattern}」嗎？`)) return;
        setBusyId(rule.id);
        try {
            await deleteClassificationRule(rule.id);
            await onRefresh();
        } catch (err: any) {
            alert(`刪除規則失敗：${err?.message || "未知錯誤"}`);
        } finally {
            setBusyId(null);
        }
    };

    const handleCreate = async (e: React.FormEvent) => {
        e.preventDefault();
        setSaving(true);
        try {
            await createClassificationRule({
                match_target: matchTarget,
                match_type: matchType,
                pattern,
                display_label: displayLabel || undefined,
                category_id: categoryId,
                paid_for: paidFor,
                max_auto_amount: maxAmount.trim() ? Number(maxAmount) : null,
            });
            setPattern("");
            setDisplayLabel("");
            setMaxAmount("");
            setShowAdd(false);
            await onRefresh();
        } catch (err: any) {
            alert(err?.message || "建立規則失敗");
        } finally {
            setSaving(false);
        }
    };

    if (migrationMissing) {
        return (
            <div className="bg-amber-50 border border-amber-200 rounded-3xl p-8 text-amber-900">
                <h3 className="text-lg font-black mb-2">尚未套用 V5 自動規則資料庫遷移</h3>
                <p className="text-sm font-medium">
                    請先執行 <code>supabase/migrations/20261213_classification_rules_v5.sql</code> 建立{" "}
                    <code>classification_rules</code> 資料表。
                </p>
            </div>
        );
    }

    return (
        <div className="space-y-6">
            {/* Policy Banner */}
            <div className="bg-gradient-to-br from-emerald-50/80 via-white to-indigo-50/50 border border-emerald-100 rounded-3xl p-6 shadow-sm">
                <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
                    <div className="space-y-1.5">
                        <div className="inline-flex items-center gap-2 text-emerald-700 font-black text-sm">
                            <ShieldCheck className="w-5 h-5" />
                            保守自動鎖死模式（零誤判優先）
                        </div>
                        <p className="text-xs md:text-sm text-gray-600 font-medium leading-relaxed">
                            僅<strong>確定規則</strong>、<strong>發票品項規則</strong>（多通路超商／全聯／電商專用）與
                            <strong>已確認固定支出</strong>會自動標記為已審核；單筆{" "}
                            <span className="font-black text-gray-900">≥ NT$3,000</span>（水電／房貸／固定支出除外）、退款、無摘要銀行扣款、混合品項與所有純 AI 推測皆保留待你確認。非多通路商戶只要<strong>連續 2 次人工確認同一分類</strong>就會自動沉澱為規則。
                        </p>
                    </div>
                    <div className="flex items-center gap-2 shrink-0">
                        <button
                            type="button"
                            onClick={() => setShowAdd(!showAdd)}
                            className="inline-flex items-center gap-1.5 px-4 py-2.5 rounded-2xl bg-white hover:bg-gray-50 border border-gray-200 text-xs font-black text-gray-800 shadow-sm transition-colors"
                        >
                            <Plus className="w-4 h-4" />
                            新增規則
                        </button>
                        <button
                            type="button"
                            disabled={applying}
                            onClick={handleApplyAll}
                            className="inline-flex items-center gap-1.5 px-4 py-2.5 rounded-2xl bg-emerald-600 hover:bg-emerald-700 disabled:bg-emerald-300 text-white text-xs font-black shadow-md transition-colors"
                        >
                            <Play className="w-3.5 h-3.5" />
                            {applying ? "套用中..." : "立即套用現有待審"}
                        </button>
                    </div>
                </div>

                {applyMsg && (
                    <div className="mt-4 px-4 py-2.5 rounded-2xl bg-emerald-100/70 border border-emerald-200 text-xs font-bold text-emerald-800 flex items-center gap-2">
                        <CheckCircle2 className="w-4 h-4 shrink-0" />
                        {applyMsg}
                    </div>
                )}

                <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mt-5">
                    <div className="bg-white/90 border border-gray-100 rounded-2xl p-3.5">
                        <div className="text-[11px] font-bold text-gray-400">啟用中規則</div>
                        <div className="text-2xl font-black text-gray-900 mt-0.5">{stats.enabled}</div>
                    </div>
                    <div className="bg-white/90 border border-gray-100 rounded-2xl p-3.5">
                        <div className="text-[11px] font-bold text-gray-400">發票品項規則</div>
                        <div className="text-2xl font-black text-amber-600 mt-0.5">{stats.itemCount}</div>
                    </div>
                    <div className="bg-white/90 border border-gray-100 rounded-2xl p-3.5">
                        <div className="text-[11px] font-bold text-gray-400">自動學習沉澱</div>
                        <div className="text-2xl font-black text-indigo-600 mt-0.5">{stats.learnedCount}</div>
                    </div>
                    <div className="bg-white/90 border border-gray-100 rounded-2xl p-3.5">
                        <div className="text-[11px] font-bold text-gray-400">手動鎖定商戶</div>
                        <div className="text-2xl font-black text-emerald-600 mt-0.5">{stats.lockedCount}</div>
                    </div>
                </div>
            </div>

            {/* Quick Add Form */}
            {showAdd && (
                <form
                    onSubmit={handleCreate}
                    className="bg-white border border-indigo-100 rounded-3xl p-6 shadow-sm space-y-4"
                >
                    <h4 className="text-sm font-black text-gray-900 flex items-center gap-2">
                        <Sparkles className="w-4 h-4 text-indigo-500" />
                        新增自動鎖死規則
                    </h4>
                    <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                        <div>
                            <label className="block text-[11px] font-bold text-gray-500 mb-1">比對對象</label>
                            <select
                                value={matchTarget}
                                onChange={(e) => setMatchTarget(e.target.value as ClassificationRuleTarget)}
                                className="w-full rounded-xl border border-gray-200 px-3 py-2 text-xs font-bold"
                            >
                                <option value="merchant">商戶名稱（單一類型店家）</option>
                                <option value="item">發票品項（適用超商／全聯／電商）</option>
                            </select>
                        </div>
                        <div>
                            <label className="block text-[11px] font-bold text-gray-500 mb-1">比對方式</label>
                            <select
                                value={matchType}
                                onChange={(e) => setMatchType(e.target.value as ClassificationRuleMatchType)}
                                className="w-full rounded-xl border border-gray-200 px-3 py-2 text-xs font-bold"
                            >
                                <option value="contains">包含關鍵字</option>
                                <option value="exact">完全相符</option>
                                <option value="regex">正則表達式（可用 | 分隔多關鍵字）</option>
                            </select>
                        </div>
                        <div>
                            <label className="block text-[11px] font-bold text-gray-500 mb-1">關鍵字 / Pattern</label>
                            <input
                                type="text"
                                required
                                value={pattern}
                                onChange={(e) => setPattern(e.target.value)}
                                placeholder={matchTarget === "item" ? "例如：貓砂|貓糧|罐頭" : "例如：星巴克"}
                                className="w-full rounded-xl border border-gray-200 px-3 py-2 text-xs font-bold"
                            />
                        </div>
                    </div>

                    <div className="grid grid-cols-1 md:grid-cols-4 gap-3">
                        <div>
                            <label className="block text-[11px] font-bold text-gray-500 mb-1">歸類分類</label>
                            <select
                                required
                                value={categoryId}
                                onChange={(e) => setCategoryId(e.target.value)}
                                className="w-full rounded-xl border border-gray-200 px-3 py-2 text-xs font-bold"
                            >
                                <option value="">請選擇分類...</option>
                                {categories.map((c) => (
                                    <option key={c.id} value={c.id}>
                                        {c.name}
                                    </option>
                                ))}
                            </select>
                        </div>
                        <div>
                            <label className="block text-[11px] font-bold text-gray-500 mb-1">分攤對象</label>
                            <select
                                value={paidFor}
                                onChange={(e) => setPaidFor(e.target.value as "Both" | "Kigo" | "PY")}
                                className="w-full rounded-xl border border-gray-200 px-3 py-2 text-xs font-bold"
                            >
                                <option value="Both">Both（夫妻共同）</option>
                                <option value="Kigo">Kigo 個人</option>
                                <option value="PY">PY 個人</option>
                            </select>
                        </div>
                        <div>
                            <label className="block text-[11px] font-bold text-gray-500 mb-1">
                                金額上限覆寫（空白 = NT$3,000）
                            </label>
                            <input
                                type="number"
                                min={0}
                                value={maxAmount}
                                onChange={(e) => setMaxAmount(e.target.value)}
                                placeholder="3000"
                                className="w-full rounded-xl border border-gray-200 px-3 py-2 text-xs font-bold"
                            />
                        </div>
                        <div>
                            <label className="block text-[11px] font-bold text-gray-500 mb-1">規則顯示名稱（選填）</label>
                            <input
                                type="text"
                                value={displayLabel}
                                onChange={(e) => setDisplayLabel(e.target.value)}
                                placeholder="例如：毛孩日用品"
                                className="w-full rounded-xl border border-gray-200 px-3 py-2 text-xs font-bold"
                            />
                        </div>
                    </div>

                    <div className="flex justify-end gap-2">
                        <button
                            type="button"
                            onClick={() => setShowAdd(false)}
                            className="px-4 py-2 rounded-xl text-xs font-bold text-gray-500 hover:bg-gray-100"
                        >
                            取消
                        </button>
                        <button
                            type="submit"
                            disabled={saving}
                            className="px-5 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-black shadow-sm"
                        >
                            {saving ? "儲存中..." : "儲存規則"}
                        </button>
                    </div>
                </form>
            )}

            {/* Filter Pills */}
            <div className="flex items-center gap-2">
                {(
                    [
                        ["all", `全部規則 (${rules.length})`],
                        ["item", `發票品項規則 (${rules.filter((r) => r.match_target === "item").length})`],
                        ["merchant", `商戶鎖定規則 (${rules.filter((r) => r.match_target === "merchant").length})`],
                    ] as const
                ).map(([key, label]) => (
                    <button
                        key={key}
                        type="button"
                        onClick={() => setFilterTarget(key)}
                        className={cn(
                            "px-3.5 py-1.5 rounded-xl text-xs font-black transition-all",
                            filterTarget === key
                                ? "bg-gray-900 text-white shadow-sm"
                                : "bg-white text-gray-500 border border-gray-200 hover:text-gray-900"
                        )}
                    >
                        {label}
                    </button>
                ))}
            </div>

            {/* Rules List */}
            <div className="bg-white border border-gray-100 rounded-3xl overflow-hidden shadow-sm divide-y divide-gray-100">
                {filteredRules.length === 0 ? (
                    <div className="p-10 text-center text-sm font-bold text-gray-400">
                        目前尚無此類別規則。
                    </div>
                ) : (
                    filteredRules.map((rule) => {
                        const cat = catById.get(rule.category_id);
                        const originMeta = ORIGIN_META[rule.origin] || ORIGIN_META.seed;
                        return (
                            <div
                                key={rule.id}
                                className={cn(
                                    "p-4 md:p-5 flex flex-col md:flex-row md:items-center justify-between gap-3 transition-colors",
                                    !rule.enabled && "opacity-55 bg-gray-50/70"
                                )}
                            >
                                <div className="space-y-1 min-w-0">
                                    <div className="flex items-center gap-2 flex-wrap">
                                        <span
                                            className={cn(
                                                "inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-black border",
                                                rule.match_target === "item"
                                                    ? "bg-amber-50 text-amber-700 border-amber-200"
                                                    : "bg-sky-50 text-sky-700 border-sky-200"
                                            )}
                                        >
                                            {rule.match_target === "item" ? (
                                                <>
                                                    <Tag className="w-2.5 h-2.5" /> 發票品項
                                                </>
                                            ) : (
                                                <>
                                                    <Lock className="w-2.5 h-2.5" /> 商戶
                                                </>
                                            )}
                                        </span>
                                        <span className="font-black text-sm text-gray-900 truncate">
                                            {rule.display_label || rule.pattern}
                                        </span>
                                        <span
                                            className={cn(
                                                "px-2 py-0.5 rounded-full text-[10px] font-bold border",
                                                originMeta.badgeClass
                                            )}
                                        >
                                            {originMeta.label}
                                        </span>
                                    </div>
                                    <div className="text-[11px] text-gray-500 font-medium flex items-center gap-2 flex-wrap">
                                        <span>
                                            分類：<strong className="text-gray-800">{cat?.name || "未知分類"}</strong>
                                        </span>
                                        <span>•</span>
                                        <span>
                                            分攤：<strong className="text-gray-800">{rule.paid_for}</strong>
                                        </span>
                                        <span>•</span>
                                        <span>
                                            上限：
                                            <strong className="text-gray-800">
                                                {rule.max_auto_amount != null
                                                    ? `NT$ ${Number(rule.max_auto_amount).toLocaleString()}`
                                                    : "NT$ 3,000（水電房貸免限）"}
                                            </strong>
                                        </span>
                                        <span className="text-[10px] text-gray-400 font-mono truncate max-w-xs md:max-w-md">
                                            [{rule.match_type}] {rule.pattern}
                                        </span>
                                    </div>
                                </div>

                                <div className="flex items-center gap-2 shrink-0">
                                    <button
                                        type="button"
                                        disabled={busyId === rule.id}
                                        onClick={() => handleToggle(rule)}
                                        className={cn(
                                            "inline-flex items-center gap-1 px-3 py-1.5 rounded-xl text-[11px] font-black border transition-colors",
                                            rule.enabled
                                                ? "bg-white border-gray-200 text-gray-700 hover:bg-gray-50"
                                                : "bg-emerald-600 border-emerald-600 text-white hover:bg-emerald-700"
                                        )}
                                    >
                                        {rule.enabled ? (
                                            <>
                                                <PauseCircle className="w-3.5 h-3.5" /> 停用
                                            </>
                                        ) : (
                                            <>
                                                <CheckCircle2 className="w-3.5 h-3.5" /> 啟用
                                            </>
                                        )}
                                    </button>
                                    <button
                                        type="button"
                                        disabled={busyId === rule.id}
                                        onClick={() => handleDelete(rule)}
                                        className="p-2 rounded-xl text-gray-400 hover:text-rose-600 hover:bg-rose-50 transition-colors"
                                        title="刪除規則"
                                    >
                                        <Trash2 className="w-4 h-4" />
                                    </button>
                                </div>
                            </div>
                        );
                    })
                )}
            </div>
        </div>
    );
}
