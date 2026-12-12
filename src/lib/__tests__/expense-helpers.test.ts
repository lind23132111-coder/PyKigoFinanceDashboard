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
    sanitizeIngestionAnomalies,
    sanitizeExpenseUpdatePayload,
    getClassificationMethodHint,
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

describe("sanitizeIngestionAnomalies", () => {
    it("strips non-whitelisted PII fields and generates standardized label and action_hint", () => {
        const rawRows = [
            {
                id: "11111111-1111-1111-1111-111111111111",
                owner: "Kigo",
                parser_id: "dbs_cc_stmt",
                channel: "gmail",
                status: "needs_password",
                source_date: "2026-12-01T10:00:00Z",
                processed_at: "2026-12-02T01:00:00Z",
                subject_or_filename: "CONFIDENTIAL_SUBJECT_WITH_NAME.pdf",
                error_message: "Secret password hint or stacktrace",
                external_id: "msg_secret_123",
                content_hash: "deadbeef",
                checksum_details: [{ secret: 123 }],
            },
            {
                id: "22222222-2222-2222-2222-222222222222",
                owner: "PY",
                parser_id: "taishin_bank_stmt",
                channel: "gmail",
                status: "checksum_mismatch",
                source_date: null,
                processed_at: "2026-12-03T08:00:00Z",
            },
        ];

        const result = sanitizeIngestionAnomalies(rawRows);
        assert.equal(result.length, 2);

        const first = result[0];
        assert.deepEqual(Object.keys(first).sort(), [
            "action_hint",
            "channel",
            "id",
            "label",
            "occurred_at",
            "owner",
            "parser_id",
            "status",
        ]);
        assert.equal(first.owner, "Kigo");
        assert.equal(first.parser_id, "dbs_cc_stmt");
        assert.equal(first.status, "needs_password");
        assert.equal(first.occurred_at, "2026-12-01");
        assert.match(first.label, /星展/);
        assert.ok(first.action_hint.length > 0);
        const firstRecord = first as unknown as Record<string, unknown>;
        assert.equal(firstRecord.subject_or_filename, undefined);
        assert.equal(firstRecord.error_message, undefined);
        assert.equal(firstRecord.external_id, undefined);
        assert.equal(firstRecord.content_hash, undefined);
        assert.equal(firstRecord.checksum_details, undefined);

        const second = result[1];
        assert.equal(second.occurred_at, "2026-12-03");
        assert.match(second.label, /台新/);
        assert.match(second.action_hint, /驗算|--source-id/);
    });

    it("covers all Phase 1 and Phase 2 parser_ids with non-empty localized labels and hints", () => {
        const parserIds = [
            "sinopac_cc_instant",
            "sinopac_cc_stmt",
            "sinopac_dawho_tx",
            "sinopac_bank_stmt",
            "sinopac_autodebit",
            "hsbc_cc_instant",
            "hsbc_stmt",
            "taishin_cc_stmt",
            "taishin_bank_stmt",
            "sc_bank_stmt",
            "sc_cc_stmt",
            "sc_transfer_tx",
            "dbs_cc_stmt",
            "cathay_cc_stmt",
            "landbank_bank_stmt",
            "fubon_cc_local",
            "ctbc_mortgage",
            "mof_einvoice",
        ];

        const rows = parserIds.map((parser_id, idx) => ({
            id: `id-${idx}`,
            owner: idx % 2 === 0 ? "Kigo" : "PY",
            parser_id,
            channel: parser_id === "fubon_cc_local" ? "local_folder" : parser_id === "ctbc_mortgage" ? "recurring" : "gmail",
            status: parser_id === "fubon_cc_local" ? "notified_reminder" : "failed",
            source_date: "2026-12-05T00:00:00Z",
            processed_at: "2026-12-05T01:00:00Z",
        }));

        const sanitized = sanitizeIngestionAnomalies(rows);
        assert.equal(sanitized.length, parserIds.length);
        for (const item of sanitized) {
            assert.ok(item.label.trim().length > 0, `Missing label for ${item.parser_id}`);
            assert.ok(item.action_hint.trim().length > 0, `Missing action_hint for ${item.parser_id}`);
            assert.notEqual(item.label, item.parser_id, `Label should be localized for ${item.parser_id}`);
            assert.notEqual(item.label, "自動化帳單來源", `Label should not fall back to generic for ${item.parser_id}`);
        }
    });

    it("provides specific localized labels and hints for notified_reminder and cathay_bank_stmt", () => {
        const rows = [
            {
                id: "rem-cathay",
                owner: "Kigo",
                parser_id: "cathay_bank_stmt",
                channel: "gmail",
                status: "notified_reminder",
                source_date: "2026-12-05T00:00:00Z",
                processed_at: "2026-12-05T01:00:00Z",
            },
            {
                id: "rem-legacy",
                owner: "PY",
                parser_id: "notified_reminder",
                channel: "gmail",
                status: "notified_reminder",
                source_date: "2026-12-05T00:00:00Z",
                processed_at: "2026-12-05T01:00:00Z",
            },
        ];

        const sanitized = sanitizeIngestionAnomalies(rows);
        assert.equal(sanitized.length, 2);
        assert.match(sanitized[0].label, /國泰世華/);
        assert.notEqual(sanitized[0].label, "自動化帳單來源");
        assert.match(sanitized[0].action_hint, /國泰世華|信箱/);
        assert.notEqual(sanitized[1].label, "自動化帳單來源");
        assert.notEqual(sanitized[1].label, "notified_reminder");
        assert.ok(sanitized[1].action_hint.trim().length > 0);
    });

    it("suppresses notified_reminder for an owner when resolvedLocalDocs has newer fubon_cc_local processed row", () => {
        const rows = [
            {
                id: "rem-kigo-old",
                owner: "Kigo",
                parser_id: "fubon_cc_local",
                channel: "gmail",
                status: "notified_reminder",
                source_date: "2026-12-01T09:00:00Z",
                processed_at: "2026-12-01T10:00:00Z",
            },
            {
                id: "rem-py-pending",
                owner: "PY",
                parser_id: "fubon_cc_local",
                channel: "gmail",
                status: "notified_reminder",
                source_date: "2026-12-06T09:00:00Z",
                processed_at: "2026-12-06T10:00:00Z",
            },
            {
                id: "rem-kigo-newer",
                owner: "Kigo",
                parser_id: "fubon_cc_local",
                channel: "gmail",
                status: "notified_reminder",
                source_date: "2026-12-10T09:00:00Z",
                processed_at: "2026-12-10T10:00:00Z",
            },
        ];

        const resolvedLocalDocs = [
            { owner: "Kigo", processed_at: "2026-12-03T12:00:00Z" },
            { owner: "PY", processed_at: "2026-12-05T12:00:00Z" },
        ];

        const result = sanitizeIngestionAnomalies(rows, resolvedLocalDocs);
        assert.deepEqual(
            result.map((r) => r.id),
            ["rem-py-pending", "rem-kigo-newer"]
        );
    });
});

