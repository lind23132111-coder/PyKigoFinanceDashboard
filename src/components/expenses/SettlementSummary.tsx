"use client";

import React, { useState, memo } from 'react';
import {
    CheckCircle,
    TrendingUp,
    TrendingDown,
    Info,
    X,
    History,
    PenLine,
    Trash2,
    ArrowRightLeft,
    Layers,
    ChevronDown,
    ChevronUp
} from "lucide-react";
import { cn } from "@/lib/utils";
import { formatSignedCurrency, resolveSettlementHistoryView } from "@/lib/expense-helpers";
import { useLanguage } from "@/context/LanguageContext";

/**
 * Settlement Summary Card
 */
export const SettlementSummary = memo(function SettlementSummary({
    settlement,
    onOpenSettlement,
    onOpenHistory
}: {
    settlement: any,
    onOpenSettlement: () => void,
    onOpenHistory: () => void
}) {
    const { t, lang } = useLanguage();
    const isEn = lang === 'en';
    const [showBreakdown, setShowBreakdown] = useState(false);
    if (!settlement) return null;

    const bd = settlement.breakdown;

    const statusTitle = settlement.net_balance === 0
        ? (isEn ? 'Currently Settled' : '目前已結清')
        : (settlement.net_balance < 0 ? (isEn ? 'PY Pending Payment' : 'PY 待支付') : (isEn ? 'Kigo Pending Payment' : 'Kigo 待支付'));

    return (
        <div className="bg-slate-900 rounded-[2.5rem] p-8 text-white shadow-2xl shadow-indigo-900/40 relative overflow-hidden group">
            <div className="absolute top-0 right-0 w-64 h-64 bg-indigo-500/10 rounded-full -mr-32 -mt-32 blur-3xl group-hover:bg-indigo-500/20 transition-all duration-700"></div>
            <div className="absolute bottom-0 left-0 w-48 h-48 bg-emerald-500/10 rounded-full -ml-24 -mb-24 blur-3xl group-hover:bg-emerald-500/20 transition-all duration-700"></div>

            <div className="relative z-10 flex flex-col h-full space-y-6">
                <div>
                    <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
                        <div className="flex items-center gap-2">
                            <div className="w-2 h-2 bg-indigo-400 rounded-full animate-pulse"></div>
                            <span className="text-[10px] font-black uppercase tracking-[0.25em] text-indigo-300">Live Settlement Status</span>
                        </div>
                        <span className="text-[10px] font-bold px-2.5 py-1 rounded-full bg-white/5 border border-white/10 text-slate-300 tracking-wide">
                            {settlement.cutover_date
                                ? (isEn ? `AA Since ${settlement.cutover_date}` : `AA 起算：${settlement.cutover_date}`)
                                : (isEn ? 'All-Time AA' : '全期累計 AA')}
                        </span>
                    </div>

                    <div className="flex flex-col md:flex-row md:items-end justify-between gap-4">
                        <div>
                            <h3 className="text-2xl md:text-3xl font-black tracking-tighter mb-1">
                                {statusTitle}
                            </h3>
                            <div className="text-4xl md:text-5xl font-black tracking-tighter text-transparent bg-clip-text bg-gradient-to-r from-white to-gray-400">
                                ${settlement.abs_balance.toLocaleString()}
                            </div>
                        </div>

                        <div className="flex gap-2">
                            <button
                                onClick={onOpenHistory}
                                className="p-3 bg-slate-800/80 hover:bg-slate-700/80 rounded-2xl transition-all border border-slate-700/50 text-slate-400 hover:text-white group/hist"
                                title={isEn ? "View History" : "查看歷史紀錄"}
                            >
                                <History className="w-5 h-5 group-hover/hist:rotate-[-45deg] transition-transform" />
                            </button>
                            <div className={cn(
                                "flex items-center gap-2 px-4 py-2 rounded-2xl text-[10px] font-black uppercase tracking-widest border shadow-inner",
                                settlement.net_balance <= 0 ? "bg-indigo-500/10 text-indigo-400 border-indigo-500/20" : "bg-emerald-500/10 text-emerald-400 border-emerald-500/20"
                            )}>
                                <Layers className="w-3.5 h-3.5" />
                                {settlement.balance_status}
                            </div>
                        </div>
                    </div>
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                    <div className="bg-white/5 p-4 rounded-3xl border border-white/10 backdrop-blur-md">
                        <div className="text-[10px] font-black text-slate-500 uppercase mb-1 tracking-widest text-center sm:text-left">{isEn ? 'PY Credit' : 'PY 墊付'}</div>
                        <div className="text-xl md:text-2xl font-black text-slate-100 text-center sm:text-left">{formatSignedCurrency(settlement.py_credit, "$")}</div>
                        {bd && (
                            <div className="text-[10px] text-slate-400 font-semibold mt-1 text-center sm:text-left">
                                {isEn
                                    ? `50% shared ${formatSignedCurrency(bd.py_both_credit, "$")} + direct ${formatSignedCurrency(bd.py_kigo_credit, "$")}`
                                    : `共同 50% ${formatSignedCurrency(bd.py_both_credit, "$")} ＋ 代墊 ${formatSignedCurrency(bd.py_kigo_credit, "$")}`}
                            </div>
                        )}
                    </div>
                    <div className="bg-white/5 p-4 rounded-3xl border border-white/10 backdrop-blur-md">
                        <div className="text-[10px] font-black text-slate-500 uppercase mb-1 tracking-widest text-center sm:text-left">{isEn ? 'Kigo Credit' : 'Kigo 墊付'}</div>
                        <div className="text-xl md:text-2xl font-black text-slate-100 text-center sm:text-left">{formatSignedCurrency(settlement.py_debit, "$")}</div>
                        {bd && (
                            <div className="text-[10px] text-slate-400 font-semibold mt-1 text-center sm:text-left">
                                {isEn
                                    ? `50% shared ${formatSignedCurrency(bd.kigo_both_debit, "$")} + direct ${formatSignedCurrency(bd.kigo_py_debit, "$")}`
                                    : `共同 50% ${formatSignedCurrency(bd.kigo_both_debit, "$")} ＋ 代墊 ${formatSignedCurrency(bd.kigo_py_debit, "$")}`}
                            </div>
                        )}
                    </div>
                </div>

                {bd && (
                    <div className="rounded-2xl border border-white/10 bg-white/[0.03] overflow-hidden">
                        <button
                            type="button"
                            onClick={() => setShowBreakdown((v) => !v)}
                            aria-expanded={showBreakdown}
                            className="w-full px-4 py-2.5 flex items-center justify-between text-xs font-bold text-slate-300 hover:text-white hover:bg-white/5 transition-colors"
                        >
                            <span className="flex items-center gap-2">
                                <Info className="w-3.5 h-3.5 text-indigo-400" />
                                {showBreakdown
                                    ? (isEn ? 'Hide Reconciliation Breakdown' : '收合墊付驗算明細')
                                    : (isEn ? 'Expand Reconciliation Breakdown' : '展開墊付驗算明細（為何與單年總支出不同）')}
                            </span>
                            {showBreakdown ? <ChevronUp className="w-4 h-4 text-slate-400" /> : <ChevronDown className="w-4 h-4 text-slate-400" />}
                        </button>

                        {showBreakdown && (
                            <div className="px-4 pb-4 pt-2 border-t border-white/10 space-y-3 text-xs text-slate-300">
                                {/* 1. Payer x Target Matrix */}
                                <div className="space-y-1.5">
                                    <div className="text-[10px] font-black uppercase tracking-widest text-indigo-300">
                                        {isEn ? 'All-Time Expense Breakdown' : '全期已確認支出拆解（共 ' + bd.reviewed_count.toLocaleString() + ' 筆）'}
                                    </div>
                                    <div className="space-y-1 text-[11px]">
                                        <div className="flex justify-between gap-2">
                                            <span className="text-slate-400">{isEn ? 'PY → Shared (50%)' : 'PY 付共同（計 50%）'}</span>
                                            <span className="font-mono text-slate-200">
                                                {formatSignedCurrency(bd.pairs.py_both_raw, "$")} → <strong className="text-blue-300">{formatSignedCurrency(bd.py_both_credit, "$")}</strong>
                                            </span>
                                        </div>
                                        <div className="flex justify-between gap-2">
                                            <span className="text-slate-400">{isEn ? 'PY → Kigo (100%)' : 'PY 幫 Kigo 代墊（計 100%）'}</span>
                                            <span className="font-mono text-slate-200">
                                                {formatSignedCurrency(bd.pairs.py_kigo_raw, "$")} → <strong className="text-blue-300">{formatSignedCurrency(bd.py_kigo_credit, "$")}</strong>
                                            </span>
                                        </div>
                                        <div className="flex justify-between gap-2">
                                            <span className="text-slate-400">{isEn ? 'Kigo → Shared (50%)' : 'Kigo 付共同（計 50%）'}</span>
                                            <span className="font-mono text-slate-200">
                                                {formatSignedCurrency(bd.pairs.kigo_both_raw, "$")} → <strong className="text-emerald-300">{formatSignedCurrency(bd.kigo_both_debit, "$")}</strong>
                                            </span>
                                        </div>
                                        <div className="flex justify-between gap-2">
                                            <span className="text-slate-400">{isEn ? 'Kigo → PY (100%)' : 'Kigo 幫 PY 代墊（計 100%）'}</span>
                                            <span className="font-mono text-slate-200">
                                                {formatSignedCurrency(bd.pairs.kigo_py_raw, "$")} → <strong className="text-emerald-300">{formatSignedCurrency(bd.kigo_py_debit, "$")}</strong>
                                            </span>
                                        </div>
                                        <div className="flex justify-between gap-2 pt-1 border-t border-white/5">
                                            <span className="text-slate-500">{isEn ? 'Personal Spend (0% AA)' : '個人消費（不計入 AA：PY / Kigo）'}</span>
                                            <span className="font-mono text-slate-400">
                                                {formatSignedCurrency(bd.personal_total, "$")}
                                                <span className="text-[10px] text-slate-500 ml-1">
                                                    ({formatSignedCurrency(bd.pairs.py_py_raw, "$")} / {formatSignedCurrency(bd.pairs.kigo_kigo_raw, "$")})
                                                </span>
                                            </span>
                                        </div>
                                        <div className="flex justify-between gap-2 font-bold text-slate-200 pt-1 border-t border-white/10">
                                            <span>{isEn ? 'All-Time Reviewed Spend' : '全期已確認總支出（共同＋代墊＋個人）'}</span>
                                            <span className="font-mono">{formatSignedCurrency(bd.all_time_raw_total, "$")}</span>
                                        </div>
                                    </div>
                                </div>

                                {/* 2. Net Balance Formula */}
                                <div className="space-y-1 pt-2 border-t border-white/10 text-[11px]">
                                    <div className="text-[10px] font-black uppercase tracking-widest text-indigo-300 mb-1">
                                        {isEn ? 'Settlement Formula' : '結算驗算公式'}
                                    </div>
                                    <div className="flex justify-between gap-2">
                                        <span className="text-slate-400">{isEn ? 'Base Diff (PY − Kigo Credit)' : '帳面差額（PY 墊付 − Kigo 墊付）'}</span>
                                        <span className="font-mono text-slate-200">{formatSignedCurrency(settlement.base_balance, "$")}</span>
                                    </div>
                                    <div className="flex justify-between gap-2">
                                        <span className="text-slate-400">
                                            {isEn
                                                ? `Settled Offset (${bd.settlement_count} records)`
                                                : `歷史清帳沖銷（共 ${bd.settlement_count} 筆：PY 轉 Kigo − Kigo 轉 PY）`}
                                        </span>
                                        <span className="font-mono text-indigo-300">
                                            {bd.settled_by_py - bd.settled_by_kigo >= 0 ? "+" : ""}
                                            {formatSignedCurrency(bd.settled_by_py - bd.settled_by_kigo, "$")}
                                        </span>
                                    </div>
                                    <div className="flex justify-between gap-2 font-black text-white pt-1 border-t border-white/10">
                                        <span>{isEn ? 'Net Balance' : '目前淨餘額'}</span>
                                        <span className="font-mono">{formatSignedCurrency(settlement.net_balance, "$")}</span>
                                    </div>
                                </div>

                                {/* 3. Per-Year Breakdown */}
                                {bd.by_year.length > 0 && (
                                    <div className="space-y-1.5 pt-2 border-t border-white/10 text-[11px]">
                                        <div className="text-[10px] font-black uppercase tracking-widest text-indigo-300">
                                            {isEn ? 'Per-Year Summary' : '分年度小計（上方卡片僅顯示單一區間）'}
                                        </div>
                                        {bd.by_year.map((yr: any) => (
                                            <div key={yr.year} className="flex flex-wrap items-center justify-between gap-2 bg-white/[0.03] px-2.5 py-1.5 rounded-xl">
                                                <span className="font-bold text-slate-200">
                                                    {yr.year} <span className="text-[10px] text-slate-500 font-normal">({yr.count}{isEn ? ' tx' : ' 筆'})</span>
                                                </span>
                                                <div className="flex items-center gap-3 font-mono text-[10px]">
                                                    <span className="text-slate-400">{isEn ? 'Total' : '總'} {formatSignedCurrency(yr.raw_total, "$")}</span>
                                                    <span className="text-blue-300">PY {formatSignedCurrency(yr.py_credit, "$")}</span>
                                                    <span className="text-emerald-300">Kigo {formatSignedCurrency(yr.py_debit, "$")}</span>
                                                    <span className={cn("font-bold", yr.net_diff >= 0 ? "text-emerald-300" : "text-amber-300")}>
                                                        {yr.net_diff >= 0 ? "+" : ""}{formatSignedCurrency(yr.net_diff, "$")}
                                                    </span>
                                                </div>
                                            </div>
                                        ))}
                                    </div>
                                )}
                            </div>
                        )}
                    </div>
                )}

                <div className="flex items-center gap-3 px-4 py-3 bg-indigo-500/5 border border-indigo-500/10 rounded-2xl">
                    <div className="w-1.5 h-1.5 bg-indigo-500 rounded-full"></div>
                    <span className="text-[10px] font-bold text-slate-400 uppercase tracking-widest leading-none">
                        {settlement.summary}
                    </span>
                </div>

                <div className="mt-auto">
                    <button
                        onClick={onOpenSettlement}
                        disabled={settlement.abs_balance === 0}
                        className="w-full bg-white hover:bg-black hover:text-white text-slate-900 py-4.5 rounded-[1.5rem] font-black text-sm transition-all flex items-center justify-center gap-3 relative z-10 shadow-xl shadow-indigo-900/20 active:scale-[0.98] disabled:opacity-20 disabled:cursor-not-allowed group/btn"
                        style={{ height: '56px' }}
                    >
                        <CheckCircle className="w-5 h-5 text-indigo-600 transition-transform group-hover/btn:scale-110" />
                        {t('expenses.settlementSummaryTitle')}
                    </button>
                </div>
            </div>
        </div>
    );
});

