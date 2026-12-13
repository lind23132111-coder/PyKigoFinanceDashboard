"use client";

import { useState, useEffect, useCallback, useRef } from 'react';
import {
    getExpensesPageBundle,
    updateExpense,
    deleteExpense,
    deleteExpenses,
    createExpense,
    createExpenses,
    confirmExpensesBulk,
    processAIImport,
    deleteSettlement,
    createSettlement,
    updateSettlement,
} from "@/app/actions/expenses";
import { getRecurringBills } from "@/app/actions/recurring";
import { getClassificationRules } from "@/app/actions/rules";
import {
    ClassificationRule,
    Expense,
    ExpenseCategory,
    IngestionAnomaly,
    RecurringBill,
    Settlement,
} from "@/types/expenses";

import { useLanguage } from "@/context/LanguageContext";

function computeDateRange(
    filterMode: 'month' | 'quarter' | 'year',
    selectedMonth: string,
    selectedYear: string,
    selectedQuarter: number
): { start: string; end: string } {
    if (filterMode === 'month') {
        const [y, m] = selectedMonth.split('-').map(Number);
        const start = `${selectedMonth}-01`;
        const last = new Date(y, m, 0).getDate();
        const end = `${selectedMonth}-${String(last).padStart(2, '0')}`;
        return { start, end };
    }
    if (filterMode === 'quarter') {
        const year = parseInt(selectedYear, 10);
        const startMonth = (selectedQuarter - 1) * 3 + 1;
        const endMonth = selectedQuarter * 3;
        const start = `${year}-${String(startMonth).padStart(2, '0')}-01`;
        const lastDay = new Date(year, endMonth, 0).getDate();
        const end = `${year}-${String(endMonth).padStart(2, '0')}-${String(lastDay).padStart(2, '0')}`;
        return { start, end };
    }
    return {
        start: `${selectedYear}-01-01`,
        end: `${selectedYear}-12-31`,
    };
}

