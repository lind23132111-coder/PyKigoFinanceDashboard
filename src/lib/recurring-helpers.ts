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

export interface RecurringBillsSummary {
    livingMonthlyTotal: number;
    housingMonthlyTotal: number;
    installmentMonthlyTotal: number;
    cardFundingMonthlyTotal: number;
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
        if (bill.bill_group === "housing_transfer") {
            housingMonthlyTotal += monthly;
        } else if (bill.bill_group === "installment") {
            installmentMonthlyTotal += monthly;
        } else if (bill.bill_group === "card_funding") {
            cardFundingMonthlyTotal += monthly;
        } else {
            livingMonthlyTotal += monthly;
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