/**
 * Settlement History Modal
 */
export function SettlementHistoryModal({
    history,
    activeTab = 'all',
    onClose,
    onDelete,
    onEdit
}: {
    history: any[],
    activeTab?: string,
    onClose: () => void,
    onDelete?: (id: string) => void,
    onEdit?: (item: any) => void
}) {
    const { lang } = useLanguage();
    const isEn = lang === 'en';
    const view = resolveSettlementHistoryView(history, activeTab);
    const [scope, setScope] = useState<'tab' | 'all'>(view.defaultScope);
    const displayedItems = view.isScopedTab
        ? (scope === 'tab' ? view.scopedItems : view.allLedgerItems)
        : view.allItems;
    const isShowingAllFallback = view.isScopedTab && scope === 'all' && view.scopedItems.length === 0 && view.allLedgerItems.length > 0;

    return (
        <div className="fixed inset-0 bg-slate-900/60 backdrop-blur-sm z-[150] flex items-center justify-center p-4">
            <div className="bg-white rounded-3xl w-full max-w-2xl overflow-hidden shadow-2xl border border-gray-100 flex flex-col max-h-[80vh]">
                <div className="p-6 border-b border-gray-100 flex items-center justify-between bg-gray-50/50">
                    <div className="flex items-center gap-3">
                        <div className="w-10 h-10 rounded-xl bg-indigo-50 flex items-center justify-center">
                            <History className="w-5 h-5 text-indigo-600" />
                        </div>
                        <div>
                            <h3 className="font-extrabold text-xl text-gray-900 tracking-tight">{isEn ? 'Settlement History' : '結算歷史紀錄'}</h3>
                            <p className="text-xs text-gray-500 font-medium">{isEn ? 'Historical records of all full and partial settlements' : '記錄過往的所有全額與部分結算'}</p>
                        </div>
                    </div>
                    <button onClick={onClose} className="p-2 hover:bg-white rounded-full transition-colors border border-transparent hover:border-gray-100 shadow-sm">
                        <X className="w-5 h-5 text-gray-400" />
                    </button>
                </div>

                {view.isScopedTab && (
                    <div className="px-6 pt-4 pb-2 flex flex-wrap items-center justify-between gap-2 border-b border-gray-100 bg-white">
                        <div className="inline-flex rounded-xl bg-gray-100 p-1 text-xs font-bold">
                            <button
                                type="button"
                                onClick={() => setScope('tab')}
                                className={cn(
                                    "px-3 py-1.5 rounded-lg transition-all",
                                    scope === 'tab' ? "bg-white text-gray-900 shadow-sm" : "text-gray-500 hover:text-gray-700"
                                )}
                            >
                                {isEn ? `This Tab (${view.scopedItems.length})` : `本分頁 (${view.scopedItems.length})`}
                            </button>
                            <button
                                type="button"
                                onClick={() => setScope('all')}
                                className={cn(
                                    "px-3 py-1.5 rounded-lg transition-all",
                                    scope === 'all' ? "bg-white text-indigo-600 shadow-sm" : "text-gray-500 hover:text-gray-700"
                                )}
                            >
                                {isEn ? `All Ledger (${view.allLedgerItems.length})` : `全帳本結算 (${view.allLedgerItems.length})`}
                            </button>
                        </div>
                        {isShowingAllFallback && (
                            <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-indigo-600 bg-indigo-50 px-3 py-1 rounded-full">
                                <Info className="w-3.5 h-3.5 shrink-0" />
                                {isEn
                                    ? `No tab-specific records; showing ${view.allLedgerItems.length} all-ledger settlements`
                                    : `此分頁尚無獨立結算，以下顯示全帳本紀錄（${view.allLedgerItems.length} 筆）`}
                            </span>
                        )}
                    </div>
                )}

                <div className="p-6 overflow-y-auto space-y-4 no-scrollbar">
                    {displayedItems.length === 0 ? (
                        <div className="py-20 text-center">
                            <div className="w-16 h-16 bg-gray-50 rounded-2xl flex items-center justify-center mx-auto mb-4 border border-dashed border-gray-200">
                                <History className="w-8 h-8 text-gray-300" />
                            </div>
                            <p className="text-gray-400 font-bold">{isEn ? 'No settlement history yet' : '尚無結算紀錄'}</p>
                            {view.isScopedTab && scope === 'tab' && view.allLedgerItems.length > 0 && (
                                <button
                                    type="button"
                                    onClick={() => setScope('all')}
                                    className="mt-4 px-4 py-2 rounded-xl bg-indigo-50 text-indigo-600 text-xs font-bold hover:bg-indigo-100 transition-colors"
                                >
                                    {isEn
                                        ? `View All-Ledger Settlements (${view.allLedgerItems.length})`
                                        : `查看全帳本結算紀錄（${view.allLedgerItems.length} 筆）`}
                                </button>
                            )}
                        </div>
                    ) : (
                        displayedItems.map((item) => (
                            <div key={item.id} className="group flex items-center justify-between p-4 rounded-2xl border border-gray-100 hover:border-indigo-100 hover:bg-indigo-50/30 transition-all">
                                <div className="flex items-center gap-4">
                                    <div className={cn(
                                        "w-12 h-12 rounded-xl flex items-center justify-center font-bold text-xs shadow-sm",
                                        item.payer === 'PY' ? "bg-blue-600 text-white" : "bg-emerald-600 text-white"
                                    )}>
                                        {item.payer}
                                    </div>
                                    <div className="flex flex-col">
                                        <div className="font-bold text-gray-900 flex items-center gap-2 flex-wrap">
                                            $ {item.amount.toLocaleString()}
                                            <span className="text-[10px] px-2 py-0.5 rounded-full bg-gray-100 text-gray-500 font-bold uppercase tracking-wider">
                                                Paid to {item.payee}
                                            </span>
                                        </div>
                                        <div className="text-xs font-semibold text-gray-400 mt-0.5">
                                            {item.settlement_date} • {item.notes || (isEn ? 'No notes' : '無備註')}
                                        </div>
                                    </div>
                                </div>
                                <div className="flex items-center gap-2">
                                    <div className="text-right mr-2">
                                        <div className="text-[10px] font-bold text-indigo-600 uppercase tracking-widest bg-indigo-50 px-2 py-1 rounded-lg">
                                            {item.project_label === 'all' ? (isEn ? 'All Projects' : '全專案') : item.project_label}
                                        </div>
                                    </div>
                                    <div className="flex items-center gap-1 opacity-0 group-hover:opacity-100 transition-opacity">
                                        <button
                                            onClick={() => onEdit?.(item)}
                                            className="p-2 text-gray-400 hover:text-indigo-600 hover:bg-white rounded-xl transition-all shadow-sm"
                                        >
                                            <PenLine className="w-4 h-4" />
                                        </button>
                                        <button
                                            onClick={() => onDelete?.(item.id)}
                                            className="p-2 text-gray-400 hover:text-red-500 hover:bg-white rounded-xl transition-all shadow-sm"
                                        >
                                            <Trash2 className="w-4 h-4" />
                                        </button>
                                    </div>
                                </div>
                            </div>
                        ))
                    )}
                </div>

                <div className="p-6 bg-gray-50 border-t border-gray-100 flex justify-end">
                    <button
                        onClick={onClose}
                        className="px-6 py-2.5 bg-white border border-gray-200 rounded-xl text-sm font-bold text-gray-600 hover:bg-gray-50 transition-all shadow-sm"
                    >
                        {isEn ? 'Close' : '關閉視窗'}
                    </button>
                </div>
            </div>
        </div>
    );
}

