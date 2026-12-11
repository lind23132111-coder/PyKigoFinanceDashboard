-- =====================================================================
-- Migration: 20261211_auto_bookkeeping_v3.sql
-- Purpose:
--   1. Allow negative amounts on expenses (refunds/cashbacks), forbid 0
--   2. Add is_duplicate, is_dismissed, reconciliation_status columns
--   3. Create service_role-only ingestion_sources & expense_source_links
--   4. Create get_split_settlement_summary() RPC (eliminates 1000-row cap)
--   5. Create ingest_source_batch() atomic transaction RPC
-- Target schema: public (run sync_dev_schema_v3.sql for dev schema)
-- =====================================================================

-- 1. Columns on public.expenses (idempotent)
ALTER TABLE public.expenses
    ADD COLUMN IF NOT EXISTS is_duplicate BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS is_dismissed BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS reconciliation_status TEXT NOT NULL DEFAULT 'none';

-- Ensure reconciliation_status check constraint
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.expenses'::regclass
          AND conname = 'expenses_reconciliation_status_check'
    ) THEN
        ALTER TABLE public.expenses
            ADD CONSTRAINT expenses_reconciliation_status_check
            CHECK (reconciliation_status IN ('none', 'provisional', 'reconciled', 'statement_only', 'invoice_only'));
    END IF;
END $$;

-- Dynamically drop any existing amount CHECK constraints (e.g. amount >= 0)
DO $$
DECLARE
    r RECORD;
BEGIN
    FOR r IN
        SELECT conname
        FROM pg_constraint
        WHERE conrelid = 'public.expenses'::regclass
          AND contype = 'c'
          AND pg_get_constraintdef(oid) ILIKE '%amount%'
    LOOP
        EXECUTE format('ALTER TABLE public.expenses DROP CONSTRAINT IF EXISTS %I', r.conname);
    END LOOP;
END $$;

-- Normalize any pre-existing zero/invalid data defensively before adding constraints
ALTER TABLE public.expenses
    ADD CONSTRAINT expenses_amount_nonzero CHECK (amount <> 0);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.expenses'::regclass
          AND conname = 'expenses_paid_by_valid'
    ) THEN
        ALTER TABLE public.expenses
            ADD CONSTRAINT expenses_paid_by_valid CHECK (paid_by IN ('Kigo', 'PY', 'Both'));
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'public.expenses'::regclass
          AND conname = 'expenses_einvoice_nonempty'
    ) THEN
        ALTER TABLE public.expenses
            ADD CONSTRAINT expenses_einvoice_nonempty CHECK (einvoice_id IS NULL OR einvoice_id <> '');
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_expenses_duplicate ON public.expenses(is_duplicate);
CREATE INDEX IF NOT EXISTS idx_expenses_dismissed ON public.expenses(is_dismissed);
CREATE INDEX IF NOT EXISTS idx_expenses_reconciliation_status ON public.expenses(reconciliation_status);
CREATE INDEX IF NOT EXISTS idx_expenses_date_amount_payer ON public.expenses(date, amount, paid_by);

-- 2. Ingestion Sources ledger (service_role ONLY)
CREATE TABLE IF NOT EXISTS public.ingestion_sources (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    channel TEXT NOT NULL CHECK (channel IN ('gmail', 'local_folder', 'recurring')),
    owner TEXT NOT NULL CHECK (owner IN ('Kigo', 'PY')),
    external_id TEXT NOT NULL,
    attachment_index INTEGER NOT NULL DEFAULT 0,
    content_hash TEXT,
    parser_id TEXT NOT NULL,
    source_date TIMESTAMPTZ,
    subject_or_filename TEXT,
    status TEXT NOT NULL CHECK (status IN (
        'processed', 'skipped_excluded', 'skipped_transfer', 'skipped_duplicate',
        'notified_reminder', 'needs_password', 'checksum_mismatch', 'failed'
    )),
    parsed_count INTEGER NOT NULL DEFAULT 0,
    inserted_count INTEGER NOT NULL DEFAULT 0,
    reconciled_count INTEGER NOT NULL DEFAULT 0,
    checksum_ok BOOLEAN,
    checksum_details JSONB NOT NULL DEFAULT '[]'::jsonb,
    error_message TEXT,
    processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (channel, owner, external_id, attachment_index)
);

CREATE INDEX IF NOT EXISTS idx_ingestion_sources_status ON public.ingestion_sources(status);
CREATE INDEX IF NOT EXISTS idx_ingestion_sources_owner_hash ON public.ingestion_sources(owner, content_hash);

