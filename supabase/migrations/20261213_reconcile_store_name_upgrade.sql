-- Upgrade generic placeholder store_name (e.g. "滙豐刷卡消費", "LINE Pay", "渣打活存支出")
-- in-place when a later reconciled source supplies a concrete merchant name on unreviewed rows.

CREATE OR REPLACE FUNCTION public.ingest_source_batch(p_source jsonb, p_inserts jsonb, p_reconciles jsonb)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'public'
AS $function$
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
            store_name = CASE
                WHEN is_reviewed = FALSE AND NULLIF(v_item->>'new_store_name', '') IS NOT NULL
                THEN v_item->>'new_store_name'
                ELSE store_name
            END,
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
$function$;

CREATE OR REPLACE FUNCTION dev.ingest_source_batch(p_source jsonb, p_inserts jsonb, p_reconciles jsonb)
 RETURNS jsonb
 LANGUAGE plpgsql
 SECURITY DEFINER
 SET search_path TO 'dev'
AS $function$
DECLARE
    v_source_id UUID;
    v_item JSONB;
    v_exp_id UUID;
    v_inserted INT := 0;
    v_reconciled INT := 0;
BEGIN
    INSERT INTO dev.ingestion_sources (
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
            SELECT 1 FROM dev.expense_source_links
            WHERE source_fingerprint = v_item->>'source_fingerprint'
        ) THEN
            CONTINUE;
        END IF;

        IF NULLIF(v_item->>'einvoice_id', '') IS NOT NULL AND EXISTS (
            SELECT 1 FROM dev.expenses
            WHERE einvoice_id = v_item->>'einvoice_id'
        ) THEN
            CONTINUE;
        END IF;

        INSERT INTO dev.expenses (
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

        INSERT INTO dev.expense_source_links (source_fingerprint, expense_id, source_type, source_id)
        VALUES (v_item->>'source_fingerprint', v_exp_id, v_item->>'source_type', v_source_id)
        ON CONFLICT (source_fingerprint) DO NOTHING;

        v_inserted := v_inserted + 1;
    END LOOP;

    FOR v_item IN SELECT * FROM jsonb_array_elements(COALESCE(p_reconciles, '[]'::jsonb)) LOOP
        IF EXISTS (
            SELECT 1 FROM dev.expense_source_links
            WHERE source_fingerprint = v_item->>'source_fingerprint'
        ) THEN
            CONTINUE;
        END IF;

        v_exp_id := (v_item->>'target_expense_id')::UUID;

        UPDATE dev.expenses SET
            store_name = CASE
                WHEN is_reviewed = FALSE AND NULLIF(v_item->>'new_store_name', '') IS NOT NULL
                THEN v_item->>'new_store_name'
                ELSE store_name
            END,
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

        INSERT INTO dev.expense_source_links (source_fingerprint, expense_id, source_type, source_id)
        VALUES (v_item->>'source_fingerprint', v_exp_id, v_item->>'source_type', v_source_id)
        ON CONFLICT (source_fingerprint) DO NOTHING;

        v_reconciled := v_reconciled + 1;
    END LOOP;

    UPDATE dev.ingestion_sources
    SET inserted_count = v_inserted, reconciled_count = v_reconciled
    WHERE id = v_source_id;

    RETURN jsonb_build_object(
        'source_id', v_source_id,
        'inserted', v_inserted,
        'reconciled', v_reconciled
    );
END;
$function$;