describe("sanitizeExpenseUpdatePayload", () => {
    it("converts empty UUID strings to null and syncs project_label when goal_id is provided", () => {
        const cleared = sanitizeExpenseUpdatePayload({
            goal_id: "",
            category_id: "",
            is_reviewed: true,
        });
        assert.equal(cleared.goal_id, null);
        assert.equal(cleared.category_id, null);
        assert.equal(cleared.project_label, "general");
        assert.equal(cleared.is_reviewed, true);

        const assigned = sanitizeExpenseUpdatePayload({
            goal_id: "goal-uuid-1",
            category_id: "cat-uuid-1",
        });
        assert.equal(assigned.goal_id, "goal-uuid-1");
        assert.equal(assigned.category_id, "cat-uuid-1");
        assert.equal(assigned.project_label, "goal");
    });

    it("does not overwrite project_label when goal_id is absent and validates amount when present", () => {
        const withoutGoal = sanitizeExpenseUpdatePayload({
            store_name: "Demo Store",
            amount: "-450",
        });
        assert.equal(withoutGoal.amount, -450);
        assert.equal("project_label" in withoutGoal, false);

        assert.throws(
            () => sanitizeExpenseUpdatePayload({ amount: 0 }),
            /不可為 0/
        );
        assert.throws(
            () => sanitizeExpenseUpdatePayload({ amount: "0" }),
            /不可為 0/
        );
    });
});

describe("getClassificationMethodHint", () => {
    it("maps pipeline classification methods including rules_yaml, gemini_batch, and recurring_rule", () => {
        assert.equal(getClassificationMethodHint("rules_yaml"), "規則");
        assert.equal(getClassificationMethodHint("rule"), "規則");
        assert.equal(getClassificationMethodHint("rules"), "規則");
        assert.equal(getClassificationMethodHint("gemini_batch"), "AI");
        assert.equal(getClassificationMethodHint("gemini"), "AI");
        assert.equal(getClassificationMethodHint("llm"), "AI");
        assert.equal(getClassificationMethodHint("ai"), "AI");
        assert.equal(getClassificationMethodHint("recurring_rule"), "固定週期");
        assert.equal(getClassificationMethodHint("recurring"), "固定週期");
        assert.equal(getClassificationMethodHint(undefined), null);
        assert.equal(getClassificationMethodHint("unknown"), null);
    });
});
