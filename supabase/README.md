# Database Schema, Migrations & RPCs (`supabase/`)

PostgreSQL schema definitions, sequential migrations, and `dev`/`public` sandbox scripts for **PyKigoFinanceDashboard**.

## Migration Ledger (`supabase/migrations/`)

| File | Version / Milestone | Key Changes |
| :--- | :--- | :--- |
| `20260308061803_create_strategy_notes_table.sql` | V1 | `strategy_notes` table for investment strategy notes |
| `20260308074600_v1_2_planning_features.sql` | V1.2 | Financial goals & planning tables |
| `20260309_phase2_expenses_v2.sql` | V2 | `expenses` & `expense_categories` tables |
| `20260310_add_is_duplicate_to_expenses.sql` | V2.1 | Adds `is_duplicate` flag to `expenses` |
| `20260310_add_settlements.sql` | V2.2 | `settlements` table for couple AA settlement history |
| `20261211_auto_bookkeeping_v3.sql` | V3 | Removes `amount >= 0` check (allows refunds), adds `is_dismissed`, `reconciliation_status`, `ingestion_sources`, `expense_source_links` (`service_role` RLS), `get_split_settlement_summary()`, and atomic `ingest_source_batch()` RPC |
| `20261213_recurring_bills_v4.sql` | V4 | `recurring_bills` table (`housing_transfer`, `living`, `installment`; cadences & telemetry) |
| `20261213_classification_rules_v5.sql` | V5 | `classification_rules` table + V5 conservative auto-lock support inside `ingest_source_batch()` |
| `20261213_recurring_card_funding_v5_1.sql` | V5.1 | Extends `recurring_bills.bill_group` check constraint with `'card_funding'` |
| `20261213_reconcile_store_name_upgrade.sql` | V5.2 | Upgrades `ingest_source_batch()` (`public` & `dev`) to support in-place `new_store_name` replacement for generic placeholders (`is_reviewed = FALSE`) |
| `20261214_aa_cutover_20260401.sql` | V5.3 (2026 Audit) | Introduces `get_split_settlement_summary_v2(p_project_label, p_goal_id, p_start_date)` (`SET search_path = public`) and updates 2-arg `get_split_settlement_summary()` to delegate to v2 |
| `20261214_aa_all_time_settlement.sql` | V5.4 (P0-1) | Restores `get_split_settlement_summary_v2` default to `p_start_date DATE DEFAULT NULL` (all-time AA including 2025 + all settlements, optional `p_start_date` preserved) and delegates 2-arg `get_split_settlement_summary()` with `NULL` |
| `20261214_aa_settlement_breakdown.sql` | V5.5 | Adds `get_split_settlement_breakdown(p_project_label, p_goal_id, p_start_date DEFAULT NULL)` returning JSONB payer×target totals, personal spend, settlement offset, and per-year subtotals |
| `20261214_auto_couple_settlements.sql` | V5.6 | Adds `source_fingerprint` + unique index (`NULLS DISTINCT`) on `public.settlements` for idempotent automatic couple-to-couple transfer settlement recording |

## Core RPCs

- **`public.get_split_settlement_summary_v2(p_project_label TEXT, p_goal_id UUID, p_start_date DATE DEFAULT NULL)`**: Aggregates `py_credit`, `py_debit`, `settled_by_py`, `settled_by_kigo` over `is_reviewed = TRUE AND is_dismissed = FALSE` (and optional `date >= p_start_date` / `settlement_date >= p_start_date`). Eliminates the PostgREST 1,000-row cap.
- **`public.get_split_settlement_summary(p_project_label TEXT, p_goal_id UUID)`**: Backwards-compatible wrapper delegating to `_v2(..., NULL)` (zero overload ambiguity).
- **`public.get_split_settlement_breakdown(p_project_label TEXT, p_goal_id UUID, p_start_date DATE DEFAULT NULL)`**: Returns JSONB reconciliation breakdown (`pairs`, `by_year`, `settled_by_py`, `settled_by_kigo`, `settlement_count`, `reviewed_count`) powering the expandable breakdown in `SettlementSummary`.
- **`public.ingest_source_batch(p_source JSONB, p_inserts JSONB, p_reconciles JSONB)`** (`SECURITY DEFINER`, `service_role` ONLY): Atomically writes `ingestion_sources`, inserts new `expenses` + `expense_source_links`, and applies reconciliations (including `new_store_name`, `einvoice_id`, `metadata_patch`, and conservative `auto_approve`).

## Security & Sandbox Parity Notes

- **RLS Isolation**: `ingestion_sources` and `expense_source_links` revoke all privileges from `PUBLIC`, `anon`, and `authenticated`; only `service_role` (local Python CLI + server-only `supabase-admin.ts`) may access them.
- **`dev` Schema Sandbox**: Local development uses `NEXT_PUBLIC_DB_SCHEMA=dev` synced via `supabase/setup_dev_schema.sql`, `supabase/scripts/sync_dev_schema_v3.sql`, `supabase/scripts/sync_dev_schema_v4.sql`, `supabase/sync_dev_schema_v5.sql`, and `supabase/sync_dev_schema_v5_1.sql`. *(See [egm-drift-report-2026-12-14.md](../docs/audits/egm-drift-report-2026-12-14.md) C4 for remaining `dev` script consolidation backlog.)*
