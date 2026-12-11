export interface CategoryChartDatum {
    name: string;
    amount: number;
    color: string;
}

export interface PartitionedCategoryChart {
    pieData: CategoryChartDatum[];
    positiveTotal: number;
    creditTotal: number;
    netTotal: number;
    hasAnyData: boolean;
}

export function formatSignedTwd(
    amount: number,
    options?: { expenseSign?: boolean }
): string {
    const num = Number(amount) || 0;
    const absStr = Math.abs(num).toLocaleString();
    if (Object.is(num, -0) || num === 0) {
        return "NT$ 0";
    }
    if (options?.expenseSign) {
        return num < 0 ? `+NT$ ${absStr}` : `-NT$ ${absStr}`;
    }
    return num < 0 ? `-NT$ ${absStr}` : `NT$ ${absStr}`;
}

export function formatSignedCurrency(amount: number, symbol: string = "$"): string {
    const num = Number(amount) || 0;
    const absStr = Math.abs(num).toLocaleString();
    if (Object.is(num, -0) || num === 0) {
        return `${symbol}0`;
    }
    return num < 0 ? `-${symbol}${absStr}` : `${symbol}${absStr}`;
}

export function parseAndValidateExpenseAmount(raw: unknown): number {
    if (raw === null || raw === undefined) {
        throw new Error("無效金額");
    }
    const str = typeof raw === "string" ? raw.replace(/,/g, "").trim() : String(raw).trim();
    if (!str) {
        throw new Error("無效金額");
    }
    const parsed = Number(str);
    if (!Number.isFinite(parsed)) {
        throw new Error("無效金額");
    }
    if (parsed === 0) {
        throw new Error("金額不可為 0");
    }
    return parsed;
}

export function partitionCategoryChartData(
    data: CategoryChartDatum[] | null | undefined
): PartitionedCategoryChart {
    if (!data || data.length === 0) {
        return {
            pieData: [],
            positiveTotal: 0,
            creditTotal: 0,
            netTotal: 0,
            hasAnyData: false,
        };
    }

    const pieData: CategoryChartDatum[] = [];
    let positiveTotal = 0;
    let creditTotal = 0;
    let netTotal = 0;

    for (const item of data) {
        const amt = Number(item.amount) || 0;
        netTotal += amt;
        if (amt > 0) {
            pieData.push({ ...item, amount: amt });
            positiveTotal += amt;
        } else if (amt < 0) {
            creditTotal += amt;
        }
    }

    return {
        pieData,
        positiveTotal,
        creditTotal,
        netTotal,
        hasAnyData: true,
    };
}

export function clampProgressPercent(value: number): number {
    if (!Number.isFinite(value)) return 0;
    return Math.max(0, Math.min(100, value));
}

export function computePercentChange(current: number, previous: number): number {
    if (!Number.isFinite(previous) || previous === 0) return 0;
    const raw = ((current - previous) / Math.abs(previous)) * 100;
    return parseFloat(raw.toFixed(1));
}

export function buildYearRange(currentYear: number, startYear: number = 2024): number[] {
    const start = Math.min(startYear, currentYear);
    const end = currentYear + 1;
    const years: number[] = [];
    for (let y = start; y <= end; y++) {
        years.push(y);
    }
    return years;
}
