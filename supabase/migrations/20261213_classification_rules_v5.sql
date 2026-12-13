-- =====================================================================
-- Migration: 20261213_classification_rules_v5.sql
-- Purpose:
--   Create public.classification_rules table for deterministic auto-lock
--   (conservative mode, NT$3,000 gate, item-based multi-category matching)
--   and dual-track rule learning (user 1-click lock + 2x consecutive auto-learn).
-- Target schema: public (run sync_dev_schema_v5.sql for dev schema)
-- =====================================================================

CREATE TABLE IF NOT EXISTS public.classification_rules (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    rule_key TEXT NOT NULL UNIQUE,
    match_target TEXT NOT NULL CHECK (match_target IN ('merchant', 'item')),
    match_type TEXT NOT NULL DEFAULT 'contains' CHECK (match_type IN ('exact', 'contains', 'regex')),
    pattern TEXT NOT NULL,
    display_label TEXT,
    category_id UUID NOT NULL REFERENCES public.expense_categories(id) ON DELETE CASCADE,
    paid_for TEXT NOT NULL DEFAULT 'Both' CHECK (paid_for IN ('Both', 'Kigo', 'PY')),
    goal_id UUID REFERENCES public.goals(id) ON DELETE SET NULL,
    auto_approve BOOLEAN NOT NULL DEFAULT true,
    max_auto_amount NUMERIC(12, 2) CHECK (max_auto_amount IS NULL OR max_auto_amount >= 0),
    origin TEXT NOT NULL DEFAULT 'user_locked' CHECK (origin IN ('seed', 'user_locked', 'auto_learned')),
    priority INTEGER NOT NULL DEFAULT 100,
    enabled BOOLEAN NOT NULL DEFAULT true,
    hit_count INTEGER NOT NULL DEFAULT 0,
    last_matched_at TIMESTAMPTZ,
    notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_classification_rules_enabled_priority
    ON public.classification_rules(enabled, match_target, priority);

CREATE INDEX IF NOT EXISTS idx_classification_rules_origin
    ON public.classification_rules(origin);

ALTER TABLE public.classification_rules ENABLE ROW LEVEL SECURITY;
GRANT ALL ON public.classification_rules TO anon, authenticated, service_role;

DROP POLICY IF EXISTS "Public Read/Write Access" ON public.classification_rules;
CREATE POLICY "Public Read/Write Access" ON public.classification_rules FOR ALL USING (true) WITH CHECK (true);

NOTIFY pgrst, 'reload schema';

-- Update ingest_source_batch to honor deterministic auto-approved is_reviewed flag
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
            COALESCE((v_item->>'is_reviewed')::BOOLEAN, FALSE),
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
            is_reviewed = CASE
                WHEN is_reviewed = FALSE
                    AND is_duplicate = FALSE
                    AND is_dismissed = FALSE
                    AND COALESCE((v_item->>'auto_approve')::BOOLEAN, FALSE) = TRUE
                THEN TRUE
                ELSE is_reviewed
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
