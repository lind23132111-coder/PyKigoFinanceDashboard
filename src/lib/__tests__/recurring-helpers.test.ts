import { describe, it } from "node:test";
import assert from "node:assert/strict";
import {
    getMonthlyAmortizedAmount,
    getBillDueState,
    summarizeRecurringBills,
    groupRecurringBillsForDisplay,
    CADENCE_LABELS,
} from "../recurring-helpers.ts";
import type { RecurringBill } from "../../types/expenses.ts";

function makeBill(overrides: Partial<RecurringBill>): RecurringBill {
    return {
        id: "b-1",
        fingerprint: "v1:fixed:Kigo:test",
        name: "測試帳單",
        owner: "Kigo",
        bill_group: "living",
        cadence: "monthly",
        status: "confirmed",
        expected_amount: 1000,
        observed_count: 4,
        last_seen_date: "2026-11-15",
        next_expected_date: "2026-12-15",
        created_at: "2026-12-01T00:00:00Z",
        updated_at: "2026-12-01T00:00:00Z",
        ...overrides,
    };
}

describe("recurring-helpers", () => {
    it("computes monthly amortized amounts accurately across all cadences", () => {
        assert.equal(getMonthlyAmortizedAmount(1200, "monthly"), 1200);
        assert.equal(getMonthlyAmortizedAmount(4800, "bimonthly"), 2400);
        assert.equal(getMonthlyAmortizedAmount(12000, "quarterly"), 4000);
        assert.equal(getMonthlyAmortizedAmount(6000, "semiannual"), 1000);
        assert.equal(getMonthlyAmortizedAmount(24000, "annual"), 2000);
        assert.equal(CADENCE_LABELS.bimonthly, "每雙月");
    });

    it("detects overdue, due_soon, upcoming, and paused states with grace windows", () => {
        const today = "2026-12-13";
        // Monthly overdue (> 7 days past next_expected_date)
        assert.equal(getBillDueState(makeBill({ next_expected_date: "2026-12-01" }), today), "overdue");
        // Monthly within 7-day grace window is NOT overdue yet
        assert.equal(getBillDueState(makeBill({ next_expected_date: "2026-12-08" }), today), "due_soon");
        // Upcoming within 7 days
        assert.equal(getBillDueState(makeBill({ next_expected_date: "2026-12-18" }), today), "due_soon");
        // Farther out is upcoming
        assert.equal(getBillDueState(makeBill({ next_expected_date: "2027-01-10" }), today), "upcoming");
        // Bi-monthly has 14-day grace window
        assert.equal(getBillDueState(makeBill({ cadence: "bimonthly", next_expected_date: "2026-12-02" }), today), "due_soon");
        assert.equal(getBillDueState(makeBill({ cadence: "bimonthly", next_expected_date: "2026-11-20" }), today), "overdue");
        // Paused never flags overdue
        assert.equal(getBillDueState(makeBill({ status: "paused", next_expected_date: "2026-01-01" }), today), "paused");
    });

    it("summarizes confirmed totals by group and excludes candidates/paused/dismissed", () => {
        const bills: RecurringBill[] = [
            makeBill({ id: "1", bill_group: "housing_transfer", cadence: "monthly", expected_amount: 46000, status: "confirmed", next_expected_date: "2026-12-10" }),
            makeBill({ id: "2", bill_group: "housing_transfer", cadence: "monthly", expected_amount: 50000, status: "confirmed", next_expected_date: "2027-01-02" }),
            makeBill({ id: "3", bill_group: "living", cadence: "bimonthly", expected_amount: 4000, status: "confirmed", next_expected_date: "2026-11-20" }), // overdue
            makeBill({ id: "4", bill_group: "living", cadence: "annual", expected_amount: 24000, status: "confirmed", next_expected_date: "2027-04-12" }),
            makeBill({ id: "5", bill_group: "installment", cadence: "monthly", expected_amount: 100000, status: "confirmed", next_expected_date: "2026-12-22" }),
            makeBill({ id: "6", bill_group: "living", cadence: "monthly", expected_amount: 9999, status: "candidate" }),
            makeBill({ id: "7", bill_group: "living", cadence: "monthly", expected_amount: 8888, status: "paused" }),
            makeBill({ id: "8", bill_group: "living", cadence: "monthly", expected_amount: 7777, status: "dismissed" }),
        ];

        const summary = summarizeRecurringBills(bills, "2026-12-13");
        assert.equal(summary.housingMonthlyTotal, 96000);
        assert.equal(summary.livingMonthlyTotal, 4000); // 4000/2 + 24000/12
        assert.equal(summary.installmentMonthlyTotal, 100000);
        assert.equal(summary.confirmedCount, 5);
        assert.equal(summary.candidateCount, 1);
        assert.equal(summary.overdueCount, 1);
    });

    it("groups bills cleanly into candidates, housing, living-by-cadence, installments, and inactive", () => {
        const bills: RecurringBill[] = [
            makeBill({ id: "c1", status: "candidate" }),
            makeBill({ id: "h1", bill_group: "housing_transfer", status: "confirmed" }),
            makeBill({ id: "l1", bill_group: "living", cadence: "monthly", status: "confirmed" }),
            makeBill({ id: "l2", bill_group: "living", cadence: "bimonthly", status: "confirmed" }),
            makeBill({ id: "l3", bill_group: "living", cadence: "quarterly", status: "confirmed" }),
            makeBill({ id: "i1", bill_group: "installment", status: "confirmed" }),
            makeBill({ id: "p1", status: "paused" }),
            makeBill({ id: "d1", status: "dismissed" }),
        ];

        const grouped = groupRecurringBillsForDisplay(bills);
        assert.equal(grouped.candidates.length, 1);
        assert.equal(grouped.housingTransfers.length, 1);
        assert.equal(grouped.livingByCadence.monthly.length, 1);
        assert.equal(grouped.livingByCadence.bimonthly.length, 1);
        assert.equal(grouped.livingByCadence.quarterly.length, 1);
        assert.equal(grouped.installments.length, 1);
        assert.equal(grouped.inactive.length, 2);
    });

    it("isolates card_funding into its own group and excludes it from livingMonthlyTotal", () => {
        const bills: RecurringBill[] = [
            makeBill({ id: "l1", bill_group: "living", cadence: "monthly", expected_amount: 14000, status: "confirmed" }),
            makeBill({ id: "cf1", bill_group: "card_funding", cadence: "monthly", expected_amount: 80000, status: "confirmed" }),
        ];

        const summary = summarizeRecurringBills(bills, "2026-12-13");
        assert.equal(summary.livingMonthlyTotal, 14000);
        assert.equal(summary.cardFundingMonthlyTotal, 80000);

        const grouped = groupRecurringBillsForDisplay(bills);
        assert.equal(grouped.cardFunding.length, 1);
        assert.equal(grouped.livingByCadence.monthly.length, 1);
    });

    it("computes YTD cumulative total and monthly average with fallback for manual bills", () => {
        const bills: RecurringBill[] = [
            makeBill({
                id: "h1",
                bill_group: "housing_transfer",
                cadence: "monthly",
                expected_amount: 46000,
                status: "confirmed",
                metadata: { ytd_year: 2026, ytd_total: 600000, ytd_count: 12 },
            }),
            makeBill({
                id: "l1",
                bill_group: "living",
                cadence: "bimonthly",
                expected_amount: 3600,
                status: "confirmed",
                metadata: { ytd_year: 2026, ytd_total: 24000, ytd_count: 6 },
            }),
            // Manual bill without YTD metadata -> falls back to expected_amount * elapsed periods / amortized monthly
            makeBill({
                id: "l2",
                bill_group: "living",
                cadence: "annual",
                expected_amount: 12000,
                status: "confirmed",
                metadata: {},
            }),
        ];

        const summary = summarizeRecurringBills(bills, "2026-12-13");
        assert.equal(summary.housingYtdTotal, 600000);
        assert.equal(summary.livingYtdTotal, 36000); // 24000 actual + 12000 annual fallback
        assert.equal(summary.housingMonthlyAvg, 50000); // 600000 / 12
        assert.equal(summary.livingMonthlyAvg, 3000); // 24000/12 + 12000/12
    });
});
