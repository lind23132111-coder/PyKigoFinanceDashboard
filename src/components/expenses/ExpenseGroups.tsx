"use client";

import React, { useState, useEffect, useCallback, useMemo, useDeferredValue, useRef, memo } from 'react';
import {
    Receipt,
    Trash2,
    ChevronRight,
    ChevronDown,
    Calendar,
    X,
    PenLine,
    Target,
    Settings2,
    AlertTriangle,
    Sparkles,
    Lock
} from "lucide-react";
import { cn } from "@/lib/utils";
import { formatSignedTwd, getClassificationMethodHint } from "@/lib/expense-helpers";
import { isMultiCategoryMerchant, isOpaqueBankDebitName } from "@/lib/rules-helpers";
import { Expense } from "@/types/expenses";
import {
    getExpenses,
    updateExpense,
    deleteExpense,
    deleteExpenses,
    confirmExpensesBulk
} from "@/app/actions/expenses";
import { lockMerchantRule } from "@/app/actions/rules";

/**
 * Tab Button Component
 */
export function TabButton({ active, onClick, icon, label }: any) {
    return (
        <button
            onClick={onClick}
            className={cn(
                "px-4 py-1.5 rounded-lg text-sm font-bold transition-all flex items-center gap-1.5 whitespace-nowrap",
                active ? "bg-white text-gray-900 shadow-sm" : "text-gray-500 hover:text-gray-900"
            )}
        >
            {icon} {label}
        </button>
    );
}

/**
 * Individual Expense Item Card
 */
