-- =====================================================================
-- Script: sync_dev_schema_v4.sql
-- Purpose:
--   Idempotent additive migration for dev.recurring_bills (does NOT drop
--   existing dev.expenses or dev.ingestion_sources data).
-- =====================================================================

CREATE TABLE IF NOT EXISTS dev.recurring_bills (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    fingerprint TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    owner TEXT NOT NULL CHECK (owner IN ('Kigo', 'PY', 'Both')),
    bill_group TEXT NOT NULL DEFAULT 'living' CHECK (bill_group IN ('housing_transfer', 'living', 'installment')),
    cadence TEXT NOT NULL CHECK (cadence IN ('monthly', 'bimonthly', 'quarterly', 'semiannual', 'annual')),
    status TEXT NOT NULL DEFAULT 'candidate' CHECK (status IN ('candidate', 'confirmed', 'paused', 'dismissed')),
    expected_amount NUMERIC(12, 2) NOT NULL DEFAULT 0 CHECK (expected_amount >= 0),
    amount_min NUMERIC(12, 2),
    amount_max NUMERIC(12, 2),
    amount_cv NUMERIC(6, 3),
    payment_method TEXT,
    category_id UUID REFERENCES dev.expense_categories(id) ON DELETE SET NULL,
    anchor_day INTEGER CHECK (anchor_day IS NULL OR (anchor_day >= 1 AND anchor_day <= 31)),
    observed_count INTEGER NOT NULL DEFAULT 1,
    median_gap_days NUMERIC(6, 1),
    first_seen_date DATE,
    last_seen_date DATE,
    next_expected_date DATE,
    end_date DATE,
    notes TEXT,
    metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_dev_recurring_bills_status ON dev.recurring_bills(status);
CREATE INDEX IF NOT EXISTS idx_dev_recurring_bills_group_cadence ON dev.recurring_bills(bill_group, cadence);
CREATE INDEX IF NOT EXISTS idx_dev_recurring_bills_next_expected ON dev.recurring_bills(next_expected_date);

ALTER TABLE dev.recurring_bills ENABLE ROW LEVEL SECURITY;
GRANT ALL ON dev.recurring_bills TO anon, authenticated, service_role;

DROP POLICY IF EXISTS "Public Read/Write Access" ON dev.recurring_bills;
CREATE POLICY "Public Read/Write Access" ON dev.recurring_bills FOR ALL USING (true) WITH CHECK (true);

NOTIFY pgrst, 'reload schema';
