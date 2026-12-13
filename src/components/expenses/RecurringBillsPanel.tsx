"use client";

import React, { useMemo, useState } from "react";
import {
    AlertTriangle,
    CalendarClock,
    Check,
    ChevronDown,
    ChevronUp,
    Clock,
    CreditCard,
    Edit3,
    Home,
    Layers,
    Pause,
    Play,
    Plus,
    Repeat,
    Sparkles,
    Trash2,
    X,
} from "lucide-react";
import type {
    RecurringBill,
    RecurringBillGroup,
    RecurringBillStatus,
    RecurringCadence,
} from "@/types/expenses";
import {
    CADENCE_LABELS,
    CADENCE_ORDER,
    getBillDueState,
    getBillYtdMetrics,
    getMonthlyAmortizedAmount,
    groupRecurringBillsForDisplay,
    summarizeRecurringBills,
} from "@/lib/recurring-helpers";
import {
    deleteRecurringBill,
    saveRecurringBill,
    updateRecurringBillStatus,
    type SaveRecurringBillInput,
} from "@/app/actions/recurring";
import { cn } from "@/lib/utils";

interface RecurringBillsPanelProps {
    bills: RecurringBill[];
    migrationMissing: boolean;
    onRefresh: () => Promise<void>;
}

const GROUP_LABELS: Record<RecurringBillGroup, string> = {
    housing_transfer: "房屋／房貸專戶",
    living: "常態生活固定",
    installment: "有期限分期",
    card_funding: "卡費分筆／帳戶調撥",
};

function fmtTwd(n: number): string {
    return `NT$${Math.round(n).toLocaleString()}`;
}

