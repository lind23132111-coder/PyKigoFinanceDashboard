# EGM Drift Report: `docs/designs/auto-bookkeeping-pipeline.md`

- **Audit Date**: 2026-12-14 (Fresh-Context Goldfish Audit via `egm-codebase-details`)
- **Target Document**: [auto-bookkeeping-pipeline.md](../designs/auto-bookkeeping-pipeline.md) (v2, dated 2026-12-11, marked `準備進入實作`)
- **Audited Codebase Scope**: `src/`, `ingest/`, `ingest/config/`, `supabase/migrations/`, `supabase/scripts/`, `vercel.json`
- **Summary**: The design document reflects the pre-implementation v2/V3 plan, whereas the codebase has completed Phases 0–2 and shipped **V4 Recurring Bills**, **V5 Classification Rules & Conservative Auto-Lock**, **V5.1 Counterparty Monthly Aggregation & `card_funding`**, **2026-04-01 AA & Automation Cutover (`get_split_settlement_summary_v2`)**, **real-bank parser hardenings**, and **major reconciliation upgrades**. **4 CRITICAL contradictions** exist between the spec and current behavior.

---

## CRITICAL — Direct Contradictions with Production Code

### C1. Non-Goal Contradiction: "不自動設 `is_reviewed = true`" vs. V5 Conservative Auto-Lock
- **Doc**: `docs/designs/auto-bookkeeping-pipeline.md:33` (`❌ 不自動設 is_reviewed = true`), `L62`, `L401`, `L420-428` (and stale lines in `README.md:123,128` and `ingest/README.md:13`).
- **Code**:
  - `supabase/migrations/20261213_classification_rules_v5.sql:10-44, 118, 153-160` & `supabase/migrations/20261213_reconcile_store_name_upgrade.sql:76, 116-123, 219, 259-266`: `public.classification_rules` + updated `ingest_source_batch()` honoring `is_reviewed` / `auto_approve`.
  - `ingest/src/finance_ingest/auto_lock.py:13-71, 283-467`: Conservative Auto-Lock (`NT$3,000` cap, cap-exempt `{"居住維護", "水電瓦斯", "房貸"}`, confirmed recurring `<= 1.5x`, unanimous item rules for multi-category stores; hard blocks on refunds `<= 0`, duplicates, dismissed, opaque bank debits, and `gemini_batch`).
  - `ingest/src/finance_ingest/auto_lock.py:470-557`, `src/lib/rules-helpers.ts:136-359`, `src/app/actions/rules.ts:47-109, 178-353`: Dual-track learning (`lockMerchantRule` + automatic promotion after `>= 2` identical human reviews).
  - `ingest/src/finance_ingest/cli.py` (`apply-rules --seed --learn`), `src/components/expenses/ClassificationRulesPanel.tsx`, `src/components/expenses/ExpenseGroups.tsx`.
- **Action**: Replace Non-Goal #5 with the Conservative Auto-Lock Policy; update `docs/designs/auto-bookkeeping-pipeline.md`, `README.md`, and `ingest/README.md`.

### C2. Shared Mortgage Contradiction: Whitelist Filtering vs. `role: "mortgage"` Bypass
- **Doc**: `docs/designs/auto-bookkeeping-pipeline.md:140, 483, 623` lists `中國信託房貸扣款戶` inside own-account transfer exclusion whitelist and omits `role` / `prefix`.
- **Code**:
  - `ingest/config/accounts.yaml` & `ingest/config/accounts.example.yaml:32`: Marks shared mortgage loan account with `role: "mortgage"` (and adds `prefix` for masked accounts).
  - `ingest/src/finance_ingest/config.py:12-18, 70-77` & `transfer_filter.py:44-49, 67-74`: Explicitly skips `acc.role == "mortgage"` so shared mortgage transfers are **retained as real housing expenses** rather than silently dropped.
- **Action**: Update §4.3, §8.4, and Appendix A to document `OwnAccount.role` (`checking` vs `mortgage`) and `OwnAccount.prefix`.

