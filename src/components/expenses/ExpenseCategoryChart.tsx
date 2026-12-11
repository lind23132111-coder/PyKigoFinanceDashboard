"use client";

import React, { useMemo } from 'react';
import { PieChart, Pie, Cell, ResponsiveContainer, Legend, Tooltip } from 'recharts';
import {
    formatSignedTwd,
    partitionCategoryChartData
} from "@/lib/expense-helpers";

interface CategoryData {
    name: string;
    amount: number;
    color: string;
}

interface ExpenseCategoryChartProps {
    data: CategoryData[];
    loading?: boolean;
}

const CustomTooltip = ({ active, payload }: any) => {
    if (active && payload && payload.length) {
        return (
            <div className="bg-slate-900/90 backdrop-blur-xl border border-white/10 p-4 rounded-2xl shadow-2xl">
                <p className="text-[10px] font-black text-slate-400 tracking-widest uppercase mb-1">{payload[0].name}</p>
                <p className="text-xl font-black text-white">
                    {formatSignedTwd(payload[0].value)}
                </p>
                <div className="w-full bg-white/10 h-1 rounded-full mt-2 overflow-hidden">
                    <div
                        className="h-full bg-indigo-500 rounded-full"
                        style={{ width: `${(payload[0].payload.percent || 0) * 100}%` }}
                    />
                </div>
            </div>
        );
    }
    return null;
};

const CustomLegend = ({ payload }: any) => {
    const total = (payload || []).reduce((sum: number, entry: any) => sum + (Number(entry.payload?.amount) || 0), 0);

    return (
        <div className="grid grid-cols-2 gap-x-6 gap-y-3 mt-4">
            {(payload || []).map((entry: any, index: number) => {
                const percent = total > 0 ? ((Number(entry.payload?.amount) || 0) / total) * 100 : 0;
                return (
                    <div key={`item-${index}`} className="flex items-center gap-2 group cursor-pointer">
                        <div
                            className="w-2.5 h-2.5 rounded-full shadow-sm"
                            style={{ backgroundColor: entry.color }}
                        />
                        <div className="flex flex-col">
                            <span className="text-[10px] font-black text-slate-500 uppercase tracking-widest leading-none group-hover:text-slate-900 transition-colors">
                                {entry.value}
                            </span>
                            <span className="text-xs font-bold text-slate-400 mt-0.5">
                                {Math.round(percent)}%
                            </span>
                        </div>
                    </div>
                );
            })}
        </div>
    );
};

export function ExpenseCategoryChart({ data, loading }: ExpenseCategoryChartProps) {
    const partitioned = useMemo(() => partitionCategoryChartData(data), [data]);

    if (loading) {
        return (
            <div className="w-full h-full flex flex-col items-center justify-center animate-pulse">
                <div className="w-48 h-48 rounded-full border-8 border-gray-100 border-t-indigo-100" />
                <div className="mt-8 space-y-2 w-full max-w-[200px]">
                    <div className="h-3 bg-gray-100 rounded-full w-full" />
                    <div className="h-3 bg-gray-100 rounded-full w-2/3" />
                </div>
            </div>
        );
    }

    if (!partitioned.hasAnyData) {
        return (
            <div className="flex flex-col items-center justify-center h-[300px] border-2 border-dashed border-gray-100 rounded-[2rem] bg-gray-50/50">
                <div className="w-12 h-12 bg-gray-100 rounded-2xl flex items-center justify-center mb-4">
                    <div className="w-6 h-6 border-2 border-gray-300 border-dashed rounded-full" />
                </div>
                <p className="text-sm font-bold text-gray-400">目前無分類數據</p>
            </div>
        );
    }

    // All-negative / refund-only period: avoid empty Recharts Pie while still displaying net credit
    if (partitioned.pieData.length === 0) {
        return (
            <div className="flex flex-col items-center justify-center h-[300px] border-2 border-dashed border-emerald-100 rounded-[2rem] bg-emerald-50/40 px-6 text-center">
                <span className="text-[10px] font-black text-emerald-600 uppercase tracking-[0.2em] mb-2">本期淨折抵／刷退</span>
                <div className="text-3xl font-black text-emerald-700 tracking-tighter">
                    {formatSignedTwd(partitioned.netTotal)}
                </div>
                <p className="text-xs font-bold text-emerald-600/70 mt-2">
                    本期無正額支出分類，僅含刷退／回饋項目
                </p>
            </div>
        );
    }

    return (
        <div className="w-full h-full min-h-[350px] flex flex-col">
            <div className="flex-1 min-h-[250px] relative">
                <ResponsiveContainer width="100%" height="100%">
                    <PieChart>
                        <Pie
                            data={partitioned.pieData}
                            cx="50%"
                            cy="50%"
                            innerRadius={60}
                            outerRadius={85}
                            paddingAngle={5}
                            dataKey="amount"
                            stroke="none"
                        >
                            {partitioned.pieData.map((entry, index) => (
                                <Cell key={`cell-${index}`} fill={entry.color} />
                            ))}
                        </Pie>
                        <Tooltip content={<CustomTooltip />} />
                        <Legend content={<CustomLegend />} verticalAlign="bottom" />
                    </PieChart>
                </ResponsiveContainer>

                {/* Center Net Balance Label */}
                <div className="absolute top-1/2 left-1/2 -translate-x-1/2 -translate-y-1/2 mt-[-40px] text-center pointer-events-none">
                    <div className="text-[10px] font-black text-slate-400 tracking-[0.2em] uppercase mb-1">Total</div>
                    <div className="text-xl font-black text-slate-900 tracking-tighter">
                        {partitioned.netTotal.toLocaleString()}
                    </div>
                </div>
            </div>

            {partitioned.creditTotal < 0 && (
                <div className="text-center text-[11px] font-bold text-emerald-600 mt-1">
                    含刷退／回饋折抵 {formatSignedTwd(partitioned.creditTotal)}
                </div>
            )}
        </div>
    );
}