export function RecurringBillsPanel({
    bills,
    migrationMissing,
    onRefresh,
}: RecurringBillsPanelProps) {
    const [busyId, setBusyId] = useState<string | null>(null);
    const [showInactive, setShowInactive] = useState(false);
    const [editingBill, setEditingBill] = useState<RecurringBill | null>(null);
    const [showCreateModal, setShowCreateModal] = useState(false);
    const [formError, setFormError] = useState<string | null>(null);
    const [formState, setFormState] = useState<SaveRecurringBillInput>({
        name: "",
        owner: "Kigo",
        bill_group: "living",
        cadence: "monthly",
        status: "confirmed",
        expected_amount: 0,
        payment_method: "",
        anchor_day: null,
        next_expected_date: "",
        end_date: "",
        notes: "",
    });

    const summary = useMemo(() => summarizeRecurringBills(bills), [bills]);
    const grouped = useMemo(() => groupRecurringBillsForDisplay(bills), [bills]);

    const openCreate = () => {
        setEditingBill(null);
        setFormError(null);
        setFormState({
            name: "",
            owner: "Kigo",
            bill_group: "living",
            cadence: "monthly",
            status: "confirmed",
            expected_amount: 0,
            payment_method: "",
            anchor_day: null,
            next_expected_date: "",
            end_date: "",
            notes: "",
        });
        setShowCreateModal(true);
    };

    const openEdit = (bill: RecurringBill) => {
        setEditingBill(bill);
        setFormError(null);
        setFormState({
            id: bill.id,
            name: bill.name,
            owner: bill.owner,
            bill_group: bill.bill_group,
            cadence: bill.cadence,
            status: bill.status === "candidate" ? "confirmed" : bill.status,
            expected_amount: Number(bill.expected_amount || 0),
            payment_method: bill.payment_method || "",
            anchor_day: bill.anchor_day ?? null,
            next_expected_date: bill.next_expected_date || "",
            end_date: bill.end_date || "",
            notes: bill.notes || "",
        });
        setShowCreateModal(true);
    };

    const handleStatusChange = async (id: string, status: RecurringBillStatus) => {
        setBusyId(id);
        try {
            const res = await updateRecurringBillStatus(id, status);
            if (res.ok) {
                await onRefresh();
            }
        } finally {
            setBusyId(null);
        }
    };

    const handleDelete = async (id: string) => {
        if (!window.confirm("確定要永久刪除此固定支出項目嗎？")) return;
        setBusyId(id);
        try {
            const res = await deleteRecurringBill(id);
            if (res.ok) {
                await onRefresh();
            }
        } finally {
            setBusyId(null);
        }
    };

    const handleSaveForm = async (e: React.FormEvent) => {
        e.preventDefault();
        setFormError(null);
        setBusyId("form");
        try {
            const res = await saveRecurringBill({
                ...formState,
                anchor_day: formState.anchor_day ? Number(formState.anchor_day) : null,
                next_expected_date: formState.next_expected_date || null,
                end_date: formState.end_date || null,
            });
            if (!res.ok) {
                setFormError(res.error || "儲存失敗");
                return;
            }
            setShowCreateModal(false);
            await onRefresh();
        } finally {
            setBusyId(null);
        }
    };

    if (migrationMissing) {
        return (
            <div className="bg-amber-50 border border-amber-200 rounded-3xl p-8 text-amber-900 space-y-2">
                <div className="flex items-center gap-2 font-black text-lg">
                    <AlertTriangle className="w-5 h-5 text-amber-600" />
                    尚未套用固定支出 V4 資料表
                </div>
                <p className="text-sm font-medium text-amber-800">
                    請先在 Supabase SQL Editor 執行 <code className="bg-amber-100 px-1.5 py-0.5 rounded">supabase/migrations/20261213_recurring_bills_v4.sql</code> 與 <code className="bg-amber-100 px-1.5 py-0.5 rounded">supabase/scripts/sync_dev_schema_v4.sql</code>，再執行 <code className="bg-amber-100 px-1.5 py-0.5 rounded">finance-ingest detect-recurring --scan-gmail-months 12</code> 即可自動匯入固定帳單候選清單。
                </p>
            </div>
        );
    }

    const renderBillCard = (bill: RecurringBill, mode: "candidate" | "active" | "inactive") => {
        const monthly = getMonthlyAmortizedAmount(Number(bill.expected_amount || 0), bill.cadence);
        const ytd = getBillYtdMetrics(bill);
        const dueState = getBillDueState(bill);
        const isBusy = busyId === bill.id;
        const meta = (bill.metadata || {}) as Record<string, any>;
        const cpAcct = typeof meta.counterparty_account === "string" ? meta.counterparty_account : null;
        const payers = Array.isArray(meta.payers) ? (meta.payers as string[]) : [];
        const monthlyBreakdown = Array.isArray(meta.monthly_breakdown)
            ? (meta.monthly_breakdown as Array<{ month: string; total: number; tx_count: number; owners: string[] }>)
            : [];
        const multiTrancheMonths = monthlyBreakdown.filter((m) => m.tx_count > 1);

        return (
            <div
                key={bill.id}
                className={cn(
                    "bg-white rounded-2xl border p-4 md:p-5 transition-all flex flex-col md:flex-row md:items-center justify-between gap-4",
                    dueState === "overdue"
                        ? "border-rose-200 bg-rose-50/30"
                        : mode === "candidate"
                            ? "border-amber-200 bg-amber-50/20"
                            : "border-gray-100 hover:border-indigo-200 hover:shadow-sm"
                )}
            >
                <div className="space-y-1.5 min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                        <span className="font-black text-gray-900 text-sm md:text-base truncate">
                            {bill.name}
                        </span>
                        <span className={cn(
                            "px-2 py-0.5 rounded-full text-[10px] font-black",
                            bill.owner === "Kigo"
                                ? "bg-indigo-50 text-indigo-700"
                                : bill.owner === "PY"
                                    ? "bg-pink-50 text-pink-700"
                                    : "bg-emerald-50 text-emerald-700"
                        )}>
                            {bill.owner}
                        </span>
                        <span className="px-2 py-0.5 rounded-full text-[10px] font-black bg-gray-100 text-gray-600">
                            {CADENCE_LABELS[bill.cadence]}
                        </span>
                        {bill.payment_method && (
                            <span className="px-2 py-0.5 rounded-full text-[10px] font-bold bg-slate-100 text-slate-600">
                                {bill.payment_method}
                            </span>
                        )}
                        {cpAcct && (
                            <span
                                title="依標準化收款帳號跨人／跨出款銀行按月聚合"
                                className="px-2 py-0.5 rounded-full text-[10px] font-bold bg-teal-50 text-teal-700 border border-teal-200"
                            >
                                收款 {cpAcct.replace(":*", "-*")}
                            </span>
                        )}
                        {payers.length > 1 && (
                            <span className="px-2 py-0.5 rounded-full text-[10px] font-bold bg-emerald-50 text-emerald-700 border border-emerald-200">
                                跨人聚合：{payers.join("・")}
                            </span>
                        )}
                        {bill.bill_group === "card_funding" && mode === "candidate" && (
                            <span className="px-2 py-0.5 rounded-full text-[10px] font-bold bg-sky-50 text-sky-700 border border-sky-200">
                                卡費調撥（不重複計消費）
                            </span>
                        )}
                        {dueState === "overdue" && (
                            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-black bg-rose-100 text-rose-700">
                                <AlertTriangle className="w-3 h-3" />
                                疑漏繳／逾期
                            </span>
                        )}
                        {dueState === "due_soon" && (
                            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-black bg-amber-100 text-amber-700">
                                <Clock className="w-3 h-3" />
                                即將扣款
                            </span>
                        )}
                    </div>

                    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-gray-500 font-medium">
                        {bill.observed_count > 0 && (
                            <span>已觀測 {bill.observed_count} 期{bill.median_gap_days ? `（平均每 ${bill.median_gap_days} 天）` : ""}</span>
                        )}
                        {bill.last_seen_date && <span>上次：{bill.last_seen_date}</span>}
                        {multiTrancheMonths.length > 0 && (
                            <span className="text-teal-700 font-bold">
                                含 {multiTrancheMonths.length} 個月分筆／多人合計（最近 {multiTrancheMonths[multiTrancheMonths.length - 1].month}：{multiTrancheMonths[multiTrancheMonths.length - 1].tx_count} 筆合計 {fmtTwd(multiTrancheMonths[multiTrancheMonths.length - 1].total)}）
                            </span>
                        )}
                        {bill.next_expected_date && mode !== "inactive" && (
                            <span className={cn(dueState === "overdue" ? "text-rose-600 font-bold" : "")}>
                                下期預估：{bill.next_expected_date}
                            </span>
                        )}
                        {bill.end_date && (
                            <span className="text-indigo-600 font-bold">預計到期：{bill.end_date}</span>
                        )}
                        {bill.notes && <span className="text-gray-400">備註：{bill.notes}</span>}
                    </div>
                </div>

                <div className="flex items-center justify-between md:justify-end gap-4 shrink-0">
                    <div className="text-left md:text-right space-y-0.5">
                        <div className="text-base md:text-lg font-black text-gray-900 tabular-nums">
                            {fmtTwd(Number(bill.expected_amount || 0))}
                            <span className="text-[11px] font-bold text-gray-400 ml-1">
                                /{CADENCE_LABELS[bill.cadence].replace("每", "")}
                            </span>
                        </div>
                        <div className="text-xs font-bold text-indigo-600 tabular-nums">
                            月均 {fmtTwd(ytd.ytdMonthlyAvg)}/月
                            {bill.cadence !== "monthly" && ytd.ytdMonthlyAvg !== monthly && (
                                <span className="text-[10px] font-medium text-gray-400 ml-1">
                                    (期攤 {fmtTwd(monthly)})
                                </span>
                            )}
                        </div>
                        <div className="text-[11px] font-bold text-gray-500 tabular-nums">
                            {ytd.ytdYear} 累積 {fmtTwd(ytd.ytdTotal)}
                            {ytd.isActualYtd && ytd.ytdCount !== null && (
                                <span className="text-[10px] font-medium text-gray-400 ml-1">
                                    ({ytd.ytdCount} 筆實付)
                                </span>
                            )}
                        </div>
                    </div>

                    <div className="flex items-center gap-1.5">
                        {mode === "candidate" && (
                            <>
                                <button
                                    disabled={isBusy}
                                    onClick={() => handleStatusChange(bill.id, "confirmed")}
                                    className="inline-flex items-center gap-1 px-3 py-2 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-black transition-all disabled:opacity-50"
                                >
                                    <Check className="w-3.5 h-3.5" />
                                    確認納入
                                </button>
                                <button
                                    disabled={isBusy}
                                    onClick={() => openEdit(bill)}
                                    title="調整週期或金額"
                                    className="p-2 rounded-xl bg-gray-100 hover:bg-gray-200 text-gray-600 transition-all disabled:opacity-50"
                                >
                                    <Edit3 className="w-3.5 h-3.5" />
                                </button>
                                <button
                                    disabled={isBusy}
                                    onClick={() => handleStatusChange(bill.id, "dismissed")}
                                    title="忽略（非固定支出）"
                                    className="p-2 rounded-xl bg-gray-100 hover:bg-rose-100 hover:text-rose-600 text-gray-500 transition-all disabled:opacity-50"
                                >
                                    <X className="w-3.5 h-3.5" />
                                </button>
                            </>
                        )}

                        {mode === "active" && (
                            <>
                                <button
                                    disabled={isBusy}
                                    onClick={() => openEdit(bill)}
                                    title="編輯"
                                    className="p-2 rounded-xl bg-gray-100 hover:bg-indigo-100 hover:text-indigo-600 text-gray-600 transition-all disabled:opacity-50"
                                >
                                    <Edit3 className="w-3.5 h-3.5" />
                                </button>
                                <button
                                    disabled={isBusy}
                                    onClick={() => handleStatusChange(bill.id, "paused")}
                                    title="標記已停扣"
                                    className="p-2 rounded-xl bg-gray-100 hover:bg-amber-100 hover:text-amber-700 text-gray-600 transition-all disabled:opacity-50"
                                >
                                    <Pause className="w-3.5 h-3.5" />
                                </button>
                                <button
                                    disabled={isBusy}
                                    onClick={() => handleDelete(bill.id)}
                                    title="刪除"
                                    className="p-2 rounded-xl bg-gray-100 hover:bg-rose-100 hover:text-rose-600 text-gray-500 transition-all disabled:opacity-50"
                                >
                                    <Trash2 className="w-3.5 h-3.5" />
                                </button>
                            </>
                        )}

                        {mode === "inactive" && (
                            <>
                                <button
                                    disabled={isBusy}
                                    onClick={() => handleStatusChange(bill.id, "confirmed")}
                                    className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl bg-indigo-50 hover:bg-indigo-100 text-indigo-700 text-xs font-black transition-all disabled:opacity-50"
                                >
                                    <Play className="w-3 h-3" />
                                    恢復啟用
                                </button>
                                <button
                                    disabled={isBusy}
                                    onClick={() => handleDelete(bill.id)}
                                    title="刪除"
                                    className="p-2 rounded-xl bg-gray-100 hover:bg-rose-100 hover:text-rose-600 text-gray-500 transition-all disabled:opacity-50"
                                >
                                    <Trash2 className="w-3.5 h-3.5" />
                                </button>
                            </>
                        )}
                    </div>
                </div>
            </div>
        );
    };

    return (
        <div className="space-y-8">
            {/* Top Summary KPI Cards */}
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-5">
                <div className="bg-white rounded-3xl border border-gray-100 p-6 shadow-sm space-y-2">
                    <div className="flex items-center justify-between text-xs font-black text-gray-400 uppercase tracking-wider">
                        <span>常態生活固定（月均）</span>
                        <Repeat className="w-4 h-4 text-indigo-500" />
                    </div>
                    <div className="text-3xl font-black text-gray-900 tabular-nums">
                        {fmtTwd(summary.livingMonthlyAvg)}
                        <span className="text-xs font-bold text-gray-400 ml-1">/月</span>
                    </div>
                    <div className="text-xs font-black text-indigo-600 tabular-nums">
                        今年累積 {fmtTwd(summary.livingYtdTotal)}
                    </div>
                    <p className="text-[11px] font-medium text-gray-400">
                        含每月＋雙月水電＋季管理費＋年繳保費月均攤提
                    </p>
                </div>

                <div className="bg-white rounded-3xl border border-indigo-100 p-6 shadow-sm space-y-2">
                    <div className="flex items-center justify-between text-xs font-black text-indigo-500 uppercase tracking-wider">
                        <span>房屋／房貸專戶（月均）</span>
                        <Home className="w-4 h-4 text-indigo-600" />
                    </div>
                    <div className="text-3xl font-black text-indigo-700 tabular-nums">
                        {fmtTwd(summary.housingMonthlyAvg)}
                        <span className="text-xs font-bold text-indigo-400 ml-1">/月</span>
                    </div>
                    <div className="text-xs font-black text-indigo-600 tabular-nums">
                        今年累積 {fmtTwd(summary.housingYtdTotal)}
                    </div>
                    <p className="text-[11px] font-medium text-indigo-400">
                        獨立追蹤，不混入兩人日常消費平分結算
                    </p>
                </div>

                <div className="bg-white rounded-3xl border border-gray-100 p-6 shadow-sm space-y-2">
                    <div className="flex items-center justify-between text-xs font-black text-gray-400 uppercase tracking-wider">
                        <span>有期限分期（月均）</span>
                        <Layers className="w-4 h-4 text-purple-500" />
                    </div>
                    <div className="text-3xl font-black text-gray-900 tabular-nums">
                        {fmtTwd(summary.installmentMonthlyAvg)}
                        <span className="text-xs font-bold text-gray-400 ml-1">/月</span>
                    </div>
                    <div className="text-xs font-black text-purple-600 tabular-nums">
                        今年累積 {fmtTwd(summary.installmentYtdTotal)}
                    </div>
                    <p className="text-[11px] font-medium text-gray-400">
                        綜所稅或大額固定分期，到期後自動歸零
                    </p>
                </div>

                <div className="bg-white rounded-3xl border border-gray-100 p-6 shadow-sm flex flex-col justify-between gap-3">
                    <div className="space-y-1">
                        <div className="flex items-center justify-between text-xs font-black text-gray-400 uppercase tracking-wider">
                            <span>待確認 ／ 漏繳提醒</span>
                            <CalendarClock className="w-4 h-4 text-amber-500" />
                        </div>
                        <div className="flex items-baseline gap-3">
                            <span className="text-2xl font-black text-amber-600 tabular-nums">
                                {summary.candidateCount} 待審
                            </span>
                            <span className={cn(
                                "text-2xl font-black tabular-nums",
                                summary.overdueCount > 0 ? "text-rose-600" : "text-emerald-600"
                            )}>
                                {summary.overdueCount} 逾期
                            </span>
                        </div>
                    </div>
                    <button
                        onClick={openCreate}
                        className="inline-flex items-center justify-center gap-1.5 w-full py-2.5 rounded-2xl bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-black transition-all"
                    >
                        <Plus className="w-4 h-4" />
                        手動新增固定支出
                    </button>
                </div>
            </div>

            {/* Candidate Review Inbox */}
            {grouped.candidates.length > 0 && (
                <section className="bg-amber-50/50 border border-amber-200/80 rounded-3xl p-6 space-y-4">
                    <div className="flex items-center justify-between">
                        <div className="flex items-center gap-2">
                            <Sparkles className="w-5 h-5 text-amber-600" />
                            <h2 className="text-lg font-black text-amber-950">
                                系統偵測到的候選固定支出（{grouped.candidates.length} 筆待確認）
                            </h2>
                        </div>
                        <span className="text-xs font-bold text-amber-700">
                            按「確認納入」才會計入上方月攤提總額
                        </span>
                    </div>
                    <div className="space-y-3">
                        {grouped.candidates.map((b) => renderBillCard(b, "candidate"))}
                    </div>
                </section>
            )}

            {/* Housing / Mortgage Dedicated Section */}
            <section className="bg-indigo-50/40 border border-indigo-100 rounded-3xl p-6 space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                        <Home className="w-5 h-5 text-indigo-600" />
                        <h2 className="text-lg font-black text-indigo-950">
                            房屋／房貸專戶固定撥款
                        </h2>
                        <span className="px-2.5 py-0.5 rounded-full bg-indigo-100 text-indigo-700 text-[11px] font-black">
                            獨立統計・不影響日常平分
                        </span>
                    </div>
                    <div className="text-sm font-black text-indigo-700 tabular-nums">
                        合計 {fmtTwd(summary.housingMonthlyTotal)} / 月
                    </div>
                </div>
                {grouped.housingTransfers.length === 0 ? (
                    <p className="text-xs font-medium text-indigo-400">
                        尚未確認房屋／房貸專戶撥款項目（可在上方候選清單確認或手動新增）。
                    </p>
                ) : (
                    <div className="space-y-3">
                        {grouped.housingTransfers.map((b) => renderBillCard(b, "active"))}
                    </div>
                )}
            </section>

            {/* Living Fixed Bills Grouped by Cadence */}
            <section className="space-y-6">
                <div className="flex items-center justify-between">
                    <h2 className="text-lg font-black text-gray-900">常態生活固定支出（依頻率分組）</h2>
                    <span className="text-sm font-black text-gray-600 tabular-nums">
                        月攤提合計 {fmtTwd(summary.livingMonthlyTotal)} / 月
                    </span>
                </div>

                {CADENCE_ORDER.map((cadence) => {
                    const items = grouped.livingByCadence[cadence];
                    if (items.length === 0) return null;
                    const groupMonthly = items.reduce(
                        (acc, b) => acc + getMonthlyAmortizedAmount(Number(b.expected_amount || 0), b.cadence),
                        0
                    );
                    return (
                        <div key={cadence} className="bg-white/70 border border-gray-100 rounded-3xl p-5 md:p-6 space-y-3">
                            <div className="flex items-center justify-between">
                                <div className="flex items-center gap-2">
                                    <span className="px-3 py-1 rounded-xl bg-gray-900 text-white text-xs font-black">
                                        {CADENCE_LABELS[cadence]}
                                    </span>
                                    <span className="text-xs font-bold text-gray-400">{items.length} 項</span>
                                </div>
                                <span className="text-xs font-black text-indigo-600 tabular-nums">
                                    月攤提 {fmtTwd(groupMonthly)} / 月
                                </span>
                            </div>
                            <div className="space-y-2.5">
                                {items.map((b) => renderBillCard(b, "active"))}
                            </div>
                        </div>
                    );
                })}

                {summary.confirmedCount === 0 && grouped.candidates.length === 0 && (
                    <div className="bg-white rounded-3xl border border-dashed border-gray-200 p-10 text-center space-y-2">
                        <p className="text-sm font-black text-gray-700">尚無固定支出紀錄</p>
                        <p className="text-xs text-gray-400">
                            可執行 <code className="bg-gray-100 px-1.5 py-0.5 rounded">finance-ingest detect-recurring --scan-gmail-months 12</code> 自動偵測，或點上方「手動新增固定支出」。
                        </p>
                    </div>
                )}
            </section>

            {/* Fixed Installments */}
            {grouped.installments.length > 0 && (
                <section className="bg-purple-50/40 border border-purple-100 rounded-3xl p-6 space-y-4">
                    <div className="flex items-center justify-between">
                        <div className="flex items-center gap-2">
                            <Layers className="w-5 h-5 text-purple-600" />
                            <h2 className="text-lg font-black text-purple-950">有期限固定分期</h2>
                        </div>
                        <span className="text-sm font-black text-purple-700 tabular-nums">
                            {fmtTwd(summary.installmentMonthlyTotal)} / 月
                        </span>
                    </div>
                    <div className="space-y-3">
                        {grouped.installments.map((b) => renderBillCard(b, "active"))}
                    </div>
                </section>
            )}

            {/* Credit Card Multi-Tranche Funding & Account Transfers (Isolated from living spend) */}
            {grouped.cardFunding.length > 0 && (
                <section className="bg-sky-50/40 border border-sky-100 rounded-3xl p-6 space-y-4">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2">
                            <CreditCard className="w-5 h-5 text-sky-600" />
                            <h2 className="text-lg font-black text-sky-950">
                                卡費分筆繳納與帳戶調撥（按收款帳號月聚合）
                            </h2>
                            <span className="px-2.5 py-0.5 rounded-full bg-sky-100 text-sky-700 text-[11px] font-black">
                                獨立追蹤・不重複計入消費
                            </span>
                        </div>
                        <span className="text-sm font-black text-sky-700 tabular-nums">
                            參考月流量 {fmtTwd(summary.cardFundingMonthlyTotal)} / 月
                        </span>
                    </div>
                    <div className="space-y-3">
                        {grouped.cardFunding.map((b) => renderBillCard(b, "active"))}
                    </div>
                </section>
            )}

            {/* Collapsed Paused / Dismissed Section */}
            {grouped.inactive.length > 0 && (
                <section className="bg-gray-50 border border-gray-200/70 rounded-3xl p-5 space-y-3">
                    <button
                        onClick={() => setShowInactive((v) => !v)}
                        className="w-full flex items-center justify-between text-xs font-black text-gray-500 hover:text-gray-800"
                    >
                        <span>已停扣／已忽略項目（{grouped.inactive.length} 筆）</span>
                        {showInactive ? <ChevronUp className="w-4 h-4" /> : <ChevronDown className="w-4 h-4" />}
                    </button>
                    {showInactive && (
                        <div className="space-y-2.5 pt-2">
                            {grouped.inactive.map((b) => renderBillCard(b, "inactive"))}
                        </div>
                    )}
                </section>
            )}

            {/* Add / Edit Modal */}
            {showCreateModal && (
                <div className="fixed inset-0 z-50 bg-black/40 backdrop-blur-xs flex items-center justify-center p-4">
                    <div className="bg-white rounded-3xl shadow-2xl max-w-lg w-full p-6 md:p-8 space-y-5">
                        <div className="flex items-center justify-between">
                            <h3 className="text-xl font-black text-gray-900">
                                {editingBill ? "編輯固定支出" : "新增固定支出"}
                            </h3>
                            <button
                                onClick={() => setShowCreateModal(false)}
                                className="p-2 rounded-xl hover:bg-gray-100 text-gray-500"
                            >
                                <X className="w-5 h-5" />
                            </button>
                        </div>

                        {formError && (
                            <div className="p-3 rounded-xl bg-rose-50 border border-rose-200 text-xs font-bold text-rose-700">
                                {formError}
                            </div>
                        )}

                        <form onSubmit={handleSaveForm} className="space-y-4">
                            <div className="space-y-1">
                                <label className="text-xs font-black text-gray-600">帳單名稱</label>
                                <input
                                    type="text"
                                    required
                                    value={formState.name}
                                    onChange={(e) => setFormState((s) => ({ ...s, name: e.target.value }))}
                                    placeholder="例如：中信房貸撥款、台電電費、社區管理費"
                                    className="w-full px-4 py-2.5 rounded-xl border border-gray-200 text-sm font-bold focus:outline-none focus:ring-2 focus:ring-indigo-500"
                                />
                            </div>

                            <div className="grid grid-cols-3 gap-3">
                                <div className="space-y-1">
                                    <label className="text-xs font-black text-gray-600">付款人</label>
                                    <select
                                        value={formState.owner}
                                        onChange={(e) => setFormState((s) => ({ ...s, owner: e.target.value as "Kigo" | "PY" | "Both" }))}
                                        className="w-full px-3 py-2.5 rounded-xl border border-gray-200 text-sm font-bold"
                                    >
                                        <option value="Kigo">Kigo</option>
                                        <option value="PY">PY</option>
                                        <option value="Both">共同</option>
                                    </select>
                                </div>
                                <div className="space-y-1">
                                    <label className="text-xs font-black text-gray-600">歸屬區塊</label>
                                    <select
                                        value={formState.bill_group}
                                        onChange={(e) => setFormState((s) => ({ ...s, bill_group: e.target.value as RecurringBillGroup }))}
                                        className="w-full px-3 py-2.5 rounded-xl border border-gray-200 text-sm font-bold"
                                    >
                                        {(Object.keys(GROUP_LABELS) as RecurringBillGroup[]).map((g) => (
                                            <option key={g} value={g}>{GROUP_LABELS[g]}</option>
                                        ))}
                                    </select>
                                </div>
                                <div className="space-y-1">
                                    <label className="text-xs font-black text-gray-600">扣款頻率</label>
                                    <select
                                        value={formState.cadence}
                                        onChange={(e) => setFormState((s) => ({ ...s, cadence: e.target.value as RecurringCadence }))}
                                        className="w-full px-3 py-2.5 rounded-xl border border-gray-200 text-sm font-bold"
                                    >
                                        {CADENCE_ORDER.map((c) => (
                                            <option key={c} value={c}>{CADENCE_LABELS[c]}</option>
                                        ))}
                                    </select>
                                </div>
                            </div>

                            <div className="grid grid-cols-2 gap-3">
                                <div className="space-y-1">
                                    <label className="text-xs font-black text-gray-600">單期預估金額 (TWD)</label>
                                    <input
                                        type="number"
                                        min={0}
                                        step="1"
                                        required
                                        value={formState.expected_amount}
                                        onChange={(e) => setFormState((s) => ({ ...s, expected_amount: Number(e.target.value) }))}
                                        className="w-full px-4 py-2.5 rounded-xl border border-gray-200 text-sm font-bold"
                                    />
                                </div>
                                <div className="space-y-1">
                                    <label className="text-xs font-black text-gray-600">付款方式／銀行</label>
                                    <input
                                        type="text"
                                        value={formState.payment_method || ""}
                                        onChange={(e) => setFormState((s) => ({ ...s, payment_method: e.target.value }))}
                                        placeholder="例：永豐卡自扣／渣打轉帳"
                                        className="w-full px-4 py-2.5 rounded-xl border border-gray-200 text-sm font-bold"
                                    />
                                </div>
                            </div>

                            <div className="grid grid-cols-2 gap-3">
                                <div className="space-y-1">
                                    <label className="text-xs font-black text-gray-600">下期預估扣款日</label>
                                    <input
                                        type="date"
                                        value={formState.next_expected_date || ""}
                                        onChange={(e) => setFormState((s) => ({ ...s, next_expected_date: e.target.value }))}
                                        className="w-full px-3 py-2.5 rounded-xl border border-gray-200 text-sm font-bold"
                                    />
                                </div>
                                <div className="space-y-1">
                                    <label className="text-xs font-black text-gray-600">到期日（分期選填）</label>
                                    <input
                                        type="date"
                                        value={formState.end_date || ""}
                                        onChange={(e) => setFormState((s) => ({ ...s, end_date: e.target.value }))}
                                        className="w-full px-3 py-2.5 rounded-xl border border-gray-200 text-sm font-bold"
                                    />
                                </div>
                            </div>

                            <div className="space-y-1">
                                <label className="text-xs font-black text-gray-600">備註（選填）</label>
                                <input
                                    type="text"
                                    value={formState.notes || ""}
                                    onChange={(e) => setFormState((s) => ({ ...s, notes: e.target.value }))}
                                    placeholder="例：夏月較高、每年 8 月扣款"
                                    className="w-full px-4 py-2.5 rounded-xl border border-gray-200 text-sm font-bold"
                                />
                            </div>

                            <div className="flex justify-end gap-3 pt-2">
                                <button
                                    type="button"
                                    onClick={() => setShowCreateModal(false)}
                                    className="px-5 py-2.5 rounded-2xl bg-gray-100 hover:bg-gray-200 text-gray-700 text-xs font-black"
                                >
                                    取消
                                </button>
                                <button
                                    type="submit"
                                    disabled={busyId === "form"}
                                    className="px-6 py-2.5 rounded-2xl bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-black disabled:opacity-50"
                                >
                                    {busyId === "form" ? "儲存中..." : "儲存"}
                                </button>
                            </div>
                        </form>
                    </div>
                </div>
            )}
        </div>
    );
}
