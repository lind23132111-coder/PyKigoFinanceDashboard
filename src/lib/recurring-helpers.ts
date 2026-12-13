import type {
    RecurringBill,
    RecurringCadence,
} from "../types/expenses";

export const CADENCE_MONTHS: Record<RecurringCadence, number> = {
    monthly: 1,
    bimonthly: 2,
    quarterly: 3,
    semiannual: 6,
    annual: 12,
};

export const CADENCE_LABELS: Record<RecurringCadence, string> = {
    monthly: "每月",
    bimonthly: "每雙月",
    quarterly: "每季",
    semiannual: "每半年",
    annual: "每年",
};

export const CADENCE_ORDER: RecurringCadence[] = [
    "monthly",
    "bimonthly",
    "quarterly",
    "semiannual",
    "annual",
];

export type BillDueState = "overdue" | "due_soon" | "upcoming" | "paused";

export function getMonthlyAmortizedAmount(amount: number, cadence: RecurringCadence): number {
    const months = CADENCE_MONTHS[cadence] || 1;
    const safeAmt = Number.isFinite(amount) ? Math.max(0, amount) : 0;
    return Math.round(safeAmt / months);
}

function parseIsoDayUtc(iso: string): number {
    const [y, m, d] = iso.slice(0, 10).split("-").map(Number);
    return Date.UTC(y, (m || 1) - 1, d || 1);
}

export function getBillDueState(
    bill: Pick<RecurringBill, "status" | "cadence" | "next_expected_date">,
    todayIso?: string
): BillDueState {
    if (bill.status !== "confirmed") {
        return "paused";
    }
    if (!bill.next_expected_date) {
        return "upcoming";
    }
    const today = todayIso || new Date().toISOString().slice(0, 10);
    const diffDays = Math.round(
        (parseIsoDayUtc(bill.next_expected_date) - parseIsoDayUtc(today)) / 86_400_000
    );
    const graceDays = bill.cadence === "monthly" ? 7 : 14;
    if (diffDays < -graceDays) {
        return "overdue";
    }
    if (diffDays <= 7) {
        return "due_soon";
    }
    return "upcoming";
}

export interface BillYtdMetrics {
    ytdYear: number;
    ytdTotal: number;
    ytdMonthlyAvg: number;
    ytdCount: number | null;
    isActualYtd: boolean;
}

export function getBillYtdMetrics(
    bill: Pick<RecurringBill, "expected_amount" | "cadence" | "metadata">,
    todayIso?: string
): BillYtdMetrics {
    const today = todayIso || new Date().toISOString().slice(0, 10);
    const [yearNum, monthNum] = today.slice(0, 7).split("-").map(Number);
    const currentYear = Number.isFinite(yearNum) ? yearNum : new Date().getFullYear();
    const elapsedMonths = Math.max(1, Math.min(12, Number.isFinite(monthNum) ? monthNum : 12));

    const meta = (bill.metadata || {}) as Record<string, unknown>;
    const metaYear = Number(meta.ytd_year);
    const metaTotal = Number(meta.ytd_total);
    const metaCount = meta.ytd_count !== undefined && meta.ytd_count !== null ? Number(meta.ytd_count) : null;

    if (metaYear === currentYear && Number.isFinite(metaTotal) && metaTotal >= 0) {
        const ytdTotal = Math.round(metaTotal);
        return {
            ytdYear: currentYear,
            ytdTotal,
            ytdMonthlyAvg: Math.round(ytdTotal / elapsedMonths),
            ytdCount: Number.isFinite(metaCount as number) ? metaCount : null,
            isActualYtd: true,
        };
    }

    const monthly = getMonthlyAmortizedAmount(Number(bill.expected_amount || 0), bill.cadence);
    const fallbackTotal =
        bill.cadence === "annual"
            ? Math.round(Math.max(0, Number(bill.expected_amount || 0)))
            : monthly * elapsedMonths;
    return {
        ytdYear: currentYear,
        ytdTotal: fallbackTotal,
        ytdMonthlyAvg: monthly,
        ytdCount: null,
        isActualYtd: false,
    };
}

