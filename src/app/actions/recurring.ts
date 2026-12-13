"use server";

import { supabase } from "@/lib/supabase";
import type {
    RecurringBill,
    RecurringBillGroup,
    RecurringBillStatus,
    RecurringCadence,
} from "@/types/expenses";

const VALID_GROUPS = new Set<RecurringBillGroup>(["housing_transfer", "living", "installment", "card_funding"]);
const VALID_CADENCES = new Set<RecurringCadence>(["monthly", "bimonthly", "quarterly", "semiannual", "annual"]);
const VALID_STATUSES = new Set<RecurringBillStatus>(["candidate", "confirmed", "paused", "dismissed"]);
const VALID_OWNERS = new Set(["Kigo", "PY", "Both"]);

function isMissingRecurringTableError(error: unknown): boolean {
    const err = error as { code?: string; message?: string } | null;
    const msg = String(err?.message || "");
    return (
        err?.code === "42P01" ||
        err?.code === "PGRST205" ||
        msg.includes("does not exist") ||
        msg.includes("Could not find the table")
    );
}

const DEMO_RECURRING_BILLS: RecurringBill[] = [
    {
        id: "demo-rec-1",
        fingerprint: "v1:fixed:Kigo:demo-mortgage",
        name: "房貸專戶撥款（示範）",
        owner: "Kigo",
        bill_group: "housing_transfer",
        cadence: "monthly",
        status: "confirmed",
        expected_amount: 46000,
        payment_method: "網銀轉帳",
        anchor_day: 10,
        observed_count: 11,
        median_gap_days: 30.5,
        first_seen_date: "2026-01-10",
        last_seen_date: "2026-11-10",
        next_expected_date: "2026-12-10",
        created_at: "2026-12-01T00:00:00Z",
        updated_at: "2026-12-01T00:00:00Z",
    },
    {
        id: "demo-rec-2",
        fingerprint: "v1:fixed:Kigo:demo-power",
        name: "台電電費（示範）",
        owner: "Kigo",
        bill_group: "living",
        cadence: "bimonthly",
        status: "confirmed",
        expected_amount: 3600,
        payment_method: "信用卡自動扣繳",
        anchor_day: 28,
        observed_count: 6,
        median_gap_days: 61,
        first_seen_date: "2026-01-28",
        last_seen_date: "2026-11-28",
        next_expected_date: "2027-01-28",
        created_at: "2026-12-01T00:00:00Z",
        updated_at: "2026-12-01T00:00:00Z",
    },
    {
        id: "demo-rec-3",
        fingerprint: "v1:fixed:PY:demo-hoa",
        name: "社區管理費（示範）",
        owner: "PY",
        bill_group: "living",
        cadence: "quarterly",
        status: "candidate",
        expected_amount: 12000,
        payment_method: "網銀轉帳",
        anchor_day: 15,
        observed_count: 3,
        median_gap_days: 91,
        first_seen_date: "2026-03-15",
        last_seen_date: "2026-09-15",
        next_expected_date: "2026-12-15",
        created_at: "2026-12-01T00:00:00Z",
        updated_at: "2026-12-01T00:00:00Z",
    },
];

export async function getRecurringBills(): Promise<{
    bills: RecurringBill[];
    migrationMissing: boolean;
}> {
    if (process.env.NEXT_PUBLIC_DEMO_MODE === "true") {
        return { bills: DEMO_RECURRING_BILLS, migrationMissing: false };
    }

    const { data, error } = await supabase
        .from("recurring_bills")
        .select("*")
        .order("expected_amount", { ascending: false });

    if (error) {
        if (isMissingRecurringTableError(error)) {
            return { bills: [], migrationMissing: true };
        }
        console.error("Failed to fetch recurring_bills:", error);
        return { bills: [], migrationMissing: false };
    }

    return { bills: (data || []) as RecurringBill[], migrationMissing: false };
}

