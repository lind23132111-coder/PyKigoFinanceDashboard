"use server";

import { supabase } from "@/lib/supabase";
import { getSupabaseAdmin } from "@/lib/supabase-admin";
import { Expense, ExpenseCategory, IngestionAnomaly, Settlement } from "@/types/expenses";
import { toHalfWidth } from "@/lib/utils";
import {
    parseAndValidateExpenseAmount,
    computePercentChange,
    sanitizeIngestionAnomalies,
    sanitizeExpenseUpdatePayload,
} from "@/lib/expense-helpers";
import { tryAutoLearnFromConfirmedExpenses, getClassificationRules } from "@/app/actions/rules";
import { getRecurringBills } from "@/app/actions/recurring";
import { getGoals } from "@/app/actions/goals";

function isMissingV3ColumnError(error: any): boolean {
    const msg = String(error?.message || error?.details || "");
    return msg.includes("is_dismissed") || msg.includes("get_split_settlement_summary");
}

async function fetchAllRows<T>(
    buildQuery: (from: number, to: number) => PromiseLike<{ data: T[] | null; error: any }>
): Promise<{ data: T[]; error: any }> {
    const pageSize = 1000;
    const all: T[] = [];
    let offset = 0;

    while (true) {
        const { data, error } = await buildQuery(offset, offset + pageSize - 1);
        if (error) return { data: all, error };
        if (!data || data.length === 0) break;
        all.push(...data);
        if (data.length < pageSize) break;
        offset += pageSize;
    }

    return { data: all, error: null };
}

export async function getExpenses(filters?: {
    project_label?: string,
    goal_id?: string,
    is_reviewed?: boolean,
    startDate?: string,
    endDate?: string,
    sortBy?: string,
    sortOrder?: 'ascending' | 'descending',
    limit?: number,
    paid_for?: string
}, lang?: string) {
    if (process.env.NEXT_PUBLIC_DEMO_MODE === 'true') {
        const isEn = lang === 'en';
        const mockExpenses = [
            // Reviewed (Current Month - September 2026)
            { id: '1', date: '2026-09-05', amount: 1250, store_name: isEn ? 'Breeze Supermarket' : '微風超市', project_label: 'general', goal_id: null, paid_by: 'PY', paid_for: 'Both', is_reviewed: true, is_automated: true, category_id: 'cat1', categories: { name: isEn ? 'Food & Dining' : '餐飲食品', icon: 'utensils', color: '#ef4444' } },
            { id: '2', date: '2026-09-08', amount: 4500, store_name: isEn ? 'IKEA' : '宜家家居', project_label: 'general', goal_id: 'demo-goal-1', paid_by: 'Kigo', paid_for: 'Both', is_reviewed: true, is_automated: false, category_id: 'cat2', categories: { name: isEn ? 'Home & Living' : '居家生活', icon: 'home', color: '#3b82f6' } },
            { id: '3', date: '2026-09-12', amount: 320, store_name: '7-Eleven', project_label: 'general', goal_id: null, paid_by: 'PY', paid_for: 'PY', is_reviewed: true, is_automated: true, category_id: 'cat1', categories: { name: isEn ? 'Food & Dining' : '餐飲食品', icon: 'utensils', color: '#ef4444' } },
            { id: '4', date: '2026-09-15', amount: 12000, store_name: isEn ? 'Elisa Electronics' : '全國電子', project_label: 'general', goal_id: null, paid_by: 'PY', paid_for: 'Kigo', is_reviewed: true, is_automated: false, category_id: 'cat3', categories: { name: isEn ? 'Electronics' : '電子產品', icon: 'cpu', color: '#8b5cf6' } },
            { id: '10', date: '2026-09-16', amount: 850, store_name: isEn ? 'Starbucks (Confirmed)' : '星巴克 (已確認)', project_label: 'general', goal_id: null, paid_by: 'PY', paid_for: 'Both', is_reviewed: true, is_automated: true, category_id: 'cat1', categories: { name: isEn ? 'Food & Dining' : '餐飲食品', icon: 'utensils', color: '#ef4444' } },

            // Unreviewed (AI Inbox / Smart Input)
            { id: '5', date: '2026-09-16', amount: 500, store_name: 'Starbucks', project_label: 'general', goal_id: null, paid_by: 'Kigo', paid_for: 'Both', is_reviewed: false, is_automated: true, category_id: 'cat1', categories: { name: isEn ? 'Food & Dining' : '餐飲食品', icon: 'utensils', color: '#ef4444' } },
            { id: '8', date: '2026-09-16', amount: 1580, store_name: 'Watsons', project_label: 'general', goal_id: null, paid_by: 'PY', paid_for: 'Both', is_reviewed: false, is_automated: true, category_id: 'cat4', categories: { name: isEn ? 'Personal Care' : '個人護理', icon: 'heart', color: '#ec4899' } },
            { id: '9', date: '2026-09-17', amount: 890, store_name: 'Uber Eats', project_label: 'general', goal_id: null, paid_by: 'PY', paid_for: 'Both', is_reviewed: false, is_automated: true, is_duplicate: true, category_id: 'cat1', categories: { name: isEn ? 'Food & Dining' : '餐飲食品', icon: 'utensils', color: '#ef4444' } },

            // Past Month (August 2026) - Home Renovation Goal
            { id: '6', date: '2026-08-15', amount: 8500, store_name: isEn ? 'B&Q Home' : '特力屋', project_label: 'general', goal_id: 'demo-goal-1', paid_by: 'PY', paid_for: 'Both', is_reviewed: true, is_automated: false, category_id: 'cat2', categories: { name: isEn ? 'Home & Living' : '居家生活', icon: 'home', color: '#3b82f6' } },
            { id: '7', date: '2026-08-20', amount: 1500, store_name: 'MUJI', project_label: 'general', goal_id: 'demo-goal-1', paid_by: 'Kigo', paid_for: 'PY', is_reviewed: true, is_automated: true, category_id: 'cat1', categories: { name: isEn ? 'Food & Dining' : '餐飲食品', icon: 'utensils', color: '#ef4444' } },

            // Past Month (July 2026)
            { id: 'jan1', date: '2026-07-10', amount: 3500, store_name: isEn ? 'Sushiro' : '壽司郎', project_label: 'general', goal_id: null, paid_by: 'PY', paid_for: 'Both', is_reviewed: true, is_automated: false, category_id: 'cat1', categories: { name: isEn ? 'Food & Dining' : '餐飲食品', icon: 'utensils', color: '#ef4444' } },
            { id: 'jan2', date: '2026-07-25', amount: 48000, store_name: isEn ? 'EVA Airways' : '長榮航空', project_label: 'general', goal_id: null, paid_by: 'Kigo', paid_for: 'Both', is_reviewed: true, is_automated: false, category_id: 'cat5', categories: { name: isEn ? 'Travel & Transport' : '交通旅遊', icon: 'plane', color: '#10b981' } }
        ];

        let filtered = [...mockExpenses];

        // Filter by review status
        if (filters?.is_reviewed !== undefined) {
            filtered = filtered.filter(e => e.is_reviewed === filters.is_reviewed);
        }

        // Filter by project
        if (filters?.project_label) {
            filtered = filtered.filter(e => e.project_label === filters.project_label);
        }

        // Filter by goal
        if (filters?.goal_id) {
            filtered = filtered.filter(e => e.goal_id === filters.goal_id);
        }

        // Filter by date range
        if (filters?.startDate) {
            filtered = filtered.filter(e => e.date >= filters.startDate!);
        }
        if (filters?.endDate) {
            filtered = filtered.filter(e => e.date <= filters.endDate!);
        }
        if (filters?.paid_for && filters.paid_for !== 'Both') {
            filtered = filtered.filter(e => e.paid_for === filters.paid_for);
        }

        // Apply sorting
        const sortBy = filters?.sortBy || 'date';
        const sortOrder = filters?.sortOrder || 'descending';

        filtered.sort((a: any, b: any) => {
            const valA = a[sortBy];
            const valB = b[sortBy];
            if (valA < valB) return sortOrder === 'ascending' ? -1 : 1;
            if (valA > valB) return sortOrder === 'ascending' ? 1 : -1;
            return 0;
        });

        // Apply limit
        if (filters?.limit) {
            filtered = filtered.slice(0, filters.limit);
        }

        return filtered as any[];
    }

    const runQuery = (includeDismissedFilter: boolean) => {
        let query = supabase
            .from('expenses')
            .select('*, categories:expense_categories(*)');

        if (includeDismissedFilter) {
            query = query.eq('is_dismissed', false);
        }
        if (filters?.startDate) {
            query = query.gte('date', filters.startDate);
        }
        if (filters?.endDate) {
            query = query.lte('date', filters.endDate);
        }

        if (filters?.project_label && filters.project_label !== 'all') {
            query = query.eq('project_label', filters.project_label);
        }
        if (filters?.goal_id) {
            query = query.eq('goal_id', filters.goal_id);
        }
        if (filters?.paid_for && filters.paid_for !== 'Both') {
            query = query.eq('paid_for', filters.paid_for);
        }
        if (filters?.is_reviewed !== undefined) {
            query = query.eq('is_reviewed', filters.is_reviewed);
        }

        const sortBy = filters?.sortBy || 'date';
        const sortOrder = filters?.sortOrder || 'descending';
        query = query.order(sortBy, { ascending: sortOrder === 'ascending' });

        if (filters?.limit) {
            query = query.limit(filters.limit);
        }
        return query;
    };

    let { data, error } = await runQuery(true);
    if (error && isMissingV3ColumnError(error)) {
        ({ data, error } = await runQuery(false));
    }
    if (error) throw error;
    return data as Expense[];
}

