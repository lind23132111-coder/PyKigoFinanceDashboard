# Changelog

All notable changes to PyKigoFinanceDashboard are documented in this file.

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
