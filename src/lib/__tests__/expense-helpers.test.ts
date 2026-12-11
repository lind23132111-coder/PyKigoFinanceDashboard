import { describe, it } from "node:test";
import assert from "node:assert/strict";
import {
    formatSignedTwd,
    formatSignedCurrency,
    parseAndValidateExpenseAmount,
    partitionCategoryChartData,
    clampProgressPercent,
    computePercentChange,
    buildYearRange,
} from "../expense-helpers.ts";

describe("formatSignedTwd & formatSignedCurrency", () => {
    it("formats positive spend normally", () => {
        assert.equal(formatSignedTwd(1250), "NT$ 1,250");
    });

    it("formats negative net amount without broken spacing", () => {
        assert.equal(formatSignedTwd(-500), "-NT$ 500");
    });

    it("formats expense card sign: positive as outflow and negative refund as positive credit (no double minus)", () => {
        assert.equal(formatSignedTwd(1250, { expenseSign: true }), "-NT$ 1,250");
        assert.equal(formatSignedTwd(-500, { expenseSign: true }), "+NT$ 500");
    });

    it("handles zero and negative zero cleanly", () => {
        assert.equal(formatSignedTwd(0), "NT$ 0");
        assert.equal(formatSignedTwd(-0), "NT$ 0");
    });

    it("formats compact dollar symbol without $-500 bug", () => {
        assert.equal(formatSignedCurrency(3200, "$"), "$3,200");
        assert.equal(formatSignedCurrency(-500, "$"), "-$500");
    });
});

describe("parseAndValidateExpenseAmount", () => {
    it("parses positive and negative numbers preserving sign", () => {
        assert.equal(parseAndValidateExpenseAmount("1,250"), 1250);
        assert.equal(parseAndValidateExpenseAmount(-380.5), -380.5);
        assert.equal(parseAndValidateExpenseAmount("-500"), -500);
    });

    it("rejects zero, empty, NaN, and infinite inputs", () => {
        assert.throws(() => parseAndValidateExpenseAmount(0), /不可為 0/);
        assert.throws(() => parseAndValidateExpenseAmount("0"), /不可為 0/);
        assert.throws(() => parseAndValidateExpenseAmount(""), /無效金額/);
        assert.throws(() => parseAndValidateExpenseAmount("abc"), /無效金額/);
        assert.throws(() => parseAndValidateExpenseAmount(Number.POSITIVE_INFINITY), /無效金額/);
    });
});

describe("partitionCategoryChartData", () => {
    it("filters positive categories for pie while preserving net total and credit subtotal", () => {
        const result = partitionCategoryChartData([
            { name: "餐飲外食", amount: 3000, color: "#f59e0b" },
            { name: "現金回饋", amount: -400, color: "#10b981" },
            { name: "交通", amount: 0, color: "#3b82f6" },
        ]);
        assert.equal(result.pieData.length, 1);
        assert.equal(result.pieData[0].name, "餐飲外食");
        assert.equal(result.positiveTotal, 3000);
        assert.equal(result.creditTotal, -400);
        assert.equal(result.netTotal, 2600);
        assert.equal(result.hasAnyData, true);
    });

    it("keeps hasAnyData true for all-negative refund months", () => {
        const result = partitionCategoryChartData([
            { name: "餐飲外食", amount: -500, color: "#f59e0b" },
        ]);
        assert.equal(result.pieData.length, 0);
        assert.equal(result.netTotal, -500);
        assert.equal(result.creditTotal, -500);
        assert.equal(result.hasAnyData, true);
    });

    it("returns hasAnyData false when input is empty", () => {
        const result = partitionCategoryChartData([]);
        assert.equal(result.hasAnyData, false);
        assert.equal(result.netTotal, 0);
    });
});

describe("clampProgressPercent", () => {
    it("clamps negative, normal, overflow, and NaN progress values to [0, 100]", () => {
        assert.equal(clampProgressPercent(-20), 0);
        assert.equal(clampProgressPercent(45.5), 45.5);
        assert.equal(clampProgressPercent(135), 100);
        assert.equal(clampProgressPercent(Number.NaN), 0);
    });
});

describe("computePercentChange", () => {
    it("computes standard percent change and handles zero/negative previous values without sign flip", () => {
        assert.equal(computePercentChange(120, 100), 20);
        assert.equal(computePercentChange(100, 0), 0);
        assert.equal(computePercentChange(-50, -100), 50);
        assert.equal(computePercentChange(-150, -100), -50);
    });
});

describe("buildYearRange", () => {
    it("builds dynamic year list through next year", () => {
        assert.deepEqual(buildYearRange(2026), [2024, 2025, 2026, 2027]);
        assert.deepEqual(buildYearRange(2023), [2023, 2024]);
    });
});