export async function getCategories(lang?: string) {
    if (process.env.NEXT_PUBLIC_DEMO_MODE === 'true') {
        const isEn = lang === 'en';
        return [
            { id: 'cat1', name: isEn ? 'Food & Dining' : '餐飲食品', icon: 'utensils', color: '#ef4444' },
            { id: 'cat2', name: isEn ? 'Home & Living' : '居家生活', icon: 'home', color: '#3b82f6' },
            { id: 'cat3', name: isEn ? 'Electronics' : '電子產品', icon: 'cpu', color: '#8b5cf6' },
            { id: 'cat4', name: isEn ? 'Transportation' : '交通運輸', icon: 'car', color: '#10b981' }
        ] as ExpenseCategory[];
    }
    const { data, error } = await supabase.from('expense_categories').select('*').order('name');
    if (error) throw error;
    return data as ExpenseCategory[];
}

export async function createCategory(name: string, icon: string = 'tag', color: string = '#6b7280') {
    const { data, error } = await supabase.from('expense_categories').insert({ name, icon, color }).select().single();
    if (error) throw error;
    return data as ExpenseCategory;
}

export async function deleteCategory(id: string) {
    const { error } = await supabase.from('expense_categories').delete().eq('id', id);
    if (error) throw error;
}

export async function updateCategory(id: string, updates: Partial<ExpenseCategory>) {
    const { data, error } = await supabase.from('expense_categories').update(updates).eq('id', id).select().single();
    if (error) throw error;
    return data as ExpenseCategory;
}

export async function mergeCategories(sourceId: string, targetId: string) {
    // 1. Update all expenses from source to target
    const { error: updateError } = await supabase
        .from('expenses')
        .update({ category_id: targetId })
        .eq('category_id', sourceId);
    if (updateError) throw updateError;

    // 2. Delete the source category
    const { error: deleteError } = await supabase
        .from('expense_categories')
        .delete()
        .eq('id', sourceId);
    if (deleteError) throw deleteError;
}