export async function updateRecurringBillStatus(
    id: string,
    status: RecurringBillStatus
): Promise<{ ok: boolean; error?: string }> {
    if (!VALID_STATUSES.has(status)) {
        return { ok: false, error: "Invalid recurring bill status" };
    }
    if (process.env.NEXT_PUBLIC_DEMO_MODE === "true") {
        return { ok: true };
    }

    const { error } = await supabase
        .from("recurring_bills")
        .update({ status, updated_at: new Date().toISOString() })
        .eq("id", id);

    if (error) {
        console.error("Failed to update recurring_bill status:", error);
        return { ok: false, error: error.message };
    }
    return { ok: true };
}

export interface SaveRecurringBillInput {
    id?: string;
    name: string;
    owner: "Kigo" | "PY" | "Both";
    bill_group: RecurringBillGroup;
    cadence: RecurringCadence;
    status?: RecurringBillStatus;
    expected_amount: number;
    payment_method?: string | null;
    anchor_day?: number | null;
    next_expected_date?: string | null;
    end_date?: string | null;
    notes?: string | null;
}

export async function saveRecurringBill(
    input: SaveRecurringBillInput
): Promise<{ ok: boolean; bill?: RecurringBill; error?: string }> {
    const cleanName = (input.name || "").trim();
    if (!cleanName) {
        return { ok: false, error: "帳單名稱不可為空" };
    }
    if (!VALID_OWNERS.has(input.owner)) {
        return { ok: false, error: "無效的付款人" };
    }
    if (!VALID_GROUPS.has(input.bill_group)) {
        return { ok: false, error: "無效的分類群組" };
    }
    if (!VALID_CADENCES.has(input.cadence)) {
        return { ok: false, error: "無效的週期" };
    }
    const amt = Number(input.expected_amount);
    if (!Number.isFinite(amt) || amt < 0) {
        return { ok: false, error: "金額必須為非負數字" };
    }

    const status: RecurringBillStatus =
        input.status && VALID_STATUSES.has(input.status) ? input.status : "confirmed";

    if (process.env.NEXT_PUBLIC_DEMO_MODE === "true") {
        return { ok: true };
    }

    const nowIso = new Date().toISOString();

    if (input.id) {
        const { data: prev } = await supabase
            .from("recurring_bills")
            .select("metadata")
            .eq("id", input.id)
            .maybeSingle();

        const nextMeta = {
            ...((prev?.metadata as Record<string, unknown>) || {}),
            user_edited: true,
        };

        const { data, error } = await supabase
            .from("recurring_bills")
            .update({
                name: cleanName,
                owner: input.owner,
                bill_group: input.bill_group,
                cadence: input.cadence,
                status,
                expected_amount: amt,
                payment_method: input.payment_method?.trim() || null,
                anchor_day: input.anchor_day ?? null,
                next_expected_date: input.next_expected_date || null,
                end_date: input.end_date || null,
                notes: input.notes?.trim() || null,
                metadata: nextMeta,
                updated_at: nowIso,
            })
            .eq("id", input.id)
            .select("*")
            .single();

        if (error) {
            return { ok: false, error: error.message };
        }
        return { ok: true, bill: data as RecurringBill };
    }

    const fingerprint = `v1:manual:${input.owner}:${Date.now()}:${Math.random().toString(36).slice(2, 8)}`;
    const { data, error } = await supabase
        .from("recurring_bills")
        .insert({
            fingerprint,
            name: cleanName,
            owner: input.owner,
            bill_group: input.bill_group,
            cadence: input.cadence,
            status,
            expected_amount: amt,
            payment_method: input.payment_method?.trim() || null,
            anchor_day: input.anchor_day ?? null,
            observed_count: 1,
            next_expected_date: input.next_expected_date || null,
            end_date: input.end_date || null,
            notes: input.notes?.trim() || null,
            metadata: { user_edited: true, manual: true },
            updated_at: nowIso,
        })
        .select("*")
        .single();

    if (error) {
        return { ok: false, error: error.message };
    }
    return { ok: true, bill: data as RecurringBill };
}

export async function deleteRecurringBill(
    id: string
): Promise<{ ok: boolean; error?: string }> {
    if (process.env.NEXT_PUBLIC_DEMO_MODE === "true") {
        return { ok: true };
    }
    const { error } = await supabase
        .from("recurring_bills")
        .delete()
        .eq("id", id);

    if (error) {
        return { ok: false, error: error.message };
    }
    return { ok: true };
}
