# Changelog

All notable changes to PyKigoFinanceDashboard are documented in this file.

## [2.1.0] - 2026-12-14

### Added
- **System-Level `2026-04-01` AA & Automation Cutover**:
  - New SQL migration `20261214_aa_cutover_20260401.sql` introducing `public.get_split_settlement_summary_v2(p_project_label, p_goal_id, p_start_date DEFAULT DATE '2026-04-01')` with explicit `SET search_path` and backwards-compatible delegation from 2-arg `get_split_settlement_summary()`.
  - Shared TypeScript cutover helpers (`AA_SETTLEMENT_CUTOVER_DATE`, `resolveSettlementStartDate`, `computeSplitSettlementMetrics`, `buildSettlementSummaryPayload`) in `src/lib/expense-helpers.ts` with unit tests.
  - UI cutover badge (`AA 起算：2026-04-01（3 月底前已結清）`), `balance_status` parity, and pre-April historical settlement badges in `SettlementSummary.tsx`.
  - Default `--cutover-date 2026-04-01` enforcement across Gmail, local folder, and recurring ingestion channels in `ingest/src/finance_ingest/cli.py`.
- **EGM Architecture & Audit Documentation**:
  - Bootstrapped directory-level `README.md` guides (`docs/README.md`, `src/README.md`, `supabase/README.md`) and recorded an independent EGM drift report (`docs/audits/egm-drift-report-2026-12-14.md`) and anonymized pipeline postmortem (`docs/audits/2026-reconciliation.md`).

### Fixed
- **Reconciliation Engine (`ingest/src/finance_ingest/reconciler.py`)**:
  - Hardened `_find_weak_duplicate` to prevent false duplicate flags on non-mergeable fees, distinct installment periods (`01/12` vs `02/12`, `6-1期` vs `6-2期`), distinct billing periods/dates on monthly statements, and unrelated concrete merchants.
  - Added 3-way delivery-platform e-invoice split reconciliation (`restaurant + 優食台灣 fee == CC total ±1 TWD`) and solo platform-fee reconciliation.
  - Added `known_einvoice_ids` (including dismissed rows) lookup in `supabase_repo.py` to prevent unique-constraint conflicts on re-runs.
  - Added bidirectional HSBC sibling alert deduplication (including `±1 TWD` FX rounding, generic `網路`/`網路刷卡` placeholders, and ASCII→CJK merchant upgrades) plus `cc_instant` → `invoice_only` backfill reconciliation.
- **Bank Parsers & Transfer Filter (`ingest/src/finance_ingest/`)**:
  - `parsers/sc.py`: Filtered out failed (`交易失敗` / insufficient balance) and schedule-setup-only (`預約成功`) transfer emails.
  - `parsers/hsbc.py`: Preserved inline `<新臺幣 TWD>` pseudo-tags on `網路消費` alerts and tagged `hsbc_alert_kind` (`realtime_auth` vs `installment_offer`).
  - `parsers/taishin.py`: Fixed multiline bank PDF remark boundaries (`TAISHIN_NEW_REMARK_RE`, `prev_row_got_tail`) and added `數位跨行` counterparty extraction.
  - `config.py` & `transfer_filter.py`: Added `OwnAccount.role = "mortgage"` bypass so shared mortgage transfers are retained as housing outflows, and broadened `CARD_PAYMENT_RE` to filter bare bank credit card names.

## [2.0.0] - 2026-12-13

### Added
- **Local-First Automated Bookkeeping Pipeline (`ingest/`)**:
  - Python CLI (`finance-ingest`) supporting `setup-keychain` (with automatic Taiwan bank PDF password derivation), `audit-gmail`, `run`, `status`, `replay`, and `detect-recurring`.
  - Dual-profile read-only `gws` Gmail client (`gws-kigo` / `gws-py`) with throttling, backoff, and zero-disk in-memory PDF decryption via macOS Keychain (`keyring`).
  - Verified parsers tuned against real Taiwan bank statements: MOF e-invoice CSV, SinoPac (instant/DAWHO/autodebit/CC PDF/Bank PDF), HSBC (instant/banking PDF), Taishin (CC PDF/Bank PDF), Standard Chartered (transfer/scheduled transfer/Bank PDF/CC PDF), DBS (CC PDF), Cathay United (CC PDF), Land Bank (digital savings PDF), Fubon local inbox (`local_inbox_dir` with SHA-256 deduplication), and CTBC mortgage recurring rules + event alerts.
  - Bidirectional hybrid reconciliation engine (`cc_instant` / `bank_tx` ↔ `cc_stmt` / `bank_stmt` ↔ `mof_einvoice`) with Taiwan merchant canonicalization, exact same-day 1-to-1 legal-vs-brand matching, SC transfer cross-deduplication, and rule + Gemini batch classification.
  - macOS `launchd` daily schedule template (09:00 & 21:00), install/status scripts, non-blocking lockfile, and `health.json` observability.
- **Fixed / Recurring Bills V4 (`recurring_bills` + `/expenses` Fixed Bills Tab)**:
  - V4 SQL migrations (`public` + `dev`) creating `recurring_bills` with candidate review workflow (`candidate` / `confirmed` / `paused` / `dismissed`), frequency grouping (`monthly` / `bimonthly` / `quarterly` / `semiannual` / `annual`), housing-transfer isolation (`housing_transfer` / `living` / `installment`), monthly amortization KPIs, and overdue reminders.
- **`/expenses` Review & Observability Upgrades**:
  - Negative refund/cashback support (`amount <> 0`), RPC-backed split settlement aggregation (`get_split_settlement_summary`), atomic ingestion RPC (`ingest_source_batch`), PII-safe Server Action anomaly banner (`<PipelineAnomalyBanner />`), card detail pills (`last4`, `fx_original`, installments, classification hints), and SWR cache-bypassed bulk confirmation.

### Security
- Locked `ingestion_sources`, `expense_source_links`, and `ingest_source_batch()` to `service_role` only (`REVOKE ALL FROM PUBLIC, anon, authenticated`).
- Enforced server-only `supabase-admin.ts` for anomaly aggregation, kept `ingest/config/accounts.yaml` gitignored, and verified zero PII/credentials across all commits and tests.