/**
 * Partial Settlement Modal
 */
export function PartialSettlementModal({
    settlement,
    activeTab,
    goals,
    onClose,
    onSubmit,
    isEditing
}: any) {
    const { lang } = useLanguage();
    const isEn = lang === 'en';
    const [amount, setAmount] = useState(isEditing ? (settlement.amount || 0) : (settlement.abs_balance || 0));
    const [notes, setNotes] = useState(settlement.notes || '');
    const [date, setDate] = useState(settlement.settlement_date || new Date().toISOString().split('T')[0]);

    const isPYPaying = isEditing
        ? settlement.payer === 'PY'
        : (settlement.net_balance || 0) < 0;
    const isKigoPaying = isEditing
        ? settlement.payer === 'Kigo'
        : (settlement.net_balance || 0) > 0;

    const currentAbsBalance = isEditing ? (settlement.amount || 0) : (settlement.abs_balance || 0);

    const handleSubmit = () => {
        if (amount <= 0 || (!isEditing && currentAbsBalance > 0 && amount > currentAbsBalance + 1)) {
            alert(isEn ? 'Amount must be greater than 0' : '金額必須大於 0');
            return;
        }

        const isGoalTab = activeTab !== 'all' && activeTab !== 'general';
        onSubmit({
            amount,
            settlement_date: date,
            payer: isPYPaying ? 'PY' : 'Kigo',
            payee: isPYPaying ? 'Kigo' : 'PY',
            project_label: isGoalTab ? 'all' : activeTab,
            goal_id: isGoalTab ? activeTab : null,
            notes: notes || (isEditing ? '' : (amount < currentAbsBalance ? (isEn ? 'Partial Settlement' : '部份結算') : (isEn ? 'Full Settlement' : '全額結算')))
        });
    };

    return (
        <div className="fixed inset-0 bg-slate-900/60 backdrop-blur-sm z-[150] flex items-center justify-center p-4">
            <div className="bg-white rounded-[2rem] w-full max-w-lg overflow-hidden shadow-2xl border border-gray-100">
                <div className="p-8 pb-4">
                    <div className="flex justify-between items-start mb-6">
                        <div className="w-14 h-14 rounded-2xl bg-indigo-600 flex items-center justify-center shadow-lg shadow-indigo-200">
                            <ArrowRightLeft className="w-7 h-7 text-white" />
                        </div>
                        <button onClick={onClose} className="p-2 hover:bg-gray-100 rounded-xl transition-colors">
                            <X className="w-6 h-6 text-gray-400" />
                        </button>
                    </div>

                    <h3 className="text-2xl font-black text-gray-900 tracking-tight mb-2">
                        {isEditing ? (isEn ? 'Edit Settlement' : '編輯結算紀錄') : (isEn ? 'Execute Settlement' : '執行分帳結算')}
                    </h3>
                    <p className="text-gray-500 font-medium">
                        {isEditing ? (isEn ? 'Modify previous settlement amount or notes' : '修改過往的結算金額或備註') : (isEn ? 'Record settlement payments between members' : '記錄雙方之間的代墊款項償還情況')}
                    </p>

                    <div className="mt-8 space-y-6">
                        <div className="bg-amber-50 rounded-2xl p-4 border border-amber-100 flex items-center justify-between">
                            <div className="flex items-center gap-3">
                                <div className={cn(
                                    "w-10 h-10 rounded-full flex items-center justify-center font-black text-base shadow-sm border",
                                    isPYPaying ? "bg-blue-600 text-white border-blue-400" : "bg-emerald-600 text-white border-emerald-400"
                                )}>
                                    {isPYPaying ? 'PY' : 'Kigo'}
                                </div>
                                <div className="text-amber-800">
                                    <div className="text-[10px] font-black uppercase tracking-widest opacity-60">Payer</div>
                                    <div className="text-sm font-bold">
                                        {isEditing ? `${isEn ? 'Amount' : '結算金額'} $${settlement.amount.toLocaleString()}` : `${isEn ? 'Total Owed' : '目前總欠款'} $${(settlement.abs_balance || 0).toLocaleString()}`}
                                    </div>
                                </div>
                            </div>
                            <div className="h-6 w-px bg-amber-200"></div>
                            <div className="flex items-center gap-3">
                                <div className="text-right text-amber-800">
                                    <div className="text-[10px] font-black uppercase tracking-widest opacity-60">Payee</div>
                                    <div className="text-sm font-bold">{isPYPaying ? 'Kigo' : 'PY'}</div>
                                </div>
                                <div className={cn(
                                    "w-10 h-10 rounded-full flex items-center justify-center font-black text-base shadow-sm border",
                                    !isPYPaying ? "bg-blue-600 text-white border-blue-400" : "bg-emerald-600 text-white border-emerald-400"
                                )}>
                                    {!isPYPaying ? 'PY' : 'Kigo'}
                                </div>
                            </div>
                        </div>

                        <div>
                            <label className="text-xs font-black text-gray-400 uppercase tracking-widest mb-2 block">{isEn ? 'Settlement Amount' : '結算金額'}</label>
                            <div className="relative">
                                <div className="absolute left-4 top-1/2 -translate-y-1/2 font-black text-gray-400 text-xl">$</div>
                                <input
                                    type="number"
                                    value={amount}
                                    onChange={(e) => setAmount(Number(e.target.value))}
                                    className="w-full bg-gray-50 border-2 border-gray-100 rounded-2xl py-4 pl-10 pr-6 font-black text-3xl text-gray-900 focus:border-indigo-500 transition-all outline-none"
                                />
                            </div>
                            {!isEditing && (
                                <div className="flex gap-2 mt-3">
                                    <button
                                        onClick={() => setAmount(settlement.abs_balance || 0)}
                                        className="text-[10px] font-black bg-white border border-gray-200 px-3 py-1 rounded-lg text-gray-500 hover:border-indigo-500 hover:text-indigo-600 transition-all shadow-sm"
                                    >
                                        {isEn ? 'Full Settle' : '全額結算'}
                                    </button>
                                    <button
                                        onClick={() => setAmount(Math.round((settlement.abs_balance || 0) / 2))}
                                        className="text-[10px] font-black bg-white border border-gray-200 px-3 py-1 rounded-lg text-gray-500 hover:border-indigo-500 hover:text-indigo-600 transition-all shadow-sm"
                                    >
                                        {isEn ? 'Settle Half' : '結算一半'}
                                    </button>
                                </div>
                            )}
                        </div>

                        <div className="grid grid-cols-2 gap-4">
                            <div>
                                <label className="text-xs font-black text-gray-400 uppercase tracking-widest mb-2 block">{isEn ? 'Settlement Date' : '結算日期'}</label>
                                <input
                                    type="date"
                                    value={date}
                                    onChange={(e) => setDate(e.target.value)}
                                    className="w-full bg-gray-50 border-2 border-gray-200 rounded-xl py-2 px-3 font-bold text-gray-900 text-sm focus:border-indigo-500 transition-all outline-none"
                                />
                            </div>
                            <div>
                                <label className="text-xs font-black text-gray-400 uppercase tracking-widest mb-2 block">{isEn ? 'Scope' : '結算範圍'}</label>
                                <div className="bg-slate-100 rounded-xl py-2 px-3 text-sm font-bold text-slate-600 flex items-center gap-2">
                                    <Layers className="w-3 h-3" /> {activeTab === 'all' ? (isEn ? 'All Ledger' : '全帳本') : (activeTab === 'general' ? (isEn ? 'General' : '日常家庭') : goals?.find((g: any) => g.id === activeTab)?.name)}
                                </div>
                            </div>
                        </div>

                        <div>
                            <label className="text-xs font-black text-gray-400 uppercase tracking-widest mb-2 block">{isEn ? 'Notes' : '備註'}</label>
                            <input
                                type="text"
                                placeholder={isEn ? "e.g. Paid via bank transfer..." : "例如：由轉帳支付..."}
                                value={notes}
                                onChange={(e) => setNotes(e.target.value)}
                                className="w-full bg-gray-50 border-2 border-gray-100 rounded-xl py-2 px-4 font-bold text-gray-900 text-sm focus:border-indigo-500 transition-all outline-none"
                            />
                        </div>
                    </div>
                </div>

                <div className="p-8 pt-4 flex gap-3">
                    <button
                        onClick={onClose}
                        className="flex-1 py-4 bg-gray-50 text-gray-500 rounded-2xl font-black text-sm hover:bg-gray-100 transition-all border border-gray-100"
                    >
                        {isEn ? 'Cancel' : '取消'}
                    </button>
                    <button
                        onClick={handleSubmit}
                        className="flex-[2] py-4 bg-indigo-600 text-white rounded-2xl font-black text-sm hover:bg-indigo-700 transition-all shadow-xl shadow-indigo-100 border border-indigo-500"
                    >
                        {isEn ? 'Confirm Settlement' : '確認結算'}
                    </button>
                </div>
            </div>
        </div>
    );
}
