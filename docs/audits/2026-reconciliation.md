# 2026 Bookkeeping Audit & Pipeline Hardening Postmortem

- **Date**: 2026-12-14
- **Scope**: AA settlement cutover architecture (`supabase/`, `src/`), automated ingestion pipeline root-cause fixes (`ingest/`), and verification discipline.
- **Privacy Notice**: All actual household transaction ledgers, personal amounts, row UUIDs, and account identifiers are kept strictly off-repo in private encrypted backups. This public governance record documents architectural policies and technical root-cause fixes only.

---

## 1. Accounting & Automation Cutover Policies (`2026-04-01`)

Following an independent reconciliation of the 2026 ledger, two permanent system-level policies were codified across SQL, Next.js Server Actions, UI, and the local Python ingestion CLI:

1. **System-Level AA Settlement Cutover (`2026-04-01`)**:
   - Pre-`2026-04-01` expenses and settlements were manually reconciled and settled, and are preserved read-only for historical reporting without distorting ongoing AA split balances.
   - `public.get_split_settlement_summary_v2(p_project_label, p_goal_id, p_start_date DEFAULT DATE '2026-04-01')` aggregates only `expenses.date >= p_start_date` and `settlements.settlement_date >= p_start_date`.
   - The legacy 2-arg `public.get_split_settlement_summary()` delegates in-place to `_v2(..., DATE '2026-04-01')` without `DROP FUNCTION` or PostgREST overload ambiguity.
   - `SettlementSummary.tsx` surfaces the active cutover date badge (`AA 起算：2026-04-01`) and tags pre-cutover rows in the settlement history modal as read-only settled history.
2. **Ingestion Automation Cutover (`2026-04-01`)**:
   - `finance-ingest run` defaults to `--cutover-date 2026-04-01` across Gmail, local folder, and recurring channels (pass `--cutover-date ""` to override explicitly), preventing historical PDFs from retroactively duplicating manually reconciled Q1 entries.

---

## 2. Root-Cause Pipeline & Application Fixes (TDD)

| # | Bug Class | Affected File(s) | Root Cause & Fix |
| :---: | :--- | :--- | :--- |
| 1 | Defense 4 False Dismissals | `ingest/src/finance_ingest/reconciler.py` | `_find_weak_duplicate` previously matched solely on `±2 days` and `±1 TWD`, falsely flagging recurring monthly installments, FX fees, adjacent-day statement charges, and unrelated concrete merchants. Added guards for `NON_MERGEABLE_FEE_RE`, normalized installment indices (`01/12`, `6-1期` → `1/6`), distinct billing periods/dates on authoritative statements, and low-similarity concrete merchants (`< 35.0`). |
| 2 | Failed / Setup-Only Bank Transfer Emails | `ingest/src/finance_ingest/parsers/sc.py` | `parse_sc_transfer_tx_html` parsed failed insufficient-balance notices (`交易失敗` / `Your transaction has NOT been made`) and schedule-registration emails (`預約成功` without `交易成功`) as completed transfers. Added explicit status rejection filters. |
| 3 | Shared Mortgage Silent Drop & Card-Pay Filter | `ingest/src/finance_ingest/config.py`, `transfer_filter.py`, `accounts.example.yaml` | Listing a shared mortgage loan account in `own_accounts` caused `transfer_filter.py` to silently drop monthly mortgage payments as internal self-transfers; `CARD_PAYMENT_RE` also missed bare bank credit card names. Added `OwnAccount.role` (`"checking"` vs `"mortgage"`) bypass and broadened `CARD_PAYMENT_RE`. |
| 4 | Multi-Alert Online Card Parsing & Dedup | `ingest/src/finance_ingest/parsers/hsbc.py`, `reconciler.py` | Real-time online card alerts with inline `<新臺幣 TWD>` pseudo-tags (no comma/label separator) were stripped by BeautifulSoup; sibling realtime English POS alerts and delayed Chinese installment offers duplicated each other (including `±1 TWD` FX rounding and generic `網路`/`網路刷卡` placeholders). Fixed pseudo-tag escaping, added `hsbc_alert_kind`, expanded `GENERIC_PLACEHOLDER_RE`, enabled bidirectional `cc_instant` sibling reconciliation (upgrading ASCII/generic names to CJK), and added backfill `cc_instant` → `invoice_only` matching. |
| 5 | Multiline Bank PDF Remark Bleed | `ingest/src/finance_ingest/parsers/taishin.py` | In consolidated bank PDFs, a second continuation line starting the next row's remark (`數位跨行...`) was appended onto the previous row unless it began with `"ATM "`. Added `TAISHIN_NEW_REMARK_RE`, `prev_row_got_tail` tracking, and `數位跨行` counterparty extraction. |
| 6 | Delivery Platform 3-Way Invoice Splits, Dismissed E-Invoices & Cutover | `ingest/src/finance_ingest/reconciler.py`, `supabase_repo.py`, `cli.py` | Delivery platforms issue separate restaurant and platform-fee e-invoices whose sum equals a single credit card charge, creating duplicate expenses. Added 3-way split reconciliation (`restaurant + platform_fee == CC ±1 TWD`, `dd <= 1`) plus solo platform-fee reconciliation; added `known_einvoice_ids` (including dismissed rows) to prevent unique-constraint re-insertion errors; added `DEFAULT_CUTOVER_DATE = "2026-04-01"`. |

---

## 3. Verification & Rollback Readiness

- **Frontend / AA Cutover**: `node --test src/lib/__tests__/*.test.ts` (`34/34` pass), `npx tsc --noEmit` (exit `0`), `npm run build` (exit `0`).
- **Ingestion Pipeline**: `cd ingest && .venv/bin/pytest -q` (`89/89` pass, 100% synthetic anonymized fixtures).
- **Database Rollback**: Migration `20261214_aa_cutover_20260401.sql` is additive/in-place (`CREATE OR REPLACE FUNCTION`, zero `DROP` statements); rolling back the AA cutover date only requires passing an explicit `p_start_date` or reverting the SQL function definition.