-- 3. Cross-source fingerprint links (service_role ONLY)
CREATE TABLE IF NOT EXISTS public.expense_source_links (
    source_fingerprint TEXT PRIMARY KEY CHECK (source_fingerprint <> ''),
    expense_id UUID NOT NULL REFERENCES public.expenses(id) ON DELETE CASCADE,
    source_type TEXT NOT NULL,
    source_id UUID REFERENCES public.ingestion_sources(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_expense_source_links_expense_id ON public.expense_source_links(expense_id);

-- 4. Lock down ingestion tables to service_role ONLY
ALTER TABLE public.ingestion_sources ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.expense_source_links ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.ingestion_sources FROM PUBLIC, anon, authenticated;
REVOKE ALL ON public.expense_source_links FROM PUBLIC, anon, authenticated;
GRANT ALL ON public.ingestion_sources TO service_role;
GRANT ALL ON public.expense_source_links TO service_role;

-- 5. Aggregation RPC for couple AA settlement (eliminates 1000-row PostgREST cap)
CREATE OR REPLACE FUNCTION public.get_split_settlement_summary(
    p_project_label TEXT DEFAULT NULL,
    p_goal_id UUID DEFAULT NULL
) RETURNS TABLE (
    py_credit NUMERIC,
    py_debit NUMERIC,
    settled_by_py NUMERIC,
    settled_by_kigo NUMERIC
) LANGUAGE sql STABLE AS $$
    WITH exp_agg AS (
        SELECT
            COALESCE(SUM(CASE
                WHEN UPPER(paid_by) = 'PY' AND UPPER(paid_for) = 'KIGO' THEN amount
                WHEN UPPER(paid_by) = 'PY' AND UPPER(paid_for) = 'BOTH' THEN amount * 0.5
                ELSE 0
            END), 0) AS py_credit,
            COALESCE(SUM(CASE
                WHEN UPPER(paid_by) = 'KIGO' AND UPPER(paid_for) = 'PY' THEN amount
                WHEN UPPER(paid_by) = 'KIGO' AND UPPER(paid_for) = 'BOTH' THEN amount * 0.5
                ELSE 0
            END), 0) AS py_debit
        FROM public.expenses
        WHERE is_reviewed = TRUE AND is_dismissed = FALSE
    ),
    setl_agg AS (
        SELECT
            COALESCE(SUM(CASE WHEN UPPER(payer) = 'PY' THEN amount ELSE 0 END), 0) AS settled_by_py,
            COALESCE(SUM(CASE WHEN UPPER(payer) = 'KIGO' THEN amount ELSE 0 END), 0) AS settled_by_kigo
        FROM public.settlements
        WHERE (p_project_label IS NULL OR p_project_label = 'all' OR project_label = p_project_label)
          AND (p_goal_id IS NULL OR goal_id = p_goal_id)
    )
    SELECT e.py_credit, e.py_debit, s.settled_by_py, s.settled_by_kigo
    FROM exp_agg e CROSS JOIN setl_agg s;
$$;

GRANT EXECUTE ON FUNCTION public.get_split_settlement_summary(TEXT, UUID) TO anon, authenticated, service_role;

-- 6. Atomic single-source ingestion RPC (service_role ONLY)
CREATE OR REPLACE FUNCTION public.ingest_source_batch(
    p_source JSONB,
    p_inserts JSONB,
    p_reconciles JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE
    v_source_id UUID;
    v_item JSONB;
    v_exp_id UUID;
    v_inserted INT := 0;
    v_reconciled INT := 0;
BEGIN
    INSERT INTO public.ingestion_sources (
        channel, owner, external_id, attachment_index, content_hash, parser_id,
        source_date, subject_or_filename, status, parsed_count, checksum_ok,
        checksum_details, error_message, processed_at
    ) VALUES (
        p_source->>'channel',
        p_source->>'owner',
        p_source->>'external_id',
        COALESCE((p_source->>'attachment_index')::INT, 0),
        p_source->>'content_hash',
        p_source->>'parser_id',
        (p_source->>'source_date')::TIMESTAMPTZ,
        p_source->>'subject_or_filename',
        p_source->>'status',
        COALESCE((p_source->>'parsed_count')::INT, 0),
        (p_source->>'checksum_ok')::BOOLEAN,
        COALESCE(p_source->'checksum_details', '[]'::jsonb),
        p_source->>'error_message',
        NOW()
    )
    ON CONFLICT (channel, owner, external_id, attachment_index) DO UPDATE SET
        content_hash = EXCLUDED.content_hash,
        status = EXCLUDED.status,
        parsed_count = EXCLUDED.parsed_count,
        checksum_ok = EXCLUDED.checksum_ok,
        checksum_details = EXCLUDED.checksum_details,
        error_message = EXCLUDED.error_message,
        processed_at = NOW()
    RETURNING id INTO v_source_id;

    FOR v_item IN SELECT * FROM jsonb_array_elements(COALESCE(p_inserts, '[]'::jsonb)) LOOP
        IF EXISTS (
            SELECT 1 FROM public.expense_source_links
            WHERE source_fingerprint = v_item->>'source_fingerprint'
        ) THEN
            CONTINUE;
        END IF;

        IF NULLIF(v_item->>'einvoice_id', '') IS NOT NULL AND EXISTS (
            SELECT 1 FROM public.expenses
            WHERE einvoice_id = v_item->>'einvoice_id'
        ) THEN
            CONTINUE;
        END IF;

        INSERT INTO public.expenses (
            date, store_name, amount, currency, category_id, project_label, goal_id,
            paid_by, paid_for, is_reviewed, is_automated, is_duplicate, is_dismissed,
            einvoice_id, reconciliation_status, metadata
        ) VALUES (
            (v_item->>'date')::DATE,
            v_item->>'store_name',
            (v_item->>'amount')::NUMERIC,
            COALESCE(NULLIF(v_item->>'currency', ''), 'TWD'),
            NULLIF(v_item->>'category_id', '')::UUID,
            COALESCE(NULLIF(v_item->>'project_label', ''), 'general'),
            NULLIF(v_item->>'goal_id', '')::UUID,
            v_item->>'paid_by',
            COALESCE(NULLIF(v_item->>'paid_for', ''), 'Both'),
            FALSE,
            TRUE,
            COALESCE((v_item->>'is_duplicate')::BOOLEAN, FALSE),
            FALSE,
            NULLIF(v_item->>'einvoice_id', ''),
            COALESCE(NULLIF(v_item->>'reconciliation_status', ''), 'none'),
            COALESCE(v_item->'metadata', '{}'::jsonb)
        ) RETURNING id INTO v_exp_id;

        INSERT INTO public.expense_source_links (source_fingerprint, expense_id, source_type, source_id)
        VALUES (v_item->>'source_fingerprint', v_exp_id, v_item->>'source_type', v_source_id)
        ON CONFLICT (source_fingerprint) DO NOTHING;

        v_inserted := v_inserted + 1;
    END LOOP;

    FOR v_item IN SELECT * FROM jsonb_array_elements(COALESCE(p_reconciles, '[]'::jsonb)) LOOP
        IF EXISTS (
            SELECT 1 FROM public.expense_source_links
            WHERE source_fingerprint = v_item->>'source_fingerprint'
        ) THEN
            CONTINUE;
        END IF;

        v_exp_id := (v_item->>'target_expense_id')::UUID;

        UPDATE public.expenses SET
            amount = COALESCE((v_item->>'new_amount')::NUMERIC, amount),
            einvoice_id = COALESCE(NULLIF(v_item->>'einvoice_id', ''), einvoice_id),
            reconciliation_status = COALESCE(NULLIF(v_item->>'new_status', ''), reconciliation_status),
            category_id = CASE
                WHEN is_reviewed = FALSE AND NULLIF(v_item->>'suggested_category_id', '') IS NOT NULL
                THEN (v_item->>'suggested_category_id')::UUID
                ELSE category_id
            END,
            metadata = COALESCE(metadata, '{}'::jsonb) || COALESCE(v_item->'metadata_patch', '{}'::jsonb),
            updated_at = NOW()
        WHERE id = v_exp_id;

        INSERT INTO public.expense_source_links (source_fingerprint, expense_id, source_type, source_id)
        VALUES (v_item->>'source_fingerprint', v_exp_id, v_item->>'source_type', v_source_id)
        ON CONFLICT (source_fingerprint) DO NOTHING;

        v_reconciled := v_reconciled + 1;
    END LOOP;

    UPDATE public.ingestion_sources
    SET inserted_count = v_inserted, reconciled_count = v_reconciled
    WHERE id = v_source_id;

    RETURN jsonb_build_object(
        'source_id', v_source_id,
        'inserted', v_inserted,
        'reconciled', v_reconciled
    );
END;
$$;

REVOKE ALL ON FUNCTION public.ingest_source_batch(JSONB, JSONB, JSONB) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.ingest_source_batch(JSONB, JSONB, JSONB) TO service_role;
