"use client";

import React, { useState } from "react";
import { AlertTriangle, Bell, X } from "lucide-react";
import { cn } from "@/lib/utils";
import type { IngestionAnomaly, IngestionAnomalyStatus } from "@/types/expenses";

const STATUS_BADGE: Record<
    IngestionAnomalyStatus,
    { text: string; className: string }
> = {
    needs_password: {
        text: "密碼異常",
        className: "bg-rose-100 text-rose-700 border-rose-200",
    },
    checksum_mismatch: {
        text: "驗算異常",
        className: "bg-rose-100 text-rose-700 border-rose-200",
    },
    failed: {
        text: "解析失敗",
        className: "bg-rose-100 text-rose-700 border-rose-200",
    },
    notified_reminder: {
        text: "待處理提醒",
        className: "bg-amber-100 text-amber-800 border-amber-200",
    },
};

export function PipelineAnomalyBanner({
    anomalies,
}: {
    anomalies: IngestionAnomaly[];
}) {
    const [dismissed, setDismissed] = useState(false);

    if (dismissed || !anomalies || anomalies.length === 0) {
        return null;
    }

    const hasError = anomalies.some(
        (a) =>
            a.status === "needs_password" ||
            a.status === "checksum_mismatch" ||
            a.status === "failed"
    );

    return (
        <div
            role="status"
            aria-label="自動化記帳管線提醒"
            className={cn(
                "rounded-[2rem] border p-5 md:p-6 shadow-sm transition-all",
                hasError
                    ? "bg-rose-50/70 border-rose-200 text-rose-950"
                    : "bg-amber-50/70 border-amber-200 text-amber-950"
            )}
        >
            <div className="flex items-start justify-between gap-4">
                <div className="flex items-start gap-3.5 min-w-0 flex-1">
                    <div
                        className={cn(
                            "p-2.5 rounded-2xl flex-shrink-0 mt-0.5",
                            hasError
                                ? "bg-rose-100 text-rose-600"
                                : "bg-amber-100 text-amber-600"
                        )}
                    >
                        {hasError ? (
                            <AlertTriangle className="w-5 h-5" />
                        ) : (
                            <Bell className="w-5 h-5" />
                        )}
                    </div>
                    <div className="min-w-0 flex-1 space-y-2.5">
                        <div className="flex items-center gap-2 flex-wrap">
                            <h2 className="text-sm md:text-base font-black tracking-tight">
                                自動化記帳管線狀態提醒（{anomalies.length} 項）
                            </h2>
                            <span className="text-[10px] font-bold text-slate-500 uppercase tracking-widest">
                                Pipeline Notice
                            </span>
                        </div>

                        <ul className="space-y-2">
                            {anomalies.map((item) => {
                                const badge = STATUS_BADGE[item.status];
                                return (
                                    <li
                                        key={item.id}
                                        className="flex flex-col sm:flex-row sm:items-center justify-between gap-1.5 sm:gap-4 bg-white/80 border border-black/5 rounded-2xl px-3.5 py-2.5 text-xs"
                                    >
                                        <div className="flex items-center gap-2 flex-wrap min-w-0">
                                            <span
                                                className={cn(
                                                    "px-2 py-0.5 rounded-full text-[10px] font-black tracking-wide flex-shrink-0",
                                                    item.owner === "Kigo"
                                                        ? "bg-indigo-100 text-indigo-700"
                                                        : "bg-emerald-100 text-emerald-700"
                                                )}
                                            >
                                                {item.owner}
                                            </span>
                                            <span
                                                className={cn(
                                                    "px-2 py-0.5 rounded-full text-[10px] font-black border flex-shrink-0",
                                                    badge.className
                                                )}
                                            >
                                                {badge.text}
                                            </span>
                                            <span className="font-black text-slate-900">
                                                {item.label}
                                            </span>
                                            <span className="text-slate-600 font-medium">
                                                — {item.action_hint}
                                            </span>
                                        </div>
                                        {item.occurred_at && (
                                            <span className="text-[11px] font-bold text-slate-400 tabular-nums flex-shrink-0">
                                                {item.occurred_at}
                                            </span>
                                        )}
                                    </li>
                                );
                            })}
                        </ul>
                    </div>
                </div>

                <button
                    type="button"
                    onClick={() => setDismissed(true)}
                    aria-label="暫時關閉管線提醒"
                    title="本次工作階段暫時隱藏"
                    className="p-2 rounded-xl text-slate-400 hover:text-slate-700 hover:bg-white/70 transition-colors flex-shrink-0"
                >
                    <X className="w-4 h-4" />
                </button>
            </div>
        </div>
    );
}