export const ExpenseItemCard = memo(function ExpenseItemCard({
    item,
    onDelete,
    categories,
    goals,
    onUpdate,
    // Batch props
    isSelected,
    onToggleSelection,
    onToggleSelectionId,
    isBatchMode,
    onStageUpdate,
    onStageUpdateById,
    onConfirmedId,
    stagedFields
}: {
    item: Expense,
    onDelete?: (id: string) => void,
    categories: any[],
    goals: any[],
    onUpdate: () => void,
    isSelected?: boolean,
    onToggleSelection?: () => void,
    onToggleSelectionId?: (id: string) => void,
    isBatchMode?: boolean,
    onStageUpdate?: (fields: any) => void,
    onStageUpdateById?: (id: string, fields: any) => void,
    onConfirmedId?: (id: string, updated: Partial<Expense>, lockedOtherCount?: number) => void,
    stagedFields?: any
}) {
    const [showItems, setShowItems] = useState(false);
    const [lockingRule, setLockingRule] = useState(false);
    const isUnconfirmed = !item.is_reviewed;
    const isAutoApproved = Boolean(item.is_reviewed && item.metadata?.auto_approved);
    const isMultiStore = isMultiCategoryMerchant(item.store_name);
    const isOpaqueDebit = isOpaqueBankDebitName(item.store_name);
    const canLockMerchant = !isMultiStore && !isOpaqueDebit && Number(item.amount) > 0;
    const isRefund = Number(item.amount) < 0;
    const lineItems = Array.isArray(item.metadata?.items) ? item.metadata.items : [];
    const currentFields = {
        store_name: item.store_name,
        category_id: item.category_id || '',
        paid_by: item.paid_by || 'PY',
        paid_for: item.paid_for || 'Both',
        goal_id: item.goal_id || '',
        ...(stagedFields || {})
    };

    const hasStagedChanges = stagedFields && Object.keys(stagedFields).length > 0;

    const handleFieldChange = (field: string, value: any) => {
        const patch = field === 'goal_id'
            ? { goal_id: value, project_label: value ? 'goal' : 'general' }
            : { [field]: value };
        if (onStageUpdateById) {
            onStageUpdateById(item.id, patch);
        } else if (onStageUpdate) {
            onStageUpdate(patch);
        }
        // Auto-select if in batch mode and not already selected
        if (isBatchMode && !isSelected) {
            if (onToggleSelectionId) onToggleSelectionId(item.id);
            else onToggleSelection?.();
        }
    };

    const handleConfirmSingle = async () => {
        try {
            const payload = {
                ...currentFields,
                project_label: currentFields.goal_id ? 'goal' : 'general',
                is_reviewed: true,
            };
            await updateExpense(item.id, payload);
            if (onConfirmedId) onConfirmedId(item.id, payload);
            else onUpdate();
        } catch (error: any) {
            console.error("Failed to confirm expense:", error);
            alert(`確認失敗：${error?.message || "未知錯誤"}`);
        }
    };

    const handleConfirmAndRemember = async () => {
        if (!currentFields.category_id) {
            alert("請先選擇分類，再鎖定這間商戶的自動規則。");
            return;
        }
        setLockingRule(true);
        try {
            const payload = {
                ...currentFields,
                project_label: currentFields.goal_id ? 'goal' : 'general',
                is_reviewed: true,
            };
            await updateExpense(item.id, payload);
            const res = await lockMerchantRule({
                store_name: currentFields.store_name,
                category_id: currentFields.category_id,
                paid_for: (currentFields.paid_for === 'Kigo' || currentFields.paid_for === 'PY' ? currentFields.paid_for : 'Both'),
                goal_id: currentFields.goal_id || null,
            });
            if (res.skippedReason) {
                alert(`已確認該筆支出（規則未建立：${res.skippedReason}）`);
            } else if (res.autoLockedOthers > 0) {
                alert(`已記住「${currentFields.store_name}」，並順便自動鎖定另外 ${res.autoLockedOthers} 筆同規則待審帳務！`);
            }
            if (onConfirmedId) onConfirmedId(item.id, payload, res.autoLockedOthers);
            else onUpdate();
        } catch (error: any) {
            console.error("Failed to lock merchant rule:", error);
            alert(`鎖定規則失敗：${error?.message || "未知錯誤"}`);
        } finally {
            setLockingRule(false);
        }
    };

    const classificationHint = getClassificationMethodHint(
        item.metadata?.classification?.method
    );

    const installmentLabel = item.metadata?.installment
        ? (String(item.metadata.installment).includes('期')
            ? String(item.metadata.installment)
            : `第 ${item.metadata.installment} 期`)
        : null;

    const fxOriginal = item.metadata?.fx_original;
    const fxLabel =
        fxOriginal && fxOriginal.currency && Number.isFinite(Number(fxOriginal.amount))
            ? `${fxOriginal.currency} ${Number(fxOriginal.amount).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
            : null;

    return (
        <div
            onClick={() => {
                if (!isBatchMode) return;
                if (onToggleSelectionId) onToggleSelectionId(item.id);
                else onToggleSelection?.();
            }}
            className={cn(
                "group bg-white border rounded-[2rem] p-5 hover:shadow-xl transition-all duration-300 relative overflow-hidden cursor-pointer",
                isUnconfirmed ? "border-amber-200 bg-amber-50/10" : "border-gray-100",
                isSelected ? "ring-2 ring-indigo-500 border-indigo-500 shadow-indigo-100 shadow-lg scale-[1.02]" : "",
                hasStagedChanges && !isSelected ? "border-indigo-300 ring-1 ring-indigo-100" : ""
            )}
        >
            <div className="absolute top-0 right-0 w-24 h-24 bg-gradient-to-br from-indigo-50 to-transparent opacity-0 group-hover:opacity-100 transition-opacity"></div>

            {/* Selection Checkbox */}
            {isBatchMode && (
                <div className="absolute top-4 left-4 z-20">
                    <div className={cn(
                        "w-6 h-6 rounded-lg border-2 flex items-center justify-center transition-all",
                        isSelected ? "bg-indigo-600 border-indigo-600" : "bg-white border-gray-200"
                    )}>
                        {isSelected && <ChevronRight className="w-4 h-4 text-white rotate-90" />}
                    </div>
                </div>
            )}

            <div className={cn("flex justify-between items-start mb-4 relative z-10", isBatchMode ? "pl-8" : "")}>
                <div className="flex items-center gap-3">
                    <div className="w-10 h-10 rounded-2xl bg-gray-50 flex items-center justify-center border border-gray-100 group-hover:bg-white group-hover:shadow-sm transition-all">
                        <Receipt className="w-4 h-4 text-gray-300 group-hover:text-indigo-500" />
                    </div>
                    <div>
                        <div className="flex items-center gap-2 flex-wrap">
                            <input
                                type="text"
                                value={currentFields.store_name}
                                onChange={(e) => handleFieldChange('store_name', e.target.value)}
                                onClick={(e) => e.stopPropagation()}
                                className={cn(
                                    "font-black text-gray-900 text-base md:text-lg tracking-tight bg-transparent border-none focus:ring-1 focus:ring-indigo-500/30 rounded-lg px-2 -ml-2 w-full transition-all",
                                    hasStagedChanges && stagedFields.store_name ? "text-indigo-600 bg-indigo-50/50" : ""
                                )}
                                placeholder="店家名稱"
                            />
                            {isUnconfirmed && (
                                <span className="bg-amber-100 text-amber-700 text-[10px] font-black px-1.5 py-0.5 rounded-full tracking-wider uppercase flex-shrink-0">待確認</span>
                            )}
                            {isAutoApproved && (
                                <span
                                    title="由確定規則或發票品項自動鎖定（免手動審核）"
                                    className="inline-flex items-center gap-0.5 bg-emerald-50 text-emerald-700 border border-emerald-200 text-[10px] font-black px-1.5 py-0.5 rounded-full tracking-wider flex-shrink-0"
                                >
                                    <Lock className="w-2.5 h-2.5" /> 自動鎖定
                                </span>
                            )}
                            {item.is_duplicate && (
                                <span
                                    className="inline-flex items-center gap-1 bg-rose-50 text-rose-600 text-[10px] font-black px-2 py-0.5 rounded-full border border-rose-200 tracking-wider uppercase flex-shrink-0"
                                    title={item.metadata?.duplicate_of_id ? `與現有紀錄疑似重複 (#${String(item.metadata.duplicate_of_id).substring(0, 6)})` : "偵測到疑似重複的現有支出"}
                                >
                                    <AlertTriangle className="w-2.5 h-2.5" /> DUP
                                </span>
                            )}
                            {isRefund && (
                                <span className="bg-emerald-50 text-emerald-700 border border-emerald-200 text-[10px] font-black px-1.5 py-0.5 rounded-full tracking-wider flex-shrink-0">刷退/回饋</span>
                            )}
                            {item.reconciliation_status === 'provisional' && (
                                <span className="bg-sky-50 text-sky-700 border border-sky-200 text-[10px] font-black px-1.5 py-0.5 rounded-full tracking-wider flex-shrink-0">待月結對帳</span>
                            )}
                            {item.metadata?.invoice_voided && (
                                <span className="bg-rose-100 text-rose-700 text-[10px] font-black px-1.5 py-0.5 rounded-full tracking-wider flex-shrink-0">發票已作廢</span>
                            )}
                        </div>
                        <div className="text-[11px] md:text-xs font-black text-gray-400 uppercase tracking-widest flex items-center gap-1.5 flex-wrap mt-0.5">
                            <span>{item.date}</span>
                            {item.metadata?.bank && (
                                <span className="text-[10px] font-bold text-indigo-600 bg-indigo-50 px-1.5 py-0.5 rounded-md normal-case">
                                    {item.metadata.bank}
                                </span>
                            )}
                            {item.metadata?.account_or_card_last4 && (
                                <span className="text-[10px] font-bold text-slate-600 bg-slate-100 px-1.5 py-0.5 rounded-md normal-case">
                                    末4碼 {item.metadata.account_or_card_last4}
                                </span>
                            )}
                            {fxLabel && (
                                <span className="text-[10px] font-bold text-cyan-700 bg-cyan-50 border border-cyan-100 px-1.5 py-0.5 rounded-md normal-case">
                                    {fxLabel}
                                </span>
                            )}
                            {installmentLabel && (
                                <span className="text-[10px] font-bold text-violet-700 bg-violet-50 border border-violet-100 px-1.5 py-0.5 rounded-md normal-case">
                                    {installmentLabel}
                                </span>
                            )}
                            {classificationHint && (
                                <span
                                    title={item.metadata?.classification?.paid_for_reason || undefined}
                                    className="text-[10px] font-bold text-amber-700 bg-amber-50 border border-amber-100 px-1.5 py-0.5 rounded-md normal-case"
                                >
                                    {classificationHint}
                                </span>
                            )}
                            {item.is_automated && !item.metadata?.bank && !classificationHint && (
                                <span className="inline-flex items-center gap-1 text-[10px] font-bold text-amber-600">
                                    <Sparkles className="w-2.5 h-2.5" /> Auto
                                </span>
                            )}
                        </div>
                    </div>
                </div>
                <div className="flex items-center gap-2">
                    <div className={cn(
                        "font-black text-lg md:text-xl tracking-tight whitespace-nowrap",
                        isRefund ? "text-emerald-600" : "text-gray-900"
                    )}>
                        {formatSignedTwd(item.amount, { expenseSign: true })}
                    </div>
                    {!isBatchMode && onDelete && (
                        <button
                            onClick={(e) => { e.stopPropagation(); onDelete(item.id); }}
                            className="p-2 text-gray-300 hover:text-rose-500 hover:bg-rose-50 rounded-xl opacity-0 group-hover:opacity-100 transition-all"
                        >
                            <Trash2 className="w-4 h-4" />
                        </button>
                    )}
                </div>
            </div>

            {lineItems.length > 0 && (
                <div className="relative z-10 mb-3" onClick={(e) => e.stopPropagation()}>
                    <button
                        type="button"
                        onClick={() => setShowItems(!showItems)}
                        className="text-[10px] font-black text-indigo-600 hover:text-indigo-800 flex items-center gap-1 bg-indigo-50/70 px-2.5 py-1 rounded-lg transition-colors"
                    >
                        <ChevronDown className={cn("w-3 h-3 transition-transform", showItems && "rotate-180")} />
                        發票品項明細 ({lineItems.length})
                    </button>
                    {showItems && (
                        <ul className="mt-2 space-y-1 bg-gray-50/80 border border-gray-100 rounded-xl p-2.5 text-[11px] text-gray-600">
                            {lineItems.map((li, idx) => (
                                <li key={idx} className="flex justify-between gap-2">
                                    <span className="truncate">{li.name}</span>
                                    <span className="font-bold text-gray-800 whitespace-nowrap">{formatSignedTwd(li.subtotal)}</span>
                                </li>
                            ))}
                        </ul>
                    )}
                </div>
            )}

            <div className="relative z-10 space-y-3" onClick={(e) => e.stopPropagation()}>
                <div className="grid grid-cols-2 gap-2">
                    <div className="flex flex-col bg-gray-50/50 p-2 rounded-xl border border-gray-100/50">
                        <span className="text-[10px] font-black text-gray-400 uppercase tracking-widest mb-1">Project</span>
                        <select
                            value={currentFields.goal_id}
                            onChange={(e) => handleFieldChange('goal_id', e.target.value)}
                            className="bg-transparent text-xs font-black text-indigo-600 outline-none cursor-pointer"
                        >
                            <option value="">🏠 HOME</option>
                            {goals.map((g: any) => <option key={g.id} value={g.id}>🎯 {g.name}</option>)}
                        </select>
                    </div>
                    <div className="flex flex-col bg-gray-50/50 p-2 rounded-xl border border-gray-100/50">
                        <span className="text-[10px] font-black text-gray-400 uppercase tracking-widest mb-1">Category</span>
                        <select
                            value={currentFields.category_id}
                            onChange={(e) => handleFieldChange('category_id', e.target.value)}
                            className="bg-transparent text-xs font-black text-gray-600 outline-none cursor-pointer"
                        >
                            <option value="">UNCATEGORIZED</option>
                            {categories.map((c: any) => <option key={c.id} value={c.id}>{c.name}</option>)}
                        </select>
                    </div>
                </div>

                <div className="grid grid-cols-2 gap-2">
                    <div className="flex flex-col bg-gray-50/50 p-2 rounded-xl border border-gray-100/50">
                        <span className="text-[10px] font-black text-gray-400 uppercase tracking-widest mb-1">Paid By</span>
                        <select
                            value={currentFields.paid_by}
                            onChange={(e) => handleFieldChange('paid_by', e.target.value)}
                            className="bg-transparent text-xs font-black text-emerald-600 outline-none cursor-pointer"
                        >
                            <option value="PY">PY</option>
                            <option value="Kigo">Kigo</option>
                            {currentFields.paid_by === 'Both' && <option value="Both">Both (舊資料)</option>}
                        </select>
                    </div>
                    <div className="flex flex-col bg-gray-50/50 p-2 rounded-xl border border-gray-100/50">
                        <span className="text-[10px] font-black text-gray-400 uppercase tracking-widest mb-1">For</span>
                        <select
                            value={currentFields.paid_for}
                            onChange={(e) => handleFieldChange('paid_for', e.target.value)}
                            className="bg-transparent text-xs font-black text-slate-500 outline-none cursor-pointer uppercase"
                        >
                            <option value="Both">BOTH</option>
                            <option value="PY">PY</option>
                            <option value="Kigo">Kigo</option>
                        </select>
                    </div>
                </div>

                {isUnconfirmed && !isBatchMode && (
                    <div className="flex flex-col gap-1.5">
                        <div className="flex gap-2">
                            <button
                                onClick={handleConfirmSingle}
                                className="flex-1 py-2 bg-indigo-600 hover:bg-indigo-700 text-white rounded-xl text-[10px] font-black shadow-lg shadow-indigo-200 animate-in fade-in slide-in-from-bottom-2 flex items-center justify-center gap-1.5 transition-colors"
                            >
                                確認交易
                            </button>
                            {canLockMerchant && (
                                <button
                                    type="button"
                                    disabled={lockingRule || !currentFields.category_id}
                                    onClick={handleConfirmAndRemember}
                                    title={!currentFields.category_id ? "請先選擇分類" : "確認此筆並將此商戶鎖定為未來自動通關規則（< NT$3,000）"}
                                    className="px-3 py-2 bg-emerald-600 hover:bg-emerald-700 disabled:bg-gray-200 disabled:text-gray-400 text-white rounded-xl text-[10px] font-black shadow-md flex items-center justify-center gap-1 transition-colors whitespace-nowrap"
                                >
                                    <Lock className="w-3 h-3" />
                                    {lockingRule ? "鎖定中..." : "確認並記住此店"}
                                </button>
                            )}
                        </div>
                        {isMultiStore && (
                            <p className="text-[10px] text-amber-600 font-bold text-center">
                                多通路商戶不鎖定店名，改依電子發票品項自動判斷
                            </p>
                        )}
                    </div>
                )}
            </div>
        </div>
    );
});