export async function createExpense(expense: Partial<Expense>) {
    // Allow negative refunds/cashbacks, reject 0 or NaN
    const amount = parseAndValidateExpenseAmount(expense.amount);

    // Sanitize UUIDs: convert empty strings to null
    const sanitizedExpense = {
        ...expense,
        amount,
        goal_id: expense.goal_id === '' ? null : expense.goal_id,
        category_id: expense.category_id === '' ? null : expense.category_id
    };

    const { data, error } = await supabase.from('expenses').insert(sanitizedExpense).select().single();
    if (error) throw error;
    return data as Expense;
}

export async function updateExpense(id: string, updates: Partial<Expense>) {
    const sanitizedUpdates = sanitizeExpenseUpdatePayload(updates);

    const { data, error } = await supabase.from('expenses').update(sanitizedUpdates).eq('id', id).select().single();
    if (error) throw error;
    const saved = data as Expense;
    if (sanitizedUpdates.is_reviewed === true) {
        await tryAutoLearnFromConfirmedExpenses([saved]);
    }
    return saved;
}

export async function deleteExpense(id: string) {
    // Soft-dismiss automated records to preserve idempotency with ingestion_sources
    const { data: existing } = await supabase
        .from('expenses')
        .select('is_automated')
        .eq('id', id)
        .maybeSingle();

    if (existing?.is_automated) {
        const { error: dismissError } = await supabase
            .from('expenses')
            .update({ is_dismissed: true, is_reviewed: false })
            .eq('id', id);
        if (!dismissError) return;
        if (!isMissingV3ColumnError(dismissError)) throw dismissError;
    }

    const { error } = await supabase.from('expenses').delete().eq('id', id);
    if (error) throw error;
}

export async function deleteExpenses(ids: string[]) {
    if (ids.length === 0) return;
    const { data: rows } = await supabase
        .from('expenses')
        .select('id, is_automated')
        .in('id', ids);

    const autoIds = (rows || []).filter(r => r.is_automated).map(r => r.id);
    const manualIds = (rows || []).filter(r => !r.is_automated).map(r => r.id);

    if (autoIds.length > 0) {
        const { error: dismissError } = await supabase
            .from('expenses')
            .update({ is_dismissed: true, is_reviewed: false })
            .in('id', autoIds);
        if (dismissError) {
            if (isMissingV3ColumnError(dismissError)) {
                manualIds.push(...autoIds);
            } else {
                throw dismissError;
            }
        }
    }

    if (manualIds.length > 0) {
        const { error } = await supabase.from('expenses').delete().in('id', manualIds);
        if (error) throw error;
    }
}

export async function cleanUnreviewedExpenses() {
    // Soft-dismiss automated unreviewed items; hard-delete manual unreviewed items
    const { error: dismissError } = await supabase
        .from('expenses')
        .update({ is_dismissed: true })
        .eq('is_reviewed', false)
        .eq('is_automated', true);

    if (dismissError && !isMissingV3ColumnError(dismissError)) {
        throw dismissError;
    }

    const deleteQuery = dismissError
        ? supabase.from('expenses').delete().eq('is_reviewed', false)
        : supabase.from('expenses').delete().eq('is_reviewed', false).eq('is_automated', false);

    const { error } = await deleteQuery;
    if (error) throw error;
}

export async function confirmExpenses(ids: string[], commonUpdates: Partial<Expense>) {
    const sanitizedCommon = sanitizeExpenseUpdatePayload({ ...commonUpdates, is_reviewed: true });
    const { data, error } = await supabase
        .from('expenses')
        .update(sanitizedCommon)
        .in('id', ids)
        .select();
    if (error) throw error;
    const saved = data as Expense[];
    await tryAutoLearnFromConfirmedExpenses(saved);
    return saved;
}

export async function batchConfirmExpenses(ids: string[]) {
    return confirmExpenses(ids, {});
}


export async function confirmExpensesBulk(items: { id: string, updates: Partial<Expense> }[]) {
    if (process.env.NEXT_PUBLIC_DEMO_MODE === 'true') return [];

    // Sanitize all updates upfront so invalid amounts or empty UUID strings fail cleanly
    const sanitizedItems = items.map((item) => ({
        id: item.id,
        updates: sanitizeExpenseUpdatePayload({ ...item.updates, is_reviewed: true }),
    }));

    // Supabase doesn't have a built-in multiple individual-updates-in-one-query without upserting full rows
    // Since these are already in DB, we'll use concurrent updates for smaller batches
    const results = await Promise.all(sanitizedItems.map(async (item) => {
        const { data, error } = await supabase
            .from('expenses')
            .update(item.updates)
            .eq('id', item.id)
            .select()
            .single();
        if (error) throw error;
        return data;
    }));
    await tryAutoLearnFromConfirmedExpenses(results as Expense[]);
    return results;
}

export async function getIngestionAnomalies(): Promise<IngestionAnomaly[]> {
    const admin = getSupabaseAdmin();
    if (!admin) return [];

    try {
        const now = Date.now();
        const thirtyDaysAgoIso = new Date(now - 30 * 24 * 60 * 60 * 1000).toISOString();
        const fortyFiveDaysAgoIso = new Date(now - 45 * 24 * 60 * 60 * 1000).toISOString();

        const [anomaliesRes, localDocsRes] = await Promise.all([
            admin
                .from('ingestion_sources')
                .select('id, owner, parser_id, channel, status, source_date, processed_at')
                .in('status', ['needs_password', 'checksum_mismatch', 'failed', 'notified_reminder'])
                .gte('processed_at', thirtyDaysAgoIso)
                .order('processed_at', { ascending: false })
                .limit(20),
            admin
                .from('ingestion_sources')
                .select('owner, processed_at')
                .eq('channel', 'local_folder')
                .eq('parser_id', 'fubon_cc_local')
                .eq('status', 'processed')
                .gte('processed_at', fortyFiveDaysAgoIso),
        ]);

        if (anomaliesRes.error) {
            console.warn('getIngestionAnomalies skipped due to query error:', anomaliesRes.error.message);
            return [];
        }

        const localDocs = localDocsRes.error ? [] : localDocsRes.data;
        return sanitizeIngestionAnomalies(anomaliesRes.data, localDocs);
    } catch (err) {
        console.warn('getIngestionAnomalies failed gracefully:', err);
        return [];
    }
}

