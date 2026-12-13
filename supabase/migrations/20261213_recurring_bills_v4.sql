-- =====================================================================
-- Migration: 20261213_recurring_bills_v4.sql
-- Purpose:
--   Create public.recurring_bills table for Fixed / Recurring Bills
--   frequency detection, candidate review workflow, monthly amortization,
--   and overdue alerts (housing_transfer / living / installment).
-- Target schema: public (run sync_dev_schema_v4.sql for dev schema)
-- =====================================================================

CREATE TABLE IF NOT EXISTS public.recurring_bills (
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
    category_id UUID REFERENCES public.expense_categories(id) ON DELETE SET NULL,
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

CREATE INDEX IF NOT EXISTS idx_recurring_bills_status ON public.recurring_bills(status);
CREATE INDEX IF NOT EXISTS idx_recurring_bills_group_cadence ON public.recurring_bills(bill_group, cadence);
CREATE INDEX IF NOT EXISTS idx_recurring_bills_next_expected ON public.recurring_bills(next_expected_date);

ALTER TABLE public.recurring_bills ENABLE ROW LEVEL SECURITY;
GRANT ALL ON public.recurring_bills TO anon, authenticated, service_role;

DROP POLICY IF EXISTS "Public Read/Write Access" ON public.recurring_bills;
CREATE POLICY "Public Read/Write Access" ON public.recurring_bills FOR ALL USING (true) WITH CHECK (true);

NOTIFY pgrst, 'reload schema';
