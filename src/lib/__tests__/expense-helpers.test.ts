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
    resolveSettlementStartDate,
    computeSplitSettlementMetrics,
    buildSettlementSummaryPayload,
    buildSettlementBreakdown,
    resolveSettlementHistoryView,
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
            "hsbc_cc_local",
            "hsbc_stmt",
            "taishin_cc_stmt",
            "taishin_bank_stmt",
            "taishin_richart_xls",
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

describe("AA settlement all-time & optional range helpers", () => {
    it("resolves null (all-time) by default and validates explicit ISO start dates", () => {
        assert.equal(resolveSettlementStartDate(), null);
        assert.equal(resolveSettlementStartDate(null), null);
        assert.equal(resolveSettlementStartDate("   "), null);
        assert.equal(resolveSettlementStartDate("2026-05-15"), "2026-05-15");
        assert.equal(resolveSettlementStartDate(" 2026-04-01 "), "2026-04-01");
        assert.throws(() => resolveSettlementStartDate("2026/04/01"), /無效起始日期/);
        assert.throws(() => resolveSettlementStartDate("not-a-date"), /無效起始日期/);
    });

    it("includes 2025, Q1, and post-April expenses and all settlements by default (all-time)", () => {
        const result = computeSplitSettlementMetrics(
            [
                // 2025 & Q1 (must be included by default!)
                { date: "2025-12-31", amount: 50000, paid_by: "PY", paid_for: "Both", is_reviewed: true, is_dismissed: false },
                { date: "2026-03-31", amount: 10000, paid_by: "Kigo", paid_for: "Both", is_reviewed: true, is_dismissed: false },
                // Post-April
                { date: "2026-04-01", amount: 2000, paid_by: "PY", paid_for: "Both", is_reviewed: true, is_dismissed: false },
                { date: "2026-04-10", amount: 46000, paid_by: "Kigo", paid_for: "Both", is_reviewed: true, is_dismissed: false },
                { date: "2026-07-19", amount: 6000, paid_by: "Kigo", paid_for: "PY", is_reviewed: true, is_dismissed: false },
                { date: "2026-09-16", amount: 3980, paid_by: "PY", paid_for: "Kigo", is_reviewed: true, is_dismissed: false },
                // Refund (negative amount reduces credit/debit)
                { date: "2026-08-01", amount: -1000, paid_by: "PY", paid_for: "Both", is_reviewed: true, is_dismissed: false },
                // Personal / shared pool (0 AA)
                { date: "2026-05-01", amount: 9000, paid_by: "PY", paid_for: "PY", is_reviewed: true, is_dismissed: false },
                { date: "2026-05-02", amount: 8000, paid_by: "Kigo", paid_for: "Kigo", is_reviewed: true, is_dismissed: false },
                { date: "2026-05-03", amount: 7000, paid_by: "Both", paid_for: "Both", is_reviewed: true, is_dismissed: false },
                // Dismissed & unreviewed (excluded)
                { date: "2026-06-01", amount: 5000, paid_by: "PY", paid_for: "Kigo", is_reviewed: true, is_dismissed: true },
                { date: "2026-06-02", amount: 5000, paid_by: "Kigo", paid_for: "PY", is_reviewed: false, is_dismissed: false },
            ],
            [
                { settlement_date: "2025-11-10", amount: 30000, payer: "PY", payee: "Kigo" },
                { settlement_date: "2026-03-19", amount: 50000, payer: "PY", payee: "Kigo" },
                { settlement_date: "2026-04-01", amount: 10000, payer: "PY", payee: "Kigo" },
            ]
        );

        // py_credit = 50000*0.5 + 2000*0.5 + 3980 + (-1000)*0.5 = 25000 + 1000 + 3980 - 500 = 29480
        // py_debit  = 10000*0.5 + 46000*0.5 + 6000 = 5000 + 23000 + 6000 = 34000
        // base_balance = 29480 - 34000 = -4520
        // settled_by_py = 30000 + 50000 + 10000 = 90000 -> net_balance = 85480
        assert.equal(result.cutover_date, null);
        assert.equal(result.py_credit, 29480);
        assert.equal(result.py_debit, 34000);
        assert.equal(result.base_balance, -4520);
        assert.equal(result.settled_total, 90000);
        assert.equal(result.net_balance, 85480);
        assert.equal(result.abs_balance, 85480);
        assert.equal(result.summary, "Kigo 應給付 PY");
        assert.equal(result.balance_status, "待結算");
    });

    it("still supports an explicit optional startDate range filter", () => {
        const result = computeSplitSettlementMetrics(
            [
                { date: "2026-03-31", amount: 10000, paid_by: "Kigo", paid_for: "Both", is_reviewed: true, is_dismissed: false },
                { date: "2026-04-01", amount: 2000, paid_by: "PY", paid_for: "Both", is_reviewed: true, is_dismissed: false },
            ],
            [
                { settlement_date: "2026-03-19", amount: 50000, payer: "PY", payee: "Kigo" },
                { settlement_date: "2026-04-01", amount: 1000, payer: "Kigo", payee: "PY" },
            ],
            { startDate: "2026-04-01" }
        );
        assert.equal(result.cutover_date, "2026-04-01");
        assert.equal(result.py_credit, 1000);
        assert.equal(result.py_debit, 0);
        assert.equal(result.net_balance, 0);
        assert.equal(result.balance_status, "已結清");
    });

    it("handles empty inputs, balanced zero state, and English localization", () => {
        const empty = computeSplitSettlementMetrics([], [], { lang: "en" });
        assert.equal(empty.net_balance, 0);
        assert.equal(empty.abs_balance, 0);
        assert.equal(empty.summary, "Balanced (No Debt)");
        assert.equal(empty.balance_status, "Settled");
        assert.equal(empty.cutover_date, null);

        const payload = buildSettlementSummaryPayload(
            { py_credit: 5000, py_debit: 2000, settled_by_py: 0, settled_by_kigo: 1000 },
            { lang: "en" }
        );
        assert.equal(payload.cutover_date, null);
        assert.equal(payload.base_balance, 3000);
        assert.equal(payload.net_balance, 2000);
        assert.equal(payload.abs_balance, 2000);
        assert.equal(payload.summary, "Kigo owes PY");
        assert.equal(payload.balance_status, "Pending");
    });
});