/**
 * 分帳結算計算 (PY 視視角)
 * Balance = (PY_Credit - PY_Debit) - (Existing Settlements)
 */
export async function getSplitSettlement(project_label?: string, goal_id?: string, startDate?: string, endDate?: string, lang?: string) {
    if (process.env.NEXT_PUBLIC_DEMO_MODE === 'true') {
        const isEn = lang === 'en';
        const mockExpenses = [
            { id: '1', date: '2026-03-05', amount: 1250, store_name: '微風超市', project_label: '一般帳務', paid_by: 'PY', paid_for: 'Both', is_reviewed: true },
            { id: '2', date: '2026-03-06', amount: 4500, store_name: '宜家家居', project_label: '新家裝修', paid_by: 'Kigo', paid_for: 'Both', is_reviewed: true },
            { id: '3', date: '2026-03-08', amount: 320, store_name: '7-11', project_label: '一般帳務', paid_by: 'PY', paid_for: 'PY', is_reviewed: true },
            { id: '4', date: '2026-03-09', amount: 12000, store_name: '全國電子', project_label: '一般帳務', paid_by: 'PY', paid_for: 'Kigo', is_reviewed: true },
            { id: '5', date: '2026-03-10', amount: 500, store_name: '星巴克', project_label: '一般帳務', paid_by: 'Kigo', paid_for: 'Both', is_reviewed: true },
            { id: '6', date: '2026-02-15', amount: 8500, store_name: '特力屋', project_label: '新家裝修', paid_by: 'PY', paid_for: 'Both', is_reviewed: true },
            { id: '7', date: '2026-02-20', amount: 1500, store_name: '無印良品', project_label: '新家裝修', paid_by: 'Kigo', paid_for: 'PY', is_reviewed: true }
        ];

        let filtered = mockExpenses;
        if (startDate) filtered = filtered.filter(e => e.date >= startDate);
        if (endDate) filtered = filtered.filter(e => e.date <= endDate);
        if (project_label && project_label !== 'all') filtered = filtered.filter(e => e.project_label === project_label);

        let tpC_total = 0, tpD_total = 0;

        (mockExpenses as any[]).forEach(exp => {
            if (!exp.is_reviewed) return;

            const amount = Number(exp.amount);
            const pBy = String(exp.paid_by).toUpperCase();
            const pFor = String(exp.paid_for).toUpperCase();

            if (pBy === 'PY') {
                if (pFor === 'KIGO') tpC_total += amount;
                else if (pFor === 'BOTH') tpC_total += amount * 0.5;
            } else if (pBy === 'KIGO') {
                if (pFor === 'PY') tpD_total += amount;
                else if (pFor === 'BOTH') tpD_total += amount * 0.5;
            }
        });

        const currentBalance = tpC_total - tpD_total;
        const summaryText = isEn
            ? (currentBalance > 0 ? "Kigo owes PY" : currentBalance < 0 ? "PY owes Kigo" : "Balanced (No Debt)")
            : (currentBalance > 0 ? "Kigo 應給付 PY" : currentBalance < 0 ? "PY 應給付 Kigo" : "雙方互不相欠");

        return {
            py_credit: tpC_total,
            py_debit: tpD_total,
            net_balance: currentBalance,
            base_balance: currentBalance,
            settled_total: 0,
            summary: summaryText,
            balance_status: isEn ? (currentBalance === 0 ? "Settled" : "Pending") : (currentBalance === 0 ? "已結清" : "待結算"),
            abs_balance: Math.abs(currentBalance)
        };
    }

    // 1. Prefer DB-side aggregation RPC (eliminates PostgREST 1,000-row silent truncation)
    const rpcRes = await supabase.rpc('get_split_settlement_summary', {
        p_project_label: project_label && project_label !== 'all' ? project_label : null,
        p_goal_id: goal_id || null
    });

    if (!rpcRes.error && Array.isArray(rpcRes.data) && rpcRes.data.length > 0) {
        const row = rpcRes.data[0];
        const totalPYCredit_AllTime = Number(row.py_credit) || 0;
        const totalPYDebit_AllTime = Number(row.py_debit) || 0;
        const settledAmountByPY = Number(row.settled_by_py) || 0;
        const settledAmountByKigo = Number(row.settled_by_kigo) || 0;

        const baseBalance = totalPYCredit_AllTime - totalPYDebit_AllTime;
        const currentBalance = baseBalance + settledAmountByPY - settledAmountByKigo;

        return {
            py_credit: totalPYCredit_AllTime,
            py_debit: totalPYDebit_AllTime,
            net_balance: currentBalance,
            base_balance: baseBalance,
            settled_total: settledAmountByPY + settledAmountByKigo,
            summary: currentBalance > 0 ? "Kigo 應給付 PY" : currentBalance < 0 ? "PY 應給付 Kigo" : "雙方互不相欠",
            abs_balance: Math.abs(currentBalance)
        };
    }

    // Fallback (if V3 RPC not applied yet): paginated fetch to still prevent 1,000-row truncation
    const fetchExpensesPaginated = (includeDismissed: boolean) =>
        fetchAllRows<{ amount: number; paid_by: string; paid_for: string }>((from, to) => {
            let q = supabase
                .from('expenses')
                .select('amount, paid_by, paid_for')
                .eq('is_reviewed', true);
            if (includeDismissed) q = q.eq('is_dismissed', false);
            return q.range(from, to);
        });

    let expRes = await fetchExpensesPaginated(true);
    if (expRes.error && isMissingV3ColumnError(expRes.error)) {
        expRes = await fetchExpensesPaginated(false);
    }

    const setlRes = await fetchAllRows<{ amount: number; payer: string; payee: string }>((from, to) => {
        let q = supabase.from('settlements').select('amount, payer, payee');
        if (project_label && project_label !== 'all') q = q.eq('project_label', project_label);
        if (goal_id) q = q.eq('goal_id', goal_id);
        return q.range(from, to);
    });

    const allExpData = expRes.data || [];
    const pastSetl = setlRes.data || [];

    if (expRes.error) throw expRes.error;
    if (setlRes.error) throw setlRes.error;

    let totalPYCredit_AllTime = 0;
    let totalPYDebit_AllTime = 0;

    allExpData.forEach((exp: any) => {
        const amount = Number(exp.amount);
        const pBy = String(exp.paid_by).toUpperCase();
        const pFor = String(exp.paid_for).toUpperCase();

        if (pBy === 'PY') {
            if (pFor === 'KIGO') totalPYCredit_AllTime += amount;
            else if (pFor === 'BOTH') totalPYCredit_AllTime += amount * 0.5;
        } else if (pBy === 'KIGO') {
            if (pFor === 'PY') totalPYDebit_AllTime += amount;
            else if (pFor === 'BOTH') totalPYDebit_AllTime += amount * 0.5;
        }
    });

    let settledAmountByPY = 0;
    let settledAmountByKigo = 0;

    (pastSetl as any[])?.forEach((s: any) => {
        const payer = String(s.payer).toUpperCase();
        if (payer === 'PY') settledAmountByPY += Number(s.amount);
        if (payer === 'KIGO') settledAmountByKigo += Number(s.amount);
    });

    // 3. Card stats should be ALL-TIME and ONLY include reviewed items
    const baseBalance = totalPYCredit_AllTime - totalPYDebit_AllTime;
    const currentBalance = baseBalance + settledAmountByPY - settledAmountByKigo;

    return {
        py_credit: totalPYCredit_AllTime,
        py_debit: totalPYDebit_AllTime,
        net_balance: currentBalance,
        base_balance: baseBalance,
        settled_total: settledAmountByPY + settledAmountByKigo,
        summary: currentBalance > 0 ? "Kigo 應給付 PY" : currentBalance < 0 ? "PY 應給付 Kigo" : "雙方互不相欠",
        abs_balance: Math.abs(currentBalance)
    };
}

