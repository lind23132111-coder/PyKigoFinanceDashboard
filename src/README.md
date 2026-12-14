# Web Application (`src/`)

Next.js 16 (App Router, Turbopack) + React 19 + Tailwind CSS v4 frontend and Server Actions for **PyKigoFinanceDashboard**, pinned to Vercel `syd1` ([vercel.json](../vercel.json)).

## Directory Layout

- **`src/app/`**: App Router pages & API routes
  - `/` (Dashboard), `/expenses` (3-tab expense tracker, AA settlement, recurring bills & classification rules), `/goals`, `/planning`, `/report`, `/wizard`, `/login`, `/api/save-snapshot`
  - **`src/app/actions/`**: Server Actions (`expenses.ts`, `rules.ts`, `recurring.ts`, `goals.ts`, etc.)
- **`src/components/`**: UI components
  - **`expenses/`**:
    - [SettlementSummary.tsx](components/expenses/SettlementSummary.tsx) — Couple AA balance card (all-time AA by default, expandable reconciliation breakdown by payer×target, settlement offset, and year), partial settlement modal, and settlement history modal with all-ledger scope toggle on non-`all` tabs.
    - [ExpenseGroups.tsx](components/expenses/ExpenseGroups.tsx) — Collapsible review & history lists with `useDeferredValue` search, 30-item infinite scroll, negative refund formatting, `DUP` badges, classification method hints, and 1-click 「確認並記住此店」 rule locking.
    - [RecurringBillsPanel.tsx](components/expenses/RecurringBillsPanel.tsx) — V4/V5.1 fixed & recurring bills tab (`housing_transfer`, `living`, `installment`, isolated `card_funding` group, YTD telemetry).
    - [ClassificationRulesPanel.tsx](components/expenses/ClassificationRulesPanel.tsx) — V5 merchant/item classification rule management and conservative auto-lock controls.
    - [PipelineAnomalyBanner.tsx](components/expenses/PipelineAnomalyBanner.tsx) — Sanitized ingestion anomaly alerts (`needs_password`, `checksum_mismatch`, `failed`, `notified_reminder`) fetched server-side via `SUPABASE_SERVICE_ROLE_KEY`.
    - `ExpenseCategoryChart.tsx`, `ExpenseModals.tsx`, `StatCard.tsx`, `utils.tsx`
- **`src/hooks/`**: [useExpenses.ts](hooks/useExpenses.ts) — Client state hook consuming the batched `getExpensesPageBundle()` Server Action with client-side caching.
- **`src/lib/`**: Pure domain helpers, Supabase clients, and unit tests
  - [expense-helpers.ts](lib/expense-helpers.ts) — `resolveSettlementStartDate()` (defaults to `null` all-time), `computeSplitSettlementMetrics()`, `buildSettlementSummaryPayload()`, `resolveSettlementHistoryView()`, signed TWD formatters, anomaly sanitizer (`hsbc_cc_local` included), and classification method labels.
  - [recurring-helpers.ts](lib/recurring-helpers.ts) — Monthly amortization, cadence status windows, and `card_funding` isolation.
  - [rules-helpers.ts](lib/rules-helpers.ts) — Merchant normalization, multi-category guards, item-rule matching, and auto-learning eligibility.
  - [supabase.ts](lib/supabase.ts) / [supabase-admin.ts](lib/supabase-admin.ts) — Anon client (`NEXT_PUBLIC_DB_SCHEMA` switching between `public` and `dev`) vs. server-only `service_role` client for anomaly reads.
  - **`src/lib/__tests__/`**: Pure TypeScript unit tests run natively on Node 24.
- **`src/types/`**: Shared TypeScript contracts (`dashboard.ts`, `expenses.ts`).
- **`src/middleware.ts`**: `SITE_PASSWORD` cookie gate (bypassed only when `NEXT_PUBLIC_DEMO_MODE=true`).

## Key Invariants

1. **All-Time AA Settlement with Optional Range Filter**: `getSplitSettlement()` in [expenses.ts](app/actions/expenses.ts) defaults to `p_start_date = NULL` (all-time, including legacy 2025 expenses and all settlement records) via `public.get_split_settlement_summary_v2` (matching its paginated fallback and demo mode), while automated ingestion remains cut over at `2026-04-01`.
2. **Zero PII Leakage**: `getIngestionAnomalies()` strips non-whitelisted fields via `sanitizeIngestionAnomalies()` before returning data to the client.

## Verification

```bash
# Run pure TypeScript helper tests (Node 24 native test runner)
node --test src/lib/__tests__/*.test.ts

# Typecheck and production build
npx tsc --noEmit && npm run build
```