export function useExpenses() {
    const { lang } = useLanguage();
    const isEn = lang === 'en';
    const [expenses, setExpenses] = useState<Expense[]>([]);
    const [unreviewedCount, setUnreviewedCount] = useState<number>(0);
    const [anomalies, setAnomalies] = useState<IngestionAnomaly[]>([]);
    const [recentExpenses] = useState<Expense[]>([]);
    const [categories, setCategories] = useState<ExpenseCategory[]>([]);
    const [goals, setGoals] = useState<any[]>([]);
    const [recurringBills, setRecurringBills] = useState<RecurringBill[]>([]);
    const [recurringMigrationMissing, setRecurringMigrationMissing] = useState(false);
    const [classificationRules, setClassificationRules] = useState<ClassificationRule[]>([]);
    const [rulesMigrationMissing, setRulesMigrationMissing] = useState(false);
    const [settlement, setSettlement] = useState<any>(null);
    const [settlementHistory, setSettlementHistory] = useState<Settlement[]>([]);
    const [isLoading, setIsLoading] = useState(false);
    const [isInitialLoading, setIsInitialLoading] = useState(true);
    const [activeTab, setActiveTab] = useState('all');

    const staticLoadedLangRef = useRef<string | null>(null);

    // Cache for project/filter switching
    const cache = useRef<Record<string, {
        expenses: Expense[],
        unreviewedCount: number,
        anomalies: IngestionAnomaly[],
        settlement: any,
        settlementHistory: Settlement[],
        stats: any,
        timestamp: number
    }>>({});

    // Modal states
    const [showModal, setShowModal] = useState(false);
    const [showImportModal, setShowImportModal] = useState(false);
    const [showCategoryMgmt, setShowCategoryMgmt] = useState(false);
    const [showHistoryModal, setShowHistoryModal] = useState(false);
    const [showPartialSettlementModal, setShowPartialSettlementModal] = useState(false);
    const [showAllExpensesModal, setShowAllExpensesModal] = useState(false);
    const [editingSettlement, setEditingSettlement] = useState<Settlement | null>(null);

    // Filter states
    const [filterMode, setFilterMode] = useState<'month' | 'quarter' | 'year'>('month');
    const [selectedMonth, setSelectedMonth] = useState(() => new Date().toISOString().slice(0, 7)); // YYYY-MM
    const [selectedYear, setSelectedYear] = useState(() => new Date().getFullYear().toString());
    const [selectedQuarter, setSelectedQuarter] = useState(() => Math.floor(new Date().getMonth() / 3) + 1); // 1-4

    const initialRange = computeDateRange(filterMode, selectedMonth, selectedYear, selectedQuarter);
    const [startDate, setStartDate] = useState(initialRange.start);
    const [endDate, setEndDate] = useState(initialRange.end);
    const [stats, setStats] = useState<any>(null);
    const [showUnconfirmedOnly, setShowUnconfirmedOnly] = useState(false);
    const [paidForFilter, setPaidForFilter] = useState<string>('Both');

    // Batch Edit States
    const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
    const [stagedUpdates, setStagedUpdates] = useState<Record<string, Partial<Expense>>>({});
    const [isBatchMode, setIsBatchMode] = useState(true);

    // Derived Date Ranges
    useEffect(() => {
        const next = computeDateRange(filterMode, selectedMonth, selectedYear, selectedQuarter);
        setStartDate(next.start);
        setEndDate(next.end);
    }, [filterMode, selectedMonth, selectedYear, selectedQuarter]);

    const isProjectTab = activeTab !== 'all' && activeTab !== 'general';

    const reloadRecurring = useCallback(async () => {
        const res = await getRecurringBills();
        setRecurringBills(res.bills);
        setRecurringMigrationMissing(res.migrationMissing);
    }, []);

    const reloadRules = useCallback(async () => {
        const res = await getClassificationRules();
        setClassificationRules(res.rules);
        setRulesMigrationMissing(res.migrationMissing);
    }, []);

    const loadData = useCallback(async (forceRefresh = false) => {
        if (!startDate || !endDate) {
            return;
        }

        const needStatic = forceRefresh || staticLoadedLangRef.current !== lang;
        const cacheKey = `${activeTab}-${startDate}-${endDate}-${showUnconfirmedOnly}-${paidForFilter}-${lang}`;
        const cachedContent = cache.current[cacheKey];

        // If we have cached content and it's fresh (within 5 minutes) and static data is loaded, serve instantly
        if (!forceRefresh && !needStatic && cachedContent && (Date.now() - cachedContent.timestamp < 300000)) {
            setExpenses(cachedContent.expenses);
            setUnreviewedCount(cachedContent.unreviewedCount);
            setAnomalies(cachedContent.anomalies);
            setSettlement(cachedContent.settlement);
            setSettlementHistory(cachedContent.settlementHistory);
            setStats(cachedContent.stats);
            setIsLoading(false);
            setIsInitialLoading(false);
            return;
        }

        setIsLoading(true);

        try {
            const bundle = await getExpensesPageBundle({
                activeTab,
                startDate,
                endDate,
                showUnconfirmedOnly,
                filterMode,
                paidForFilter,
                lang,
                includeStatic: needStatic,
            });

            setExpenses(bundle.expenses);
            setUnreviewedCount(bundle.unreviewedCount);
            setAnomalies(bundle.anomalies);
            setSettlement(bundle.settlement);
            setSettlementHistory(bundle.settlementHistory);
            setStats(bundle.stats);

            if (needStatic) {
                if (bundle.categories) setCategories(bundle.categories);
                if (bundle.goals) setGoals(bundle.goals);
                if (bundle.recurringRes) {
                    setRecurringBills(bundle.recurringRes.bills);
                    setRecurringMigrationMissing(bundle.recurringRes.migrationMissing);
                }
                if (bundle.rulesRes) {
                    setClassificationRules(bundle.rulesRes.rules);
                    setRulesMigrationMissing(bundle.rulesRes.migrationMissing);
                }
                staticLoadedLangRef.current = lang;
            }

            if (forceRefresh) {
                cache.current = {};
            }
            cache.current[cacheKey] = {
                expenses: bundle.expenses,
                unreviewedCount: bundle.unreviewedCount,
                anomalies: bundle.anomalies,
                settlement: bundle.settlement,
                settlementHistory: bundle.settlementHistory,
                stats: bundle.stats,
                timestamp: Date.now()
            };
        } catch (error) {
            console.error("Failed to load expenses:", error);
        } finally {
            setIsLoading(false);
            setIsInitialLoading(false);
        }
    }, [activeTab, startDate, endDate, showUnconfirmedOnly, filterMode, paidForFilter, lang]);

    useEffect(() => {
        loadData();
    }, [loadData]);

    const handleConfirm = useCallback(async (id: string, updates: Partial<Expense>) => {
        try {
            await updateExpense(id, { ...updates, is_reviewed: true });
            await loadData(true);
        } catch (error) {
            console.error("Failed to confirm expense:", error);
            await loadData(true);
        }
    }, [loadData]);

    const handleBatchConfirmChanges = useCallback(async () => {
        if (selectedIds.size === 0) return;

        const itemsToConfirm = Array.from(selectedIds).map(id => ({
            id,
            updates: {
                ...(stagedUpdates[id] || {}),
                is_reviewed: true
            }
        }));

        try {
            setIsLoading(true);
            await confirmExpensesBulk(itemsToConfirm);
            setSelectedIds(new Set());
            setStagedUpdates({});
            setIsBatchMode(false);
            await loadData(true);
        } catch (error) {
            console.error("Batch confirm failed:", error);
            await loadData(true);
        } finally {
            setIsLoading(false);
        }
    }, [selectedIds, stagedUpdates, loadData]);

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

    const toggleSelectAll = useCallback(() => {
        if (selectedIds.size === recentExpenses.length) {
            setSelectedIds(new Set());
        } else {
            setSelectedIds(new Set(recentExpenses.map(e => e.id)));
        }
    }, [recentExpenses, selectedIds]);

    const handleBatchConfirm = useCallback(async (items: { id: string, updates: any }[]) => {
        if (items.length === 0) return;
        try {
            await confirmExpensesBulk(items);
            await loadData(true);
        } catch (error) {
            console.error("Failed to batch confirm:", error);
            await loadData(true);
        }
    }, [loadData]);

    const handleDeleteExpense = useCallback(async (id: string) => {
        if (!confirm(isEn ? "Are you sure you want to delete this record?" : "確定要刪除此筆記錄嗎？")) return;
        try {
            await deleteExpense(id);
            await loadData(true);
        } catch (error) {
            console.error(error);
        }
    }, [loadData, isEn]);

    const handleDeleteBulk = useCallback(async (ids?: string[]) => {
        const targetIds = ids || Array.from(selectedIds);
        if (targetIds.length === 0) return;
        if (!confirm(isEn ? `Are you sure you want to delete the selected ${targetIds.length} records?` : `確定要刪除選取的 ${targetIds.length} 筆記錄嗎？`)) return;
        try {
            setIsLoading(true);
            await deleteExpenses(targetIds);
            setSelectedIds(new Set());
            await loadData(true);
        } catch (error) {
            console.error(error);
        } finally {
            setIsLoading(false);
        }
    }, [loadData, selectedIds, isEn]);

    const handleCreateExpense = useCallback(async (payload: any) => {
        try {
            await createExpense({ ...payload, is_reviewed: true });
            await loadData(true);
        } catch (error) {
            console.error(error);
            throw error;
        }
    }, [loadData]);

    const handleCreateExpenses = useCallback(async (payloads: any[]) => {
        try {
            await createExpenses(payloads);
            await loadData(true);
        } catch (error) {
            console.error(error);
        }
    }, [loadData]);

    const handleProcessAIImport = useCallback(async (content: string, type: any, onPhase?: (phase: 'analyzing' | 'saving' | 'loading') => void) => {
        try {
            onPhase?.('analyzing');
            const parsed = await processAIImport(content, type);
            if (parsed.length === 0) {
                alert(isEn ? "AI could not identify any expenses. Please check the content format." : "AI 未能識別任何支出項目，請確認內容格式。");
                return;
            }

            const entries = parsed.map((item: any) => ({
                ...item,
                is_reviewed: false,
                is_automated: true,
                project_label: 'general',
                paid_by: 'PY',
                paid_for: 'Both',
                currency: 'TWD'
            }));

            onPhase?.('saving');
            await createExpenses(entries);
            onPhase?.('loading');
            await loadData(true);
        } catch (error: any) {
            console.error("AI Import Error:", error);
            const msg = error?.message || "";
            if (msg.includes("429") || msg.includes("quota")) {
                throw new Error(isEn ? "AI service quota reached or busy. Please try again in a minute." : "AI 服務額度已達上限或過於繁忙，目前無法解析。請稍候一分鐘再試，或是手動貼入較短的內容。");
            }
            throw new Error(msg || (isEn ? "An error occurred during AI parsing." : "AI 解析過程發生未知錯誤，請確認內容格式是否正確。"));
        }
    }, [loadData, isEn]);

    const handleDeleteSettlement = useCallback(async (id: string) => {
        if (!confirm(isEn ? "Are you sure you want to delete this settlement record?" : "確定要刪除此筆結算紀錄嗎？")) return;
        try {
            await deleteSettlement(id);
            await loadData(true);
        } catch (error) {
            console.error(error);
        }
    }, [loadData, isEn]);

    const handleSaveSettlement = useCallback(async (data: any) => {
        try {
            if (editingSettlement) {
                await updateSettlement(editingSettlement.id, data);
            } else {
                await createSettlement(data);
            }
            setEditingSettlement(null);
            await loadData(true);
        } catch (error) {
            console.error(error);
            throw error;
        }
    }, [editingSettlement, loadData]);

    return {
        expenses,
        unreviewedCount,
        anomalies,
        recentExpenses,
        categories,
        goals,
        recurringBills,
        recurringMigrationMissing,
        classificationRules,
        rulesMigrationMissing,
        reloadRecurring,
        reloadRules,
        settlement,
        settlementHistory,
        isLoading,
        isInitialLoading,
        activeTab,
        setActiveTab,

        // Stats
        filterMode, setFilterMode,
        selectedMonth, setSelectedMonth,
        selectedYear, setSelectedYear,
        selectedQuarter, setSelectedQuarter,
        stats,

        // Unified List & Batch Actions
        showUnconfirmedOnly, setShowUnconfirmedOnly,
        selectedIds, setSelectedIds, toggleSelection, toggleSelectAll,
        stagedUpdates, setStagedUpdates, handleStageUpdate,
        isBatchMode, setIsBatchMode,
        paidForFilter, setPaidForFilter,
        handleBatchConfirmChanges,

        // Modal states
        showModal, setShowModal,
        showImportModal, setShowImportModal,
        showCategoryMgmt, setShowCategoryMgmt,
        showHistoryModal, setShowHistoryModal,
        showPartialSettlementModal, setShowPartialSettlementModal,
        showAllExpensesModal, setShowAllExpensesModal,
        editingSettlement, setEditingSettlement,

        // Filters
        startDate, setStartDate,
        endDate, setEndDate,

        // Handlers
        loadData,
        handleConfirm,
        handleBatchConfirm,
        handleDeleteExpense,
        handleCreateExpense,
        handleCreateExpenses,
        handleProcessAIImport,
        handleDeleteSettlement,
        handleDeleteBulk,
        handleSaveSettlement
    };
}