export async function getExpensesSummary(filters?: {
    project_label?: string,
    goal_id?: string,
    is_reviewed?: boolean,
    startDate?: string,
    endDate?: string
}) {
    if (process.env.NEXT_PUBLIC_DEMO_MODE === 'true') {
        return { total: 15600, categoryBreakdown: {} };
    }

    const runSummary = (includeDismissed: boolean) => {
        let query = supabase.from('expenses').select('amount, category_id, is_automated').eq('is_reviewed', true);
        if (includeDismissed) query = query.eq('is_dismissed', false);
        if (filters?.startDate) query = query.gte('date', filters.startDate);
        if (filters?.endDate) query = query.lte('date', filters.endDate);
        if (filters?.project_label && filters.project_label !== 'all') query = query.eq('project_label', filters.project_label);
        if (filters?.goal_id) query = query.eq('goal_id', filters.goal_id);
        return query;
    };

    let { data, error } = await runSummary(true);
    if (error && isMissingV3ColumnError(error)) {
        ({ data, error } = await runSummary(false));
    }
    if (error) throw error;

    const breakdown: Record<string, number> = {};
    let total = 0;
    let count = 0;
    let automatedCount = 0;

    (data || []).forEach(e => {
        const amt = Number(e.amount);
        total += amt;
        count++;
        if (e.is_automated) automatedCount++;
        if (e.category_id) {
            breakdown[e.category_id] = (breakdown[e.category_id] || 0) + amt;
        }
    });

    return { total, count, automatedCount, categoryBreakdown: breakdown };
}

export async function getSettlementHistory(project_label?: string, goal_id?: string) {
    if (process.env.NEXT_PUBLIC_DEMO_MODE === 'true') {
        return [
            { id: 's1', settlement_date: '2026-02-28', amount: 2500, payer: 'Kigo', payee: 'PY', project_label: '一般帳務', notes: '2月生活費結清', created_at: new Date().toISOString() }
        ] as Settlement[];
    }
    let query = supabase.from('settlements').select('*').order('settlement_date', { ascending: false });
    if (project_label && project_label !== 'all') query = query.eq('project_label', project_label);
    if (goal_id) query = query.eq('goal_id', goal_id);

    const { data, error } = await query;
    if (error) throw error;
    return data as Settlement[];
}

export async function getSettlementStatus(project_label?: string, goal_id?: string) {
    const [current, history] = await Promise.all([
        getSplitSettlement(project_label, goal_id),
        getSettlementHistory(project_label, goal_id)
    ]);
    return { current, history };
}


export async function createSettlement(settlement: Partial<Settlement>) {
    const { data, error } = await supabase.from('settlements').insert(settlement).select().single();
    if (error) throw error;
    return data as Settlement;
}

export async function updateSettlement(id: string, updates: Partial<Settlement>) {
    const { data, error } = await supabase.from('settlements').update(updates).eq('id', id).select().single();
    if (error) throw error;
    return data as Settlement;
}

export async function deleteSettlement(id: string) {
    const { error } = await supabase.from('settlements').delete().eq('id', id);
    if (error) throw error;
}