/**
 * Batch Actions Bar
 */
export function BatchActionsBar({ selectedCount, onConfirm, onDelete, onCancel }: any) {
    if (selectedCount === 0) return null;

    return (
        <div className="fixed bottom-6 md:bottom-10 left-1/2 -translate-x-1/2 z-[90] animate-in slide-in-from-bottom-10 duration-500 w-[95%] md:w-auto">
            <div className="bg-slate-900/90 backdrop-blur-2xl px-6 md:px-10 py-3 md:py-4 rounded-[2rem] md:rounded-[2.5rem] shadow-2xl border border-white/10 flex flex-col md:flex-row items-center gap-4 md:gap-10">
                <div className="flex items-center gap-6 md:gap-0 md:flex-col shrink-0">
                    <span className="text-[8px] md:text-[10px] font-black text-slate-400 uppercase tracking-widest md:mb-1">已選取</span>
                    <span className="text-[15px] md:text-xl font-black text-white leading-none">{selectedCount} <span className="text-[10px] text-slate-500 uppercase">Items</span></span>
                </div>

                <div className="hidden md:block h-8 w-px bg-white/10" />

                <div className="flex items-center gap-2 md:gap-4 w-full md:w-auto">
                    <button
                        onClick={onCancel}
                        className="flex-1 md:flex-none px-4 md:px-6 py-2 md:py-3 rounded-xl md:rounded-2xl text-[10px] md:text-xs font-black text-slate-400 hover:text-white transition-colors border border-white/5 md:border-none"
                    >
                        取消
                    </button>
                    <button
                        onClick={onDelete}
                        className="flex-1 md:flex-none px-4 md:px-6 py-2 md:py-3 bg-rose-500/10 hover:bg-rose-500/20 text-rose-500 rounded-xl md:rounded-2xl text-[10px] md:text-xs font-black transition-all border border-rose-500/20"
                    >
                        刪除
                    </button>
                    <button
                        onClick={onConfirm}
                        className="flex-[2] md:flex-none px-6 md:px-8 py-2 md:py-3 bg-indigo-600 hover:bg-indigo-700 text-white rounded-xl md:rounded-2xl text-[10px] md:text-xs font-black transition-all shadow-xl shadow-indigo-500/20 flex items-center justify-center gap-2"
                    >
                        確認變更 <ChevronRight className="w-4 h-4" />
                    </button>
                </div>
            </div>
        </div>
    );
}