### C3. 2026-04-01 AA & Automation Cutover (`get_split_settlement_summary_v2`) & `paid_by` Constraint Drift
- **Doc**: `docs/designs/auto-bookkeeping-pipeline.md:261` shows `CHECK (paid_by IN ('Kigo', 'PY'))`; `L315-347, 510` assumes all-time AA aggregation without a cutover date.
- **Code**:
  - `supabase/migrations/20261211_auto_bookkeeping_v3.sql:60`: Constrains `CHECK (paid_by IN ('Kigo', 'PY', 'Both'))` for legacy rows.
  - `supabase/migrations/20261214_aa_cutover_20260401.sql:17-81` & `supabase/scripts/sync_dev_schema_v3.sql:165-229`: Adds `get_split_settlement_summary_v2(..., p_start_date DEFAULT DATE '2026-04-01')` and delegates v1 to v2.
  - `src/lib/expense-helpers.ts:363-507`, `src/app/actions/expenses.ts:407-487`, `src/components/expenses/SettlementSummary.tsx:52-56, 181-185`: Enforces `AA_SETTLEMENT_CUTOVER_DATE = "2026-04-01"` and labels pre-April settlements read-only history.
  - `ingest/src/finance_ingest/cli.py:86, 382, 406-416, 1549`: Enforces `DEFAULT_CUTOVER_DATE = "2026-04-01"` (`--cutover-date`) across Gmail, local folder, and recurring channels.
- **Action**: Fix `expenses_paid_by_valid` in §7.2; document the 2026-04-01 AA & ingestion cutover across §7.2, §10, and §11.2.

### C4. `dev` / `public` Schema Parity Drift
- **Doc**: `docs/designs/auto-bookkeeping-pipeline.md:26, 58, 227-233` claims full `dev`/`public` parity via V3 scripts.
- **Code**: 6 migrations now exist (`v3`, `v4`, `v5`, `v5_1`, `reconcile_store_name_upgrade`, `20261214_aa_cutover_20260401`); `supabase/scripts/sync_dev_schema_v3.sql` still has V3 `dev.ingest_source_batch` and legacy `'交通機票'`/`'水電瓦斯'` seeds, and `sync_dev_schema_v4.sql` lacks `'card_funding'` (while `supabase/sync_dev_schema_v5.sql` and `sync_dev_schema_v5_1.sql` live directly under `supabase/` rather than `supabase/scripts/`).
- **Action**: Add a Migration Ledger table in §7 and consolidate `dev` sync scripts under `supabase/scripts/`.

---

## HIGH — Major Implemented Features Missing from the Design Doc

- **H1. V4 Recurring Bills & V5.1 `card_funding`**: `recurring_bills` table (`20261213_recurring_bills_v4.sql`, `20261213_recurring_card_funding_v5_1.sql`), `recurring_detector.py` (`bank:*tail4` cross-owner monthly aggregation, YTD telemetry, `CARD_FUNDING_MEMO_RE` exclusion), `detect-recurring` CLI, `RecurringBillsPanel.tsx`.
- **H2. Reconciliation Engine Upgrades**: Uber Eats 3-way split (`reconciler.py`), placeholder `new_store_name` in-place upgrade (`reconciler.py`, `20261213_reconcile_store_name_upgrade.sql`), HSBC English `realtime_auth` ↔ Chinese `installment_offer` dedup, Taiwan merchant canonicalization + same-day unique fallback, `cc_instant` → `invoice_only` backfill support, SC `/Type3` `skipped_transfer_ref` cross-dedup, and hardened Defense 4 (`_find_weak_duplicate` guards).
- **H3. Real-Bank Parser Hardening**: HSBC inline `<新臺幣 TWD>` online alerts & `hsbc_alert_kind`; SC failed/setup-only transfer filter & `/Type3` PDF; Taishin multiline remark boundary & dateless fees; SinoPac real `MM/DD` CC/bank layout & dash installments; DBS/Cathay/Landbank real layouts.
- **H4. Frontend Architecture Upgrades**: Batched `getExpensesPageBundle()`, server-only `PipelineAnomalyBanner` (`supabase-admin.ts`), 3-tab `/expenses` UI, `useDeferredValue` + 30-item infinite scroll, and `vercel.json` `syd1` pinning.

---

## MEDIUM & LOW — Hygiene & Follow-Up

- **M1**: CLI now ships 7 subcommands (adding `detect-recurring`, `apply-rules`), `--cutover-date`/`--until`, auto-derived Keychain passwords, and sequential throttled `gws_client.py` (`0.15s` delay).
- **M2**: Category rename `水電瓦斯` → `居住維護`; expanded 14 aliases / 19 multi-category stores / 7 rules in `rules.yaml`; multi-layer V5 classifier.
- **M3**: Added modules (`config.py`, `router.py`, `recurring_detector.py`, `auto_lock.py`), `sb_secret_*` auth support, expanded router exclusions.
- **L1–L4**: Bump design doc from `v2 (準備進入實作)` to `v3 (As-Built Architecture)`; remove deleted legacy references (`ReviewItem.tsx`, `ai-inbox.ts`, `einvoice.ts`); fix `_run_recurring_for_owner` `cutover_date` forwarding; refresh `README.md` and `ingest/README.md` auto-lock notes.