export async function createExpenses(expenses: Partial<Expense>[]) {
    // Sanitize all items — preserve negative signs for refunds/cashbacks, reject 0
    const sanitized = expenses.map(exp => ({
        ...exp,
        amount: parseAndValidateExpenseAmount(exp.amount),
        goal_id: exp.goal_id === '' ? null : exp.goal_id,
        category_id: exp.category_id === '' ? null : exp.category_id,
        is_duplicate: !!exp.is_duplicate,
        metadata: {
            ...(exp.metadata || {}),
            import_info: "AI_BULK_IMPORT"
        }
    }));

    const { data, error } = await supabase.from('expenses').insert(sanitized).select();
    if (error) throw error;
    return data as Expense[];
}

import { GoogleGenerativeAI } from "@google/generative-ai";

/**
 * AI Data Import & Deduplication
 * Uses Gemini to parse text/content and check against existing expenses
 */
export async function processAIImport(content: string, type: 'text' | 'csv' | 'carrier') {
    if (process.env.NEXT_PUBLIC_DEMO_MODE === 'true') {
        return [
            { store_name: '星巴克', amount: 165, date: new Date().toISOString().split('T')[0], category_name: '餐飲美食', category_id: 'cat1', is_duplicate: false },
            { store_name: '7-11', amount: 85, date: new Date().toISOString().split('T')[0], category_name: '餐飲美食', category_id: 'cat1', is_duplicate: true }
        ];
    }
    // 1. Get existing expenses for deduplication check (recent 45 days is enough)
    const fortyFiveDaysAgo = new Date();
    fortyFiveDaysAgo.setDate(fortyFiveDaysAgo.getDate() - 45);

    const fetchRecentForDedup = async () => {
        let res = await supabase
            .from('expenses')
            .select('id, amount, date, store_name')
            .eq('is_dismissed', false)
            .gte('date', fortyFiveDaysAgo.toISOString().split('T')[0]);
        if (res.error && isMissingV3ColumnError(res.error)) {
            res = await supabase
                .from('expenses')
                .select('id, amount, date, store_name')
                .gte('date', fortyFiveDaysAgo.toISOString().split('T')[0]);
        }
        return res;
    };

    const [{ data: existingExpenses }, { data: categories }] = await Promise.all([
        fetchRecentForDedup(),
        supabase
            .from('expense_categories')
            .select('id, name')
    ]);

    const apiKey = process.env.GEMINI_API_KEY;
    if (!apiKey) throw new Error("GEMINI_API_KEY not found");

    const genAI = new GoogleGenerativeAI(apiKey);
    const model = genAI.getGenerativeModel({ model: "gemini-2.0-flash-lite" });

    // Internal Helper: Process raw items (from AI or Regex) into finalized expense objects
    const finalizeItems = (rawItems: any[]) => {
        const recentHistory = existingExpenses || [];
        return rawItems
            .map((item: any) => {
                const rawAmount = typeof item.amount === 'string'
                    ? Number(item.amount.replace(/,/g, '').trim())
                    : Number(item.amount);
                if (!Number.isFinite(rawAmount) || rawAmount === 0) return null;
                const amount = rawAmount;
                const itemDate = item.date || new Date().toISOString().split('T')[0];
                const cleanName = toHalfWidth((item.store_name || '未知商店').trim());

                // Find matching category
                const matchedCategory = categories?.find(c =>
                    c.name === item.category_hint ||
                    cleanName.includes(c.name)
                );

                // Deduplication Logic (same sign + same amount)
                const duplicate = recentHistory.find(prev => {
                    const sameAmount = Math.abs(prev.amount - amount) < 1 && Math.sign(prev.amount) === Math.sign(amount);
                    const sameDate = prev.date === itemDate;
                    const prevName = (prev.store_name || "").toLowerCase();
                    const currName = cleanName.toLowerCase();
                    const similarName = prevName.includes(currName) || currName.includes(prevName);
                    const nearDate = Math.abs(new Date(prev.date).getTime() - new Date(itemDate).getTime()) <= 86400000;

                    return sameAmount && (sameDate || (similarName && nearDate));
                });

                return {
                    store_name: duplicate?.store_name || cleanName,
                    amount,
                    date: itemDate,
                    category_id: matchedCategory?.id || null,
                    is_duplicate: !!duplicate,
                    metadata: {
                        original_text: content.substring(0, 200),
                        is_duplicate_logic: !!duplicate,
                        duplicate_of_id: duplicate?.id || null,
                        ai_suggested_category: item.category_hint,
                        import_method: item.import_method || "AI"
                    }
                };
            })
            .filter((item): item is NonNullable<typeof item> => item !== null);
    };

    // Fallback Regex Parser for multiple bank formats
    const regexFallback = (text: string) => {
        const items: any[] = [];
        const lines = text.split('\n');

        // Format 1: SMS/Notification (Date \n Name \n Amount TWD)
        const smsRegex = /(\d{4}\/\d{2}\/\d{2})\n([^\n]+)\n([\d,]+)\s+TWD/g;
        let smsMatch;
        while ((smsMatch = smsRegex.exec(text)) !== null) {
            items.push({
                date: smsMatch[1].replace(/\//g, '-'),
                store_name: smsMatch[2].trim(),
                amount: smsMatch[3].replace(/,/g, ''),
                category_hint: '未分類',
                import_method: "REGEX_SMS"
            });
        }

        // Format 2: Web Table (Date Time | Abstract | Expense | Income | Balance | Detail | Ticket)
        // Check lines like: 2026/03/10 12:05    網頁         57,300.00                      324,070.00             電器尾款    0000000
        lines.forEach(line => {
            // Regex to identify Date, skip Time and Abstract, capture Expense (if exists), then skip Balance, capture Detail
            // Pattern: Date | Time | Abstract | (Amount) | (Empty/Income) | Balance | Detail | Ticket
            const tableMatch = line.match(/(\d{4}\/\d{2}\/\d{2})\s+\d{2}:\d{2}\s+(?:[^\s]+\s+)?([\d,]+\.\d{2})\s+(?:[\d,.]*\s+){1,2}([^\s]+)\s+\d{7}/);

            if (tableMatch) {
                const amountStr = tableMatch[2].replace(/,/g, '');
                const amount = parseFloat(amountStr);

                // We verify if this amount corresponds to Expense column by looking at the line structure
                // In the user's format, Expense is the first amount column after Abstract.
                // However, income lines have only one amount column which is shifted.
                // Simple heuristic: if it has an amount in that specific capturing group, we treat it as expense.
                if (amount > 0) {
                    items.push({
                        date: tableMatch[1].replace(/\//g, '-'),
                        store_name: tableMatch[3].trim(),
                        amount: amountStr,
                        category_hint: '未分類',
                        import_method: "REGEX_TABLE"
                    });
                }
            }
        });

        return items;
    };

    try {
        // 2. Construct Enhanced Prompt
        const prompt = `
            You are a financial parsing engine. Convert the following text into a JSON array of expense objects.
            The content may be a list of notifications or a multi-column bank statement table.
            
            Content: "${content}"
            
            Rules:
            - store_name: Use the most descriptive name (e.g., from "摘要明細" or "Detail" column). Clean and consistent.
            - amount: number (Capture ONLY expenses/out-flow. Skip income/in-flow).
            - date: string (ISO YYYY-MM-DD).
            - category_hint: Suggest a category from: ${categories?.map(c => c.name).join(', ')}.
            
            Return ONLY the JSON array inside a code block.
        `;

        const result = await model.generateContent(prompt);
        const textResponse = result.response.text();
        const jsonMatch = textResponse.match(/\[[\s\S]*\]/);

        if (!jsonMatch) {
            // If AI fails to return JSON, try regex fallback
            const fallbackItems = regexFallback(content);
            if (fallbackItems.length > 0) return finalizeItems(fallbackItems);
            throw new Error("Could not find JSON array in AI response and fallback parsing failed.");
        }

        const parsedData = JSON.parse(jsonMatch[0]);
        return finalizeItems(parsedData);

    } catch (err: any) {
        console.error("AI Import Error:", err);

        // Final fallback on error (especially 429/500)
        const fallbackItems = regexFallback(content);
        if (fallbackItems.length > 0) {
            console.log("Successfully used Regex fallback parser.");
            return finalizeItems(fallbackItems);
        }

        // If even fallback fails, throw the original error (or detailed message)
        const msg = err?.message || "Unknown AI error";
        throw new Error(msg);
    }
}

/**
 * Get expense statistics for a specific period and category breakdown
 */
export async function getExpenseStats(
    startDate: string,
    endDate: string,
    project_label?: string,
    compareMode: 'month' | 'quarter' | 'year' = 'month',
    goal_id?: string,
    paid_for?: string,
    lang?: string
) {
    const isDemo = process.env.NEXT_PUBLIC_DEMO_MODE === 'true';

    if (isDemo) {
        const isEn = lang === 'en';
        return {
            currentMonth: {
                total: 14264,
                dailyTotal: 14264,
                startDate,
                endDate,
                categories: [
                    { name: isEn ? 'Food & Dining' : '餐飲食品', amount: 6500, color: '#ef4444' },
                    { name: isEn ? 'Home & Living' : '居家生活', amount: 4500, color: '#3b82f6' },
                    { name: isEn ? 'Electronics' : '電子產品', amount: 12000, color: '#8b5cf6' },
                    { name: isEn ? 'Other' : '其他', amount: 1264, color: '#94a3b8' }
                ]
            },
            prevMonth: { total: 12500 },
            allTimeTotal: 45000,
            comparison: 14.1
        };
    }

    try {
        const start = startDate ? new Date(startDate) : null;
        const end = endDate ? new Date(endDate) : null;

        let prevStart: Date | null = null;
        let prevEnd: Date | null = null;

        if (start && end) {
            if (compareMode === 'month') {
                prevStart = new Date(start.getFullYear(), start.getMonth() - 1, 1);
                prevEnd = new Date(start.getFullYear(), start.getMonth(), 0);
            } else if (compareMode === 'quarter') {
                prevStart = new Date(start.getFullYear(), start.getMonth() - 3, 1);
                prevEnd = new Date(start.getFullYear(), start.getMonth(), 0);
            } else { // year
                prevStart = new Date(start.getFullYear() - 1, 0, 1);
                prevEnd = new Date(start.getFullYear() - 1, 11, 31);
            }
        }

        const prevStartStr = prevStart?.toISOString().split('T')[0];
        const prevEndStr = prevEnd?.toISOString().split('T')[0];

        // Paginated queries (eliminates PostgREST 1,000-row cap) with V3 is_dismissed fallback — run all 3 in parallel!
        const fetchPeriod = async (includeDismissed: boolean) => {
            const [currentRes, allTimeRes, prevRes] = await Promise.all([
                fetchAllRows<{ amount: number; category_id: string; goal_id: string | null }>((from, to) => {
                    let q = supabase.from('expenses').select('amount, category_id, goal_id').eq('is_reviewed', true);
                    if (includeDismissed) q = q.eq('is_dismissed', false);
                    if (startDate && endDate) q = q.gte('date', startDate).lte('date', endDate);
                    if (project_label && project_label !== 'all') q = q.eq('project_label', project_label);
                    if (goal_id) q = q.eq('goal_id', goal_id);
                    if (paid_for && paid_for !== 'Both') q = q.eq('paid_for', paid_for);
                    return q.range(from, to);
                }),
                fetchAllRows<{ amount: number }>((from, to) => {
                    let q = supabase.from('expenses').select('amount').eq('is_reviewed', true);
                    if (includeDismissed) q = q.eq('is_dismissed', false);
                    if (project_label && project_label !== 'all') q = q.eq('project_label', project_label);
                    if (goal_id) q = q.eq('goal_id', goal_id);
                    if (paid_for && paid_for !== 'Both') q = q.eq('paid_for', paid_for);
                    return q.range(from, to);
                }),
                prevStartStr && prevEndStr
                    ? fetchAllRows<{ amount: number }>((from, to) => {
                          let q = supabase.from('expenses').select('amount').gte('date', prevStartStr).lte('date', prevEndStr).eq('is_reviewed', true);
                          if (includeDismissed) q = q.eq('is_dismissed', false);
                          if (project_label && project_label !== 'all') q = q.eq('project_label', project_label);
                          if (goal_id) q = q.eq('goal_id', goal_id);
                          if (paid_for && paid_for !== 'Both') q = q.eq('paid_for', paid_for);
                          return q.range(from, to);
                      })
                    : Promise.resolve({ data: [] as { amount: number }[], error: null }),
            ]);

            return { currentRes, allTimeRes, prevRes };
        };

        const [categories, firstPeriod] = await Promise.all([
            getCategories(lang),
            fetchPeriod(true),
        ]);
        const catMap = new Map((categories as ExpenseCategory[]).map(c => [c.id, c]));

        let { currentRes, allTimeRes, prevRes } = firstPeriod;
        if (currentRes.error && isMissingV3ColumnError(currentRes.error)) {
            ({ currentRes, allTimeRes, prevRes } = await fetchPeriod(false));
        }

        const currentData = currentRes.data || [];
        const allTimeData = allTimeRes.data || [];
        const prevData = prevRes.data || [];

        const currentTotal = currentData.reduce((s, e) => s + (Number(e.amount) || 0), 0);
        const dailyTotal = currentData
            .filter(e => !e.goal_id)
            .reduce((s, e) => s + (Number(e.amount) || 0), 0);
        const allTimeTotal = allTimeData.reduce((s, e) => s + (Number(e.amount) || 0), 0);
        const prevTotal = prevData.reduce((s, e) => s + (Number(e.amount) || 0), 0);

        const categoryGroups = new Map<string, { name: string, amount: number, color: string }>();
        currentData.forEach((e) => {
            const cat = catMap.get(e.category_id);
            const name = cat?.name || '其他';
            const color = cat?.color || '#94a3b8';
            const amount = Number(e.amount) || 0;
            const existing = categoryGroups.get(name);
            if (existing) {
                existing.amount += amount;
            } else {
                categoryGroups.set(name, { name, amount, color });
            }
        });

        const categoryStats = Array.from(categoryGroups.values()).sort((a, b) => b.amount - a.amount);
        const comparison = computePercentChange(currentTotal, prevTotal);

        return {
            currentMonth: { total: currentTotal, dailyTotal, startDate, endDate, categories: categoryStats, month: startDate?.slice(0, 7) || "" },
            prevMonth: { total: prevTotal },
            allTimeTotal,
            comparison
        };
    } catch (err: any) {
        console.error("Stats Error:", err);
        throw err;
    }
}

export async function getUnreviewedCount(): Promise<number> {
    if (process.env.NEXT_PUBLIC_DEMO_MODE === 'true') {
        return 3;
    }
    let { count, error } = await supabase
        .from('expenses')
        .select('id', { count: 'exact', head: true })
        .eq('is_reviewed', false)
        .eq('is_dismissed', false);

    if (error && isMissingV3ColumnError(error)) {
        ({ count, error } = await supabase
            .from('expenses')
            .select('id', { count: 'exact', head: true })
            .eq('is_reviewed', false));
    }
    if (error) return 0;
    return count ?? 0;
}

/**
 * Single batched Server Action for /expenses initial load & filter switches.
 * Collapses 10+ sequential browser->Server Action round-trips into ONE parallel server invocation.
 */
export async function getExpensesPageBundle(params: {
    activeTab: string;
    startDate: string;
    endDate: string;
    showUnconfirmedOnly: boolean;
    filterMode: 'month' | 'quarter' | 'year';
    paidForFilter: string;
    lang?: string;
    includeStatic?: boolean;
}) {
    const isProjectTab = params.activeTab !== 'all' && params.activeTab !== 'general';
    const projectLabel = params.activeTab === 'all' ? undefined : (isProjectTab ? undefined : params.activeTab);
    const goalId = isProjectTab ? params.activeTab : undefined;

    const [
        expenses,
        unreviewedCount,
        settlement,
        settlementHistory,
        stats,
        anomalies,
        categories,
        goals,
        recurringRes,
        rulesRes,
    ] = await Promise.all([
        getExpenses({
            project_label: projectLabel,
            goal_id: goalId,
            is_reviewed: params.showUnconfirmedOnly ? false : undefined,
            startDate: isProjectTab ? undefined : (params.startDate || undefined),
            endDate: isProjectTab ? undefined : (params.endDate || undefined),
            limit: 24,
            sortBy: 'date',
            sortOrder: 'descending',
            paid_for: params.paidForFilter,
        }, params.lang),
        getUnreviewedCount(),
        getSplitSettlement(projectLabel, goalId, undefined, undefined, params.lang),
        getSettlementHistory(projectLabel, goalId),
        getExpenseStats(
            isProjectTab ? "" : params.startDate,
            isProjectTab ? "" : params.endDate,
            projectLabel,
            params.filterMode,
            goalId,
            params.paidForFilter,
            params.lang
        ),
        getIngestionAnomalies(),
        params.includeStatic ? getCategories(params.lang) : Promise.resolve(null),
        params.includeStatic ? getGoals(params.lang) : Promise.resolve(null),
        params.includeStatic ? getRecurringBills() : Promise.resolve(null),
        params.includeStatic ? getClassificationRules() : Promise.resolve(null),
    ]);

    return {
        expenses,
        unreviewedCount,
        settlement,
        settlementHistory,
        stats,
        anomalies,
        categories,
        goals,
        recurringRes,
        rulesRes,
    };
}