describe("resolveSettlementHistoryView", () => {
    const sampleHistory = [
        { id: "s1", settlement_date: "2026-03-19", amount: 50000, payer: "PY", payee: "Kigo", project_label: "all", goal_id: null },
        { id: "s2", settlement_date: "2026-01-12", amount: 30000, payer: "PY", payee: "Kigo", project_label: "all", goal_id: null },
        { id: "s3", settlement_date: "2026-05-01", amount: 12000, payer: "Kigo", payee: "PY", project_label: "all", goal_id: "goal-trip" },
    ];

    it("returns full history on the 'all' tab without scoped toggle", () => {
        const view = resolveSettlementHistoryView(sampleHistory, "all");
        assert.equal(view.isScopedTab, false);
        assert.equal(view.allItems.length, 3);
        assert.equal(view.allLedgerItems.length, 2);
        assert.equal(view.defaultScope, "all");
    });

    it("defaults to all-ledger settlements on a non-'all' tab when tab has no dedicated settlements", () => {
        const view = resolveSettlementHistoryView(sampleHistory, "general");
        assert.equal(view.isScopedTab, true);
        assert.deepEqual(view.scopedItems, []);
        assert.deepEqual(view.allLedgerItems.map((s) => s.id), ["s1", "s2"]);
        assert.equal(view.defaultScope, "all");
    });

    it("defaults to tab-scoped settlements when a goal tab has matching records", () => {
        const view = resolveSettlementHistoryView(sampleHistory, "goal-trip");
        assert.equal(view.isScopedTab, true);
        assert.deepEqual(view.scopedItems.map((s) => s.id), ["s3"]);
        assert.deepEqual(view.allLedgerItems.map((s) => s.id), ["s1", "s2"]);
        assert.equal(view.defaultScope, "tab");
    });

    it("handles empty history edge case gracefully", () => {
        const view = resolveSettlementHistoryView([], "general");
        assert.equal(view.isScopedTab, true);
        assert.deepEqual(view.scopedItems, []);
        assert.deepEqual(view.allLedgerItems, []);
        assert.equal(view.defaultScope, "tab");
    });
});

