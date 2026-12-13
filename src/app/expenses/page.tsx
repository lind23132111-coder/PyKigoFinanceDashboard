"use client";

import React, { useState, useEffect, useCallback, useMemo } from 'react';
import {
    Plus,
    Zap,
    ChevronRight,
    TrendingUp,
    LayoutGrid,
    Target,
    Users2,
    BarChart3,
    CheckCircle,
    Calendar,
    Repeat,
    ShieldCheck
} from "lucide-react";
import { cn } from "@/lib/utils";
import {
    formatSignedTwd,
    buildYearRange
} from "@/lib/expense-helpers";

import { useExpenses } from "@/hooks/useExpenses";
import { SettlementSummary } from "@/components/expenses/SettlementSummary";
import {
    ExpenseModals,
    ExpenseEntryModal,
    CategoryManagementModal,
    ImportDataModal
} from "@/components/expenses/ExpenseModals";
import {
    TabButton,
    ExpenseItemCard,
    AllExpensesModal,
    BatchActionsBar
} from "@/components/expenses/ExpenseGroups";
import { StatCard } from "@/components/expenses/StatCard";
import { ExpenseCategoryChart } from "@/components/expenses/ExpenseCategoryChart";
import { PipelineAnomalyBanner } from "@/components/expenses/PipelineAnomalyBanner";
import { RecurringBillsPanel } from "@/components/expenses/RecurringBillsPanel";
import { ClassificationRulesPanel } from "@/components/expenses/ClassificationRulesPanel";
import { getRecurringBills } from "@/app/actions/recurring";
import { getClassificationRules } from "@/app/actions/rules";
import { summarizeRecurringBills } from "@/lib/recurring-helpers";
import type { ClassificationRule, RecurringBill } from "@/types/expenses";
import { useLanguage } from "@/context/LanguageContext";