export interface RecurringBillsSummary {
    livingMonthlyTotal: number;
    housingMonthlyTotal: number;
    installmentMonthlyTotal: number;
    cardFundingMonthlyTotal: number;
    livingYtdTotal: number;
    housingYtdTotal: number;
    installmentYtdTotal: number;
    livingMonthlyAvg: number;
    housingMonthlyAvg: number;
    installmentMonthlyAvg: number;
    confirmedCount: number;
    candidateCount: number;
    overdueCount: number;
}

export function summarizeRecurringBills(
    bills: RecurringBill[],
    todayIso?: string
): RecurringBillsSummary {
    let livingMonthlyTotal = 0;
    let housingMonthlyTotal = 0;
    let installmentMonthlyTotal = 0;
    let cardFundingMonthlyTotal = 0;
    let livingYtdTotal = 0;
    let housingYtdTotal = 0;
    let installmentYtdTotal = 0;
    let livingMonthlyAvg = 0;
    let housingMonthlyAvg = 0;
    let installmentMonthlyAvg = 0;
    let confirmedCount = 0;
    let candidateCount = 0;
    let overdueCount = 0;

    for (const bill of bills) {
        if (bill.status === "candidate") {
            candidateCount += 1;
            continue;
        }
        if (bill.status !== "confirmed") {
            continue;
        }
        confirmedCount += 1;
        const monthly = getMonthlyAmortizedAmount(Number(bill.expected_amount || 0), bill.cadence);
        const ytd = getBillYtdMetrics(bill, todayIso);
        if (bill.bill_group === "housing_transfer") {
            housingMonthlyTotal += monthly;
            housingYtdTotal += ytd.ytdTotal;
            housingMonthlyAvg += ytd.ytdMonthlyAvg;
        } else if (bill.bill_group === "installment") {
            installmentMonthlyTotal += monthly;
            installmentYtdTotal += ytd.ytdTotal;
            installmentMonthlyAvg += ytd.ytdMonthlyAvg;
        } else if (bill.bill_group === "card_funding") {
            cardFundingMonthlyTotal += monthly;
        } else {
            livingMonthlyTotal += monthly;
            livingYtdTotal += ytd.ytdTotal;
            livingMonthlyAvg += ytd.ytdMonthlyAvg;
        }
        if (getBillDueState(bill, todayIso) === "overdue") {
            overdueCount += 1;
        }
    }

    return {
        livingMonthlyTotal,
        housingMonthlyTotal,
        installmentMonthlyTotal,
        cardFundingMonthlyTotal,
        livingYtdTotal,
        housingYtdTotal,
        installmentYtdTotal,
        livingMonthlyAvg,
        housingMonthlyAvg,
        installmentMonthlyAvg,
        confirmedCount,
        candidateCount,
        overdueCount,
    };
}

export interface GroupedRecurringBills {
    candidates: RecurringBill[];
    housingTransfers: RecurringBill[];
    livingByCadence: Record<RecurringCadence, RecurringBill[]>;
    installments: RecurringBill[];
    cardFunding: RecurringBill[];
    inactive: RecurringBill[];
}

export function groupRecurringBillsForDisplay(bills: RecurringBill[]): GroupedRecurringBills {
    const candidates: RecurringBill[] = [];
    const housingTransfers: RecurringBill[] = [];
    const livingByCadence: Record<RecurringCadence, RecurringBill[]> = {
        monthly: [],
        bimonthly: [],
        quarterly: [],
        semiannual: [],
        annual: [],
    };
    const installments: RecurringBill[] = [];
    const cardFunding: RecurringBill[] = [];
    const inactive: RecurringBill[] = [];

    const sorted = [...bills].sort((a, b) => Number(b.expected_amount || 0) - Number(a.expected_amount || 0));

    for (const bill of sorted) {
        if (bill.status === "candidate") {
            candidates.push(bill);
        } else if (bill.status === "paused" || bill.status === "dismissed") {
            inactive.push(bill);
        } else if (bill.bill_group === "housing_transfer") {
            housingTransfers.push(bill);
        } else if (bill.bill_group === "installment") {
            installments.push(bill);
        } else if (bill.bill_group === "card_funding") {
            cardFunding.push(bill);
        } else {
            const cad = CADENCE_ORDER.includes(bill.cadence) ? bill.cadence : "monthly";
            livingByCadence[cad].push(bill);
        }
    }

    return {
        candidates,
        housingTransfers,
        livingByCadence,
        installments,
        cardFunding,
        inactive,
    };
}