describe("buildSettlementBreakdown & computeSplitSettlementMetrics breakdown", () => {
    it("reconciles shared 50%, direct 100%, personal 0%, settlements, and per-year totals to zero discrepancy", () => {
        const result = computeSplitSettlementMetrics(
            [
                { date: "2025-11-10", amount: 10000, paid_by: "Kigo", paid_for: "Both", is_reviewed: true, is_dismissed: false },
                { date: "2025-12-01", amount: 2000, paid_by: "PY", paid_for: "Kigo", is_reviewed: true, is_dismissed: false },
                { date: "2026-04-05", amount: 6000, paid_by: "PY", paid_for: "Both", is_reviewed: true, is_dismissed: false },
                { date: "2026-05-01", amount: 1500, paid_by: "Kigo", paid_for: "PY", is_reviewed: true, is_dismissed: false },
                { date: "2026-05-02", amount: 4000, paid_by: "PY", paid_for: "PY", is_reviewed: true, is_dismissed: false },
                { date: "2026-05-03", amount: 3000, paid_by: "Kigo", paid_for: "Kigo", is_reviewed: true, is_dismissed: false },
                // Excluded rows (must not leak into breakdown)
                { date: "2026-06-01", amount: 9999, paid_by: "PY", paid_for: "Both", is_reviewed: false, is_dismissed: false },
                { date: "2026-06-02", amount: 8888, paid_by: "Kigo", paid_for: "Both", is_reviewed: true, is_dismissed: true },
            ],
            [
                { settlement_date: "2026-01-15", amount: 1000, payer: "PY", payee: "Kigo" },
                { settlement_date: "2026-06-15", amount: 500, payer: "Kigo", payee: "PY" },
            ]
        );

        assert.ok(result.breakdown, "Expected breakdown to be populated");
        const bd = result.breakdown;
        assert.equal(bd.pairs.py_both_raw, 6000);
        assert.equal(bd.pairs.py_kigo_raw, 2000);
        assert.equal(bd.pairs.py_py_raw, 4000);
        assert.equal(bd.pairs.kigo_both_raw, 10000);
        assert.equal(bd.pairs.kigo_py_raw, 1500);
        assert.equal(bd.pairs.kigo_kigo_raw, 3000);

        assert.equal(bd.py_both_credit, 3000);
        assert.equal(bd.py_kigo_credit, 2000);
        assert.equal(bd.kigo_both_debit, 5000);
        assert.equal(bd.kigo_py_debit, 1500);
        assert.equal(bd.shared_total, 16000);
        assert.equal(bd.direct_total, 3500);
        assert.equal(bd.personal_total, 7000);
        assert.equal(bd.all_time_raw_total, 26500);
        assert.equal(bd.reviewed_count, 6);
        assert.equal(bd.settled_by_py, 1000);
        assert.equal(bd.settled_by_kigo, 500);
        assert.equal(bd.settlement_count, 2);

        // Exact identity check against summary totals
        assert.equal(bd.py_both_credit + bd.py_kigo_credit, result.py_credit);
        assert.equal(bd.kigo_both_debit + bd.kigo_py_debit, result.py_debit);
        assert.equal(bd.shared_total + bd.direct_total + bd.personal_total, bd.all_time_raw_total);

        // Per-year breakdown ordered ascending by year
        assert.equal(bd.by_year.length, 2);
        assert.deepEqual(bd.by_year[0], {
            year: 2025,
            raw_total: 12000,
            py_credit: 2000,
            py_debit: 5000,
            net_diff: -3000,
            count: 2,
        });
        assert.deepEqual(bd.by_year[1], {
            year: 2026,
            raw_total: 14500,
            py_credit: 3000,
            py_debit: 1500,
            net_diff: 1500,
            count: 4,
        });
    });

    it("handles empty/null raw RPC breakdown input cleanly without NaN", () => {
        const empty = buildSettlementBreakdown(null);
        assert.equal(empty, null);

        const zero = buildSettlementBreakdown({
            pairs: {},
            by_year: [],
            settled_by_py: 0,
            settled_by_kigo: 0,
            settlement_count: 0,
            reviewed_count: 0,
        });
        assert.ok(zero);
        assert.equal(zero.all_time_raw_total, 0);
        assert.equal(zero.personal_total, 0);
        assert.equal(zero.py_both_credit, 0);
        assert.deepEqual(zero.by_year, []);
    });
});