/**
 * All Expenses Modal with filtering
 */
export function AllExpensesModal({
    onClose,
    categories,
    goals,
    onUpdate,
    activeTab,
    initialStartDate,
    initialEndDate,
    onOpenCategoryMgmt
}: any) {
    const [allExpenses, setAllExpenses] = useState<Expense[]>([]);
    const [isLoading, setIsLoading] = useState(true);
    const [search, setSearch] = useState("");
    const deferredSearch = useDeferredValue(search);
    const [visibleCount, setVisibleCount] = useState(30);
    const scrollContainerRef = useRef<HTMLDivElement | null>(null);
    const loadMoreSentinelRef = useRef<HTMLDivElement | null>(null);
    const [startDate, setStartDate] = useState(initialStartDate || "");
    const [endDate, setEndDate] = useState(initialEndDate || "");
    const [sortBy] = useState<'date' | 'updated_at'>('date');
    const [filterGoalId, setFilterGoalId] = useState(activeTab === 'all' || activeTab === 'general' ? "" : activeTab);
    const [showUnconfirmedOnly, setShowUnconfirmedOnly] = useState(false);

    // Batch States
    const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
    const [stagedUpdates, setStagedUpdates] = useState<Record<string, Partial<Expense>>>({});
    const [isBatchMode, setIsBatchMode] = useState(true);

    const loadAll = useCallback(async () => {
        setIsLoading(true);
        try {
            const isGeneralFilter = filterGoalId === 'general';
            const currentGoalId = filterGoalId && !isGeneralFilter ? filterGoalId : undefined;
            const resolvedProjectLabel = isGeneralFilter
                ? 'general'
                : (currentGoalId ? undefined : (activeTab === 'general' ? 'general' : undefined));

            const data = await getExpenses({
                project_label: resolvedProjectLabel,
                goal_id: currentGoalId,
                is_reviewed: showUnconfirmedOnly ? false : undefined,
                sortBy: sortBy,
                sortOrder: 'descending',
                // Unreviewed inbox must ignore current month filter so prior-month statements stay visible
                startDate: showUnconfirmedOnly ? undefined : (startDate || undefined),
                endDate: showUnconfirmedOnly ? undefined : (endDate || undefined)
            });
            setAllExpenses(data);
            setVisibleCount(30);
        } catch (error) {
            console.error(error);
        } finally {
            setIsLoading(false);
        }
    }, [activeTab, startDate, endDate, showUnconfirmedOnly, filterGoalId, sortBy]);

    useEffect(() => {
        loadAll();
    }, [loadAll]);

    useEffect(() => {
        setVisibleCount(30);
    }, [deferredSearch]);

    const handleStageUpdate = useCallback((id: string, updates: Partial<Expense>) => {
        setStagedUpdates(prev => ({
            ...prev,
            [id]: { ...(prev[id] || {}), ...updates }
        }));
    }, []);

    const toggleSelection = useCallback((id: string) => {
        setSelectedIds(prev => {
            const next = new Set(prev);
            if (next.has(id)) next.delete(id);
            else next.add(id);
            return next;
        });
    }, []);

    const handleConfirmedSingle = useCallback((id: string, updated: Partial<Expense>, lockedOtherCount?: number) => {
        if (lockedOtherCount && lockedOtherCount > 0) {
            loadAll();
        } else {
            setAllExpenses(prev =>
                showUnconfirmedOnly
                    ? prev.filter(e => e.id !== id)
                    : prev.map(e => (e.id === id ? { ...e, ...updated, is_reviewed: true } : e))
            );
        }
        setSelectedIds(prev => {
            if (!prev.has(id)) return prev;
            const next = new Set(prev);
            next.delete(id);
            return next;
        });
        onUpdate();
    }, [showUnconfirmedOnly, loadAll, onUpdate]);

    const handleDeleteSingle = useCallback(async (id: string) => {
        if (!confirm("確定要刪除此筆記錄嗎？")) return;
        try {
            await deleteExpense(id);
            setAllExpenses(prev => prev.filter(e => e.id !== id));
            setSelectedIds(prev => {
                if (!prev.has(id)) return prev;
                const next = new Set(prev);
                next.delete(id);
                return next;
            });
            onUpdate();
        } catch (error: any) {
            console.error(error);
            alert(`刪除失敗：${error?.message || "未知錯誤"}`);
        }
    }, [onUpdate]);

    const handleBatchConfirm = async () => {
        if (selectedIds.size === 0) return;
        const confirmedIdSet = new Set(selectedIds);
        const itemsToConfirm = Array.from(selectedIds).map(id => ({
            id,
            updates: { ...(stagedUpdates[id] || {}), is_reviewed: true }
        }));
        try {
            setIsLoading(true);
            await confirmExpensesBulk(itemsToConfirm);
            setAllExpenses(prev =>
                showUnconfirmedOnly
                    ? prev.filter(e => !confirmedIdSet.has(e.id))
                    : prev.map(e => (confirmedIdSet.has(e.id) ? { ...e, ...(stagedUpdates[e.id] || {}), is_reviewed: true } : e))
            );
            setSelectedIds(new Set());
            setStagedUpdates({});
            onUpdate();
        } catch (error: any) {
            console.error(error);
            alert(`批次確認失敗：${error?.message || "未知錯誤"}`);
        } finally {
            setIsLoading(false);
        }
    };

    const handleBatchDelete = async () => {
        const ids = Array.from(selectedIds);
        if (ids.length === 0) return;
        if (!confirm(`確定要刪除選取的 ${ids.length} 筆記錄嗎？`)) return;
        const deletedSet = new Set(ids);
        try {
            setIsLoading(true);
            await deleteExpenses(ids);
            setAllExpenses(prev => prev.filter(e => !deletedSet.has(e.id)));
            setSelectedIds(new Set());
            onUpdate();
        } catch (error: any) {
            console.error(error);
            alert(`批次刪除失敗：${error?.message || "未知錯誤"}`);
        } finally {
            setIsLoading(false);
        }
    };

    const catNameById = useMemo(() => {
        const m = new Map<string, string>();
        for (const c of categories || []) m.set(c.id, String(c.name || "").toLowerCase());
        return m;
    }, [categories]);

    const filtered = useMemo(() => {
        const q = deferredSearch.trim().toLowerCase();
        if (!q) return allExpenses;
        return allExpenses.filter(e => {
            if (e.store_name.toLowerCase().includes(q)) return true;
            if (e.category_id && (catNameById.get(e.category_id) || "").includes(q)) return true;
            if (e.metadata?.bank && String(e.metadata.bank).toLowerCase().includes(q)) return true;
            if (Array.isArray(e.metadata?.items) && e.metadata.items.some(li => String(li?.name || '').toLowerCase().includes(q))) return true;
            return false;
        });
    }, [allExpenses, deferredSearch, catNameById]);

    const visibleItems = useMemo(() => filtered.slice(0, visibleCount), [filtered, visibleCount]);
    const remainingCount = Math.max(0, filtered.length - visibleItems.length);

    // Infinite Scroll with 600px lookahead pre-rendering before user reaches bottom
    useEffect(() => {
        if (remainingCount <= 0) return;
        const root = scrollContainerRef.current;
        const sentinel = loadMoreSentinelRef.current;
        if (!sentinel || typeof IntersectionObserver === "undefined") return;

        const observer = new IntersectionObserver(
            (entries) => {
                if (entries.some((entry) => entry.isIntersecting)) {
                    setVisibleCount((c) => Math.min(filtered.length, c + 30));
                }
            },
            {
                root,
                rootMargin: "0px 0px 600px 0px",
                threshold: 0,
            }
        );
        observer.observe(sentinel);
        return () => observer.disconnect();
    }, [remainingCount, filtered.length]);

    return (
        <div className="fixed inset-0 bg-slate-900/40 backdrop-blur-xl z-[100] flex items-center justify-center p-0 md:p-8 animate-in fade-in duration-300">
            <div className="bg-white/95 backdrop-blur-2xl w-full max-w-7xl h-full md:h-[90vh] rounded-none md:rounded-[3rem] shadow-2xl border border-white/20 flex flex-col overflow-hidden relative">
                {/* Fixed Close Button */}
                <button
                    onClick={onClose}
                    className="absolute top-4 right-4 md:top-8 md:right-8 z-[110] p-2 md:p-3 bg-gray-50/80 backdrop-blur-md text-gray-400 hover:text-gray-900 hover:bg-gray-100 rounded-xl md:rounded-2xl transition-all border border-gray-100 shadow-sm"
                >
                    <X className="w-5 h-5 md:w-6 md:h-6" />
                </button>

                <div className="p-4 md:p-8 pr-16 md:pr-24 border-b border-gray-100 flex flex-col lg:flex-row lg:items-center justify-between gap-4 md:gap-6 bg-white/50 relative z-10">
                    <div>
                        <h2 className="text-2xl md:text-3xl font-black text-gray-900 tracking-tighter flex items-center gap-3">
                            <Receipt className="w-6 h-6 md:w-8 md:h-8 text-indigo-600" />
                            支出明細管理
                        </h2>
                        <div className="flex items-center gap-4 mt-1">
                            <p className="text-[9px] md:text-[10px] font-black text-gray-400 uppercase tracking-widest hidden sm:block">Transaction Management</p>
                            <div className="flex items-center gap-2">
                                <button
                                    onClick={() => setShowUnconfirmedOnly(!showUnconfirmedOnly)}
                                    className={cn(
                                        "px-2 md:px-3 py-1 rounded-lg text-[8px] md:text-[9px] font-black transition-all border",
                                        showUnconfirmedOnly ? "bg-amber-500 border-amber-500 text-white" : "bg-white border-gray-200 text-gray-400 hover:text-gray-900"
                                    )}
                                >
                                    僅顯示待確認
                                </button>
                                <button
                                    onClick={() => {
                                        if (isBatchMode) {
                                            setIsBatchMode(false);
                                            setSelectedIds(new Set());
                                            setStagedUpdates({});
                                        } else {
                                            setIsBatchMode(true);
                                        }
                                    }}
                                    className={cn(
                                        "px-2 md:px-3 py-1 rounded-lg text-[8px] md:text-[9px] font-black transition-all border",
                                        isBatchMode ? "bg-indigo-600 border-indigo-600 text-white" : "bg-white border-gray-200 text-gray-400 hover:text-gray-900"
                                    )}
                                >
                                    批次選取
                                </button>
                            </div>
                        </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-2 md:gap-4">
                        <div className="flex items-center gap-2 bg-gray-50 p-2 px-4 rounded-2xl border-2 border-transparent focus-within:border-indigo-100 transition-all">
                            <Target className="w-4 h-4 text-gray-400" />
                            <select
                                value={filterGoalId}
                                onChange={(e) => {
                                    const val = e.target.value;
                                    setFilterGoalId(val);
                                    if (val && val !== 'general') {
                                        setStartDate("");
                                        setEndDate("");
                                    }
                                }}
                                className="bg-transparent text-[11px] font-black text-gray-900 outline-none w-32 uppercase cursor-pointer"
                            >
                                <option value="">所有專案</option>
                                <option value="general">🏠 日常支出</option>
                                {goals.map((g: any) => <option key={g.id} value={g.id}>🎯 {g.name}</option>)}
                            </select>
                        </div>

                        <div className="flex items-center gap-2 bg-gray-50 p-2 px-4 rounded-2xl border-2 border-transparent focus-within:border-indigo-100 transition-all">
                            <Calendar className="w-4 h-4 text-gray-400" />
                            <input
                                type="date"
                                value={startDate}
                                onChange={(e) => setStartDate(e.target.value)}
                                className="bg-transparent text-[11px] font-black text-gray-900 outline-none w-28 uppercase"
                                title="開始日期"
                            />
                            <span className="text-gray-300 font-black">→</span>
                            <input
                                type="date"
                                value={endDate}
                                onChange={(e) => setEndDate(e.target.value)}
                                className="bg-transparent text-[11px] font-black text-gray-900 outline-none w-28 uppercase"
                                title="結束日期"
                            />
                            {(startDate || endDate) && (
                                <button
                                    onClick={() => { setStartDate(""); setEndDate(""); }}
                                    className="p-1 hover:bg-gray-200 rounded-full text-gray-400 hover:text-gray-900 transition-colors ml-1"
                                >
                                    <X className="w-3 h-3" />
                                </button>
                            )}
                        </div>

                        <div className="relative group">
                            <div className="absolute inset-y-0 left-4 flex items-center pointer-events-none">
                                <PenLine className="w-4 h-4 text-gray-400 group-focus-within:text-indigo-500 transition-colors" />
                            </div>
                            <input
                                type="text"
                                value={search}
                                onChange={(e) => setSearch(e.target.value)}
                                placeholder="搜索商家、銀行、品項或類別..."
                                className="pl-11 pr-6 py-3 bg-gray-50 border-2 border-transparent focus:border-indigo-100 focus:bg-white rounded-2xl text-[11px] font-black text-gray-900 w-48 transition-all outline-none"
                            />
                        </div>
                    </div>
                </div>

                <div ref={scrollContainerRef} className="flex-1 overflow-y-auto p-8 bg-gray-50/30 pb-32">
                    {isLoading ? (
                        <div className="h-full flex flex-col items-center justify-center text-gray-400 gap-4">
                            <div className="w-12 h-12 border-4 border-indigo-100 border-t-indigo-600 rounded-full animate-spin" />
                            <p className="font-black text-sm uppercase tracking-widest">Loading...</p>
                        </div>
                    ) : filtered.length === 0 ? (
                        <div className="h-full flex flex-col items-center justify-center text-gray-300 gap-4 opacity-50">
                            <Receipt className="w-16 h-16" />
                            <p className="font-black text-lg uppercase tracking-widest">No matching records</p>
                        </div>
                    ) : (
                        <>
                            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
                                {visibleItems.map(item => (
                                    <ExpenseItemCard
                                        key={item.id}
                                        item={item}
                                        categories={categories || []}
                                        goals={goals || []}
                                        onUpdate={loadAll}
                                        onConfirmedId={handleConfirmedSingle}
                                        isSelected={selectedIds.has(item.id)}
                                        onToggleSelectionId={toggleSelection}
                                        isBatchMode={isBatchMode}
                                        onStageUpdateById={handleStageUpdate}
                                        stagedFields={stagedUpdates[item.id]}
                                        onDelete={handleDeleteSingle}
                                    />
                                ))}
                            </div>
                            {remainingCount > 0 && (
                                <div ref={loadMoreSentinelRef} className="mt-6 flex justify-center py-2">
                                    <button
                                        type="button"
                                        onClick={() => setVisibleCount(c => Math.min(filtered.length, c + 30))}
                                        className="px-6 py-3 rounded-2xl bg-white hover:bg-indigo-50 border border-gray-200 text-xs font-black text-indigo-600 shadow-sm transition-all"
                                    >
                                        載入更多（剩餘 {remainingCount} 筆，目前已顯示 {visibleItems.length}/{filtered.length}）
                                    </button>
                                </div>
                            )}
                        </>
                    )}
                </div>

                <div className="p-8 border-t border-gray-100 bg-white flex items-center justify-between relative z-10">
                    <div className="text-[10px] font-black text-gray-400 uppercase tracking-widest">
                        Total {filtered.length} Records {selectedIds.size > 0 && `| ${selectedIds.size} Selected`}
                    </div>
                    <button
                        onClick={() => {
                            console.log("Button clicked!");
                            onOpenCategoryMgmt();
                        }}
                        className="flex items-center gap-2 px-5 py-3 bg-gray-50 hover:bg-indigo-50 text-gray-400 hover:text-indigo-600 rounded-2xl font-black text-[11px] transition-all border border-transparent hover:border-indigo-100 group"
                    >
                        <Settings2 className="w-4 h-4 group-hover:rotate-90 transition-transform" />
                        管理支出類別
                    </button>
                </div>

                {isBatchMode && (
                    <BatchActionsBar
                        selectedCount={selectedIds.size}
                        onConfirm={handleBatchConfirm}
                        onDelete={handleBatchDelete}
                        onCancel={() => {
                            setIsBatchMode(false);
                            setSelectedIds(new Set());
                            setStagedUpdates({});
                        }}
                    />
                )}
            </div>
        </div>
    );
}