export default function ExpensesPage() {
    const { t } = useLanguage();
    const {
        expenses,
        unreviewed,
        anomalies,
        recentExpenses,
        categories,
        goals,
        settlement,
        settlementHistory,
        isLoading,
        isInitialLoading,
        activeTab,
        setActiveTab,

        // Modals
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

        // Actions
        loadData,
        handleConfirm,
        handleBatchConfirm,
        handleDeleteExpense,
        handleDeleteBulk,
        handleCreateExpense,
        handleCreateExpenses,
        handleProcessAIImport,
        handleDeleteSettlement,
        handleSaveSettlement,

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
        handleBatchConfirmChanges
    } = useExpenses();

    const [isListExpanded, setIsListExpanded] = useState(false);

    const yearOptions = React.useMemo(
        () => buildYearRange(new Date().getFullYear()),
        []
    );

    // Memoized stats calculation
    const currentMonthExpenses = React.useMemo(() =>
        stats?.currentMonth?.total || 0,
        [stats?.currentMonth?.total]);

    const currentDailyExpenses = React.useMemo(() =>
        stats?.currentMonth?.dailyTotal ?? currentMonthExpenses,
        [stats?.currentMonth?.dailyTotal, currentMonthExpenses]);

    // Accurate daily average calculation based on selected range
    const daysCount = React.useMemo(() => {
        if (!startDate || !endDate) return 1;
        const s = new Date(startDate);
        const e = new Date(endDate);
        const diff = Math.ceil((e.getTime() - s.getTime()) / (1000 * 60 * 60 * 24)) + 1;

        // If the selected range includes "today", we only average up to today for a more realistic estimate
        const today = new Date();
        today.setHours(0, 0, 0, 0);
        if (s <= today && e >= today) {
            return Math.ceil((today.getTime() - s.getTime()) / (1000 * 60 * 60 * 24)) + 1;
        }

        return diff || 1;
    }, [startDate, endDate]);

    const avgDaily = React.useMemo(() =>
        currentMonthExpenses / daysCount,
        [currentMonthExpenses, daysCount]);

    // Goal progress (if activeTab is a goal)
    const [viewMode, setViewMode] = useState<'ledger' | 'recurring' | 'rules'>('ledger');
    const [recurringBills, setRecurringBills] = useState<RecurringBill[]>([]);
    const [recurringMigrationMissing, setRecurringMigrationMissing] = useState(false);
    const [classificationRules, setClassificationRules] = useState<ClassificationRule[]>([]);
    const [rulesMigrationMissing, setRulesMigrationMissing] = useState(false);

    const loadRecurring = useCallback(async () => {
        const res = await getRecurringBills();
        setRecurringBills(res.bills);
        setRecurringMigrationMissing(res.migrationMissing);
    }, []);

    const loadRules = useCallback(async () => {
        const res = await getClassificationRules();
        setClassificationRules(res.rules);
        setRulesMigrationMissing(res.migrationMissing);
    }, []);

    useEffect(() => {
        loadRecurring();
        loadRules();
    }, [loadRecurring, loadRules]);

    const recurringSummary = useMemo(
        () => summarizeRecurringBills(recurringBills),
        [recurringBills]
    );

    const activeGoal = React.useMemo(() =>
        goals.find(g => g.id === activeTab) || null,
        [goals, activeTab]);

    const isProjectTab = activeTab !== 'all' && activeTab !== 'general';

    const goalProjectExpenses = React.useMemo(() =>
        stats?.allTimeTotal || 0,
        [stats?.allTimeTotal]);

    const goalProgress = React.useMemo(() =>
        activeGoal ? (goalProjectExpenses / (activeGoal.target_amount || 1)) * 100 : 0,
        [activeGoal, goalProjectExpenses]);

    if (isInitialLoading) {
        return (
            <div className="flex items-center justify-center min-h-screen bg-white">
                <div className="flex flex-col items-center gap-4">
                    <div className="w-12 h-12 border-4 border-indigo-200 border-t-indigo-600 rounded-full animate-spin" />
                    <p className="text-sm font-black text-indigo-900/40 uppercase tracking-widest">{t('expenses.initDataLoading')}</p>
                </div>
            </div>
        );
    }

    return (
        <div className={cn(
            "max-w-[1600px] mx-auto p-4 md:p-10 space-y-10 font-sans pb-32 transition-opacity duration-300",
            isLoading ? "opacity-60 pointer-events-none" : "opacity-100"
        )}>
            {/* Header Section */}
            <div className="flex flex-col md:flex-row md:items-end justify-between gap-8 mb-4">
                <div className="space-y-3">
                    <div className="flex items-center gap-3">
                        <div className="bg-indigo-600 text-white p-2.5 rounded-2xl shadow-lg shadow-indigo-200">
                            <Zap className="w-6 h-6" />
                        </div>
                        <h1 className="text-4xl md:text-5xl font-black text-gray-900 tracking-tighter">
                            {t('expenses.title')} <span className="text-indigo-600">{t('expenses.titleSuffix')}</span>
                        </h1>
                    </div>
                    <p className="text-sm font-bold text-gray-400 uppercase tracking-widest pl-1">{t('expenses.subtitle')}</p>
                </div>

                <div className="flex flex-wrap items-center gap-3 md:gap-4">
                    <button
                        onClick={() => setShowImportModal(true)}
                        className="flex items-center gap-2 md:gap-2.5 px-4 md:px-6 py-3 md:py-4 bg-amber-500 hover:bg-amber-600 text-white rounded-2xl md:rounded-[1.5rem] font-black text-xs md:text-sm transition-all shadow-xl shadow-amber-100 border border-amber-400 active:scale-95 group flex-1 md:flex-none"
                    >
                        <Zap className="w-4 h-4 text-amber-200 group-hover:rotate-12 transition-transform" />
                        {t('expenses.aiImportBtn')}
                    </button>
                    <button
                        onClick={() => setShowModal(true)}
                        className="flex items-center gap-2 md:gap-2.5 px-6 md:px-8 py-3 md:py-4 bg-indigo-600 hover:bg-indigo-700 text-white rounded-2xl md:rounded-[1.5rem] font-black text-xs md:text-sm transition-all shadow-xl shadow-indigo-100 border border-indigo-500 active:scale-95 group flex-1 md:flex-none"
                    >
                        <Plus className="w-4 h-4 md:w-5 md:h-5 group-hover:rotate-90 transition-transform" />
                        {t('expenses.manualEntryBtn')}
                    </button>
                </div>
            </div>

            <PipelineAnomalyBanner anomalies={anomalies} />

            {/* Top View Switcher: Ledger vs Fixed / Recurring Bills */}
            <div className="inline-flex items-center gap-1.5 bg-gray-100/80 p-1.5 rounded-2xl border border-gray-200/70">
                <button
                    onClick={() => setViewMode('ledger')}
                    className={cn(
                        "inline-flex items-center gap-2 px-5 py-2.5 rounded-xl text-xs md:text-sm font-black transition-all",
                        viewMode === 'ledger'
                            ? "bg-white text-indigo-600 shadow-sm"
                            : "text-gray-500 hover:text-gray-800"
                    )}
                >
                    <LayoutGrid className="w-4 h-4" />
                    收支總覽與審核
                </button>
                <button
                    onClick={() => setViewMode('recurring')}
                    className={cn(
                        "inline-flex items-center gap-2 px-5 py-2.5 rounded-xl text-xs md:text-sm font-black transition-all",
                        viewMode === 'recurring'
                            ? "bg-white text-indigo-600 shadow-sm"
                            : "text-gray-500 hover:text-gray-800"
                    )}
                >
                    <Repeat className="w-4 h-4" />
                    固定支出分析
                    {recurringSummary.candidateCount > 0 && (
                        <span className="px-2 py-0.5 rounded-full bg-amber-500 text-white text-[10px] font-black">
                            {recurringSummary.candidateCount} 待審
                        </span>
                    )}
                    {recurringSummary.overdueCount > 0 && (
                        <span className="px-2 py-0.5 rounded-full bg-rose-500 text-white text-[10px] font-black">
                            {recurringSummary.overdueCount} 逾期
                        </span>
                    )}
                </button>
                <button
                    onClick={() => setViewMode('rules')}
                    className={cn(
                        "inline-flex items-center gap-2 px-5 py-2.5 rounded-xl text-xs md:text-sm font-black transition-all",
                        viewMode === 'rules'
                            ? "bg-white text-emerald-600 shadow-sm"
                            : "text-gray-500 hover:text-gray-800"
                    )}
                >
                    <ShieldCheck className="w-4 h-4" />
                    自動規則
                    {classificationRules.filter((r) => r.enabled).length > 0 && (
                        <span className="px-2 py-0.5 rounded-full bg-emerald-100 text-emerald-700 text-[10px] font-black">
                            {classificationRules.filter((r) => r.enabled).length}
                        </span>
                    )}
                </button>
            </div>

            {viewMode === 'recurring' ? (
                <RecurringBillsPanel
                    bills={recurringBills}
                    migrationMissing={recurringMigrationMissing}
                    onRefresh={loadRecurring}
                />
            ) : viewMode === 'rules' ? (
                <ClassificationRulesPanel
                    rules={classificationRules}
                    categories={categories}
                    migrationMissing={rulesMigrationMissing}
                    onRefresh={loadRules}
                    onExpensesChanged={loadData}
                />
            ) : (
            <>
            {/* Main Content Grid */}
            <div className="grid grid-cols-1 lg:grid-cols-12 gap-8 items-stretch">
                {/* Stats Section */}
                <div className="lg:col-span-7 flex flex-col gap-6 h-full">
                    {/* Relocated Filters - Two Rows */}
                    <div className="space-y-4">
                        {/* Row 1: Project Tabs */}
                        <div className="bg-white/40 p-3 rounded-3xl border border-gray-100 shadow-sm backdrop-blur-sm">
                            <div className="flex items-center gap-1 bg-gray-100/50 p-1 rounded-2xl overflow-x-auto no-scrollbar">
                                <TabButton
                                    active={activeTab === 'all'}
                                    onClick={() => setActiveTab('all')}
                                    icon={<LayoutGrid className="w-4 h-4" />}
                                    label={t('expenses.tabAll')}
                                />
                                <TabButton
                                    active={activeTab === 'general'}
                                    onClick={() => setActiveTab('general')}
                                    icon={<Users2 className="w-4 h-4" />}
                                    label={t('expenses.tabGeneral')}
                                />
                                {goals.map(goal => (
                                    <TabButton
                                        key={goal.id}
                                        active={activeTab === goal.id}
                                        onClick={() => setActiveTab(goal.id)}
                                        icon={<Target className="w-4 h-4" />}
                                        label={goal.name}
                                    />
                                ))}
                            </div>
                        </div>

                        {/* Row 2: Shared Filters Row */}
                        <div className="flex flex-col md:flex-row md:items-center justify-between gap-4">
                            {/* Paid For Filter - Always Visible */}
                            <div className="bg-white/40 p-2 rounded-2xl border border-gray-100 shadow-sm backdrop-blur-sm flex items-center gap-2">
                                <span className="text-[10px] font-black text-gray-400 uppercase tracking-widest pl-2">{t('expenses.beneficiaryLabel')}</span>
                                <div className="flex items-center gap-1 bg-gray-100/50 p-1 rounded-xl">
                                    {[
                                        { id: 'Both', label: t('expenses.tabAll') },
                                        { id: 'PY', label: 'PY' },
                                        { id: 'Kigo', label: 'Kigo' }
                                    ].map(beneficiary => (
                                        <button
                                            key={beneficiary.id}
                                            onClick={() => setPaidForFilter(beneficiary.id)}
                                            className={cn(
                                                "px-4 py-1.5 rounded-lg text-[10px] font-black transition-all",
                                                paidForFilter === beneficiary.id ? "bg-white text-indigo-600 shadow-sm" : "text-gray-400 hover:text-gray-600"
                                            )}
                                        >
                                            {beneficiary.label}
                                        </button>
                                    ))}
                                </div>
                            </div>

                            {/* Date Mode & Range Picker - Hide only when in project view */}
                            {!isProjectTab && (
                                <div className="flex flex-col md:flex-row md:items-center justify-between bg-white/40 p-3 rounded-[2rem] border border-gray-100 shadow-sm backdrop-blur-sm gap-4 animate-in fade-in slide-in-from-top-2 flex-1">
                                    <div className="flex items-center gap-2 bg-gray-100/50 p-1 rounded-2xl">
                                        {[
                                            { id: 'month', label: t('expenses.filterMonth') },
                                            { id: 'quarter', label: t('expenses.filterQuarter') },
                                            { id: 'year', label: t('expenses.filterYear') }
                                        ].map(mode => (
                                            <button
                                                key={mode.id}
                                                onClick={() => setFilterMode(mode.id as any)}
                                                className={cn(
                                                    "px-4 py-1.5 rounded-xl text-[10px] font-black transition-all",
                                                    filterMode === mode.id ? "bg-white text-indigo-600 shadow-sm" : "text-gray-400 hover:text-gray-600"
                                                )}
                                            >
                                                {mode.label}
                                            </button>
                                        ))}
                                    </div>

                                    <div className="flex items-center gap-3 bg-white border border-gray-100 p-1.5 px-4 rounded-2xl shadow-sm flex-1 md:flex-none">
                                        <Calendar className="w-4 h-4 text-indigo-500" />
                                        <div className="flex items-center gap-4">
                                            {filterMode === 'month' && (
                                                <div className="flex flex-col">
                                                    <input
                                                        type="month"
                                                        value={selectedMonth}
                                                        onChange={(e) => setSelectedMonth(e.target.value)}
                                                        className="bg-transparent border-none pr-3 text-sm font-black text-slate-900 outline-none cursor-pointer leading-tight uppercase"
                                                    />
                                                </div>
                                            )}
                                            {filterMode === 'quarter' && (
                                                <>
                                                    <div className="flex flex-col">
                                                        <select
                                                            value={selectedYear}
                                                            onChange={(e) => setSelectedYear(e.target.value)}
                                                            className="bg-transparent border-none text-sm font-black text-slate-900 outline-none cursor-pointer leading-tight"
                                                        >
                                                            {yearOptions.map(y => <option key={y} value={y.toString()}>{y}</option>)}
                                                        </select>
                                                    </div>
                                                    <div className="w-px h-6 bg-gray-100" />
                                                    <div className="flex flex-col">
                                                        <select
                                                            value={selectedQuarter}
                                                            onChange={(e) => setSelectedQuarter(parseInt(e.target.value))}
                                                            className="bg-transparent border-none text-sm font-black text-slate-900 outline-none cursor-pointer leading-tight uppercase"
                                                        >
                                                            {[1, 2, 3, 4].map(q => <option key={q} value={q}>Q{q}</option>)}
                                                        </select>
                                                    </div>
                                                </>
                                            )}
                                            {filterMode === 'year' && (
                                                <div className="flex flex-col">
                                                    <select
                                                        value={selectedYear}
                                                        onChange={(e) => setSelectedYear(e.target.value)}
                                                        className="bg-transparent border-none text-sm font-black text-slate-900 outline-none cursor-pointer leading-tight"
                                                    >
                                                        {yearOptions.map(y => <option key={y} value={y.toString()}>{y}</option>)}
                                                    </select>
                                                </div>
                                            )}
                                        </div>
                                    </div>
                                </div>
                            )}
                        </div>
                    </div>

                    <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
                        {!isProjectTab && (
                            <>
                                <StatCard
                                    icon={<TrendingUp className="w-6 h-6" />}
                                    label={t('expenses.accumulatedExpense')}
                                    value={formatSignedTwd(currentMonthExpenses)}
                                    subtext={`${startDate} ~ ${endDate}`}
                                    color="indigo"
                                    change={stats?.comparison !== undefined ? `${stats.comparison > 0 ? '+' : ''}${stats.comparison}%` : undefined}
                                    loading={isLoading}
                                />
                                <StatCard
                                    icon={<BarChart3 className="w-6 h-6" />}
                                    label={t('expenses.avgDailyExpense')}
                                    value={formatSignedTwd(Math.round(avgDaily))}
                                    subtext={t('expenses.avgDailySubtext', { days: daysCount })}
                                    color="amber"
                                    loading={isLoading}
                                />
                            </>
                        )}

                        {activeGoal ? (
                            <div className="md:col-span-2">
                                <StatCard
                                    icon={<Target className="w-6 h-6" />}
                                    label={`${activeGoal?.name || 'Goal'} ${t('expenses.goalProgress')}`}
                                    value={`${Math.round(goalProgress)}% (${goalProjectExpenses.toLocaleString()} / ${activeGoal.target_amount?.toLocaleString()})`}
                                    subtext={`NT$ ${Math.max(0, (activeGoal.target_amount || 0) - goalProjectExpenses).toLocaleString()}`}
                                    progress={goalProgress}
                                    project
                                    loading={isLoading}
                                />
                            </div>
                        ) : (
                            <div className="md:col-span-2">
                                <div className="bg-white rounded-[2.5rem] p-8 shadow-sm border border-gray-100 h-full flex flex-col md:flex-row gap-8">
                                    <div className="flex-1">
                                        <div className="flex items-center gap-3 mb-6">
                                            <div className="w-10 h-10 rounded-xl bg-indigo-50 flex items-center justify-center text-indigo-600">
                                                <BarChart3 className="w-5 h-5" />
                                            </div>
                                            <h3 className="font-black text-lg text-slate-900 tracking-tight">{t('expenses.expenseDistTitle')}</h3>
                                        </div>
                                        <div className="space-y-6">
                                            <div className="flex flex-col">
                                                <span className="text-[10px] font-black text-slate-400 uppercase tracking-widest mb-1">{t('expenses.dailyExpensesTotal')}</span>
                                                <div className="text-3xl font-black text-slate-900 tracking-tighter">
                                                    {formatSignedTwd(currentDailyExpenses)}
                                                </div>
                                            </div>
                                            <p className="text-xs font-medium text-slate-400 leading-relaxed">
                                                {t('expenses.expenseDistSubtext')}
                                            </p>
                                        </div>
                                    </div>
                                    <div className="w-full md:w-[280px] h-[300px] flex items-center justify-center">
                                        <ExpenseCategoryChart
                                            data={stats?.currentMonth?.categories || []}
                                            loading={isLoading}
                                        />
                                    </div>
                                </div>
                            </div>
                        )}
                    </div>
                </div>

                {/* Settlement Section */}
                <div className="lg:col-span-5 h-full">
                    <SettlementSummary
                        settlement={settlement}
                        onOpenHistory={() => setShowHistoryModal(true)}
                        onOpenSettlement={() => setShowPartialSettlementModal(true)}
                    />
                </div>
            </div>

            {/* Focused Action Section */}
            <div className="bg-slate-900 rounded-[3rem] p-10 md:p-16 shadow-2xl relative overflow-hidden group">
                <div className="absolute top-0 right-0 w-96 h-96 bg-indigo-500/10 blur-[100px] rounded-full -mr-48 -mt-48 transition-all group-hover:bg-indigo-500/20" />
                <div className="absolute bottom-0 left-0 w-64 h-64 bg-amber-500/5 blur-[80px] rounded-full -ml-32 -mb-32" />

                <div className="relative z-10 flex flex-col md:flex-row md:items-center justify-between gap-12">
                    <div className="max-w-xl">
                        <div className="inline-flex items-center gap-2 px-4 py-1.5 rounded-full bg-white/5 border border-white/10 text-[10px] font-black text-indigo-400 uppercase tracking-widest mb-6">
                            Transaction Management
                        </div>
                        <h3 className="text-4xl md:text-5xl font-black text-white tracking-tighter leading-tight">
                            {t('expenses.manageDetailsBtn')}
                        </h3>
                        <p className="text-gray-400 font-medium text-lg mt-6 leading-relaxed">
                            {t('expenses.manageDetailsSubtext')}
                        </p>
                    </div>

                    <button
                        onClick={() => setShowAllExpensesModal(true)}
                        className="flex-shrink-0 flex items-center gap-4 px-10 py-6 bg-white hover:bg-indigo-50 text-slate-900 rounded-[2rem] font-black text-lg transition-all shadow-2xl shadow-indigo-500/20 active:scale-95 group relative"
                    >
                        <span>{t('expenses.manageDetailsBtn')}</span>
                        {unreviewed.length > 0 && (
                            <span className="bg-amber-500 text-white text-xs font-black px-2.5 py-1 rounded-full shadow-sm">
                                {unreviewed.length} 待確認
                            </span>
                        )}
                        <div className="w-8 h-8 rounded-full bg-indigo-600 text-white flex items-center justify-center group-hover:translate-x-1 transition-transform">
                            <ChevronRight className="w-5 h-5" />
                        </div>
                    </button>
                </div>
            </div>
            </>
            )}

            {/* Modals Assembly */}
            <ExpenseModals
                showModal={showModal}
                setShowModal={setShowModal}
                showImportModal={showImportModal}
                setShowImportModal={setShowImportModal}
                showCategoryMgmt={showCategoryMgmt}
                setShowCategoryMgmt={setShowCategoryMgmt}
                showHistoryModal={showHistoryModal}
                setShowHistoryModal={setShowHistoryModal}
                showPartialSettlementModal={showPartialSettlementModal}
                setShowPartialSettlementModal={setShowPartialSettlementModal}
                showAllExpensesModal={showAllExpensesModal}
                setShowAllExpensesModal={setShowAllExpensesModal}

                categories={categories}
                goals={goals}
                settlement={settlement}
                settlementHistory={settlementHistory}
                editingSettlement={editingSettlement}
                setEditingSettlement={setEditingSettlement}

                activeTab={activeTab}
                startDate={startDate}
                endDate={endDate}

                onUpdate={() => loadData(true)}
                handleCreateExpense={handleCreateExpense}
                handleCreateExpenses={handleCreateExpenses}
                handleProcessAIImport={handleProcessAIImport}
                handleDeleteSettlement={handleDeleteSettlement}
                handleSaveSettlement={handleSaveSettlement}
            />
        </div>
    );
}
