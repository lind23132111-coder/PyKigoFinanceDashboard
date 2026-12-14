-- =====================================================================
-- Script: sync_dev_schema_v3.sql
-- Purpose: Align `dev` sandbox schema 100% with V2+V3 production schema
--   - Rebuilds dev.expense_categories, dev.expenses, dev.settlements
--   - Adds dev.ingestion_sources & dev.expense_source_links (service_role ONLY)
--   - Fixes missing DELETE RLS policies on dev tables
--   - Creates dev.get_split_settlement_summary & dev.ingest_source_batch RPCs
--   - Exposes `dev` schema in PostgREST
-- WARNING: Drops and recreates dev.expenses / dev.settlements / dev.expense_categories
-- =====================================================================

CREATE SCHEMA IF NOT EXISTS dev;

GRANT USAGE ON SCHEMA dev TO anon, authenticated, service_role;
GRANT ALL ON ALL SEQUENCES IN SCHEMA dev TO anon, authenticated, service_role;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA dev GRANT ALL ON SEQUENCES TO anon, authenticated, service_role;

-- 1. Rebuild dev expense & settlement tables to match V2+V3
DROP TABLE IF EXISTS dev.expense_source_links CASCADE;
DROP TABLE IF EXISTS dev.ingestion_sources CASCADE;
DROP TABLE IF EXISTS dev.expenses CASCADE;
DROP TABLE IF EXISTS dev.expense_categories CASCADE;
DROP TABLE IF EXISTS dev.settlements CASCADE;

CREATE TABLE dev.expense_categories (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name TEXT NOT NULL UNIQUE,
    icon TEXT,
    color TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE dev.expenses (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    date DATE NOT NULL DEFAULT CURRENT_DATE,
    store_name TEXT NOT NULL,
    amount DECIMAL(12, 2) NOT NULL CONSTRAINT expenses_amount_nonzero CHECK (amount <> 0),
    currency TEXT NOT NULL DEFAULT 'TWD',
    category_id UUID REFERENCES dev.expense_categories(id) ON DELETE SET NULL,
    project_label TEXT NOT NULL DEFAULT 'general',
    goal_id UUID REFERENCES dev.goals(id) ON DELETE SET NULL,
    paid_by TEXT NOT NULL DEFAULT 'PY' CONSTRAINT expenses_paid_by_valid CHECK (paid_by IN ('Kigo', 'PY', 'Both')),
    paid_for TEXT NOT NULL DEFAULT 'Both',
    is_reviewed BOOLEAN NOT NULL DEFAULT FALSE,
    is_automated BOOLEAN NOT NULL DEFAULT FALSE,
    is_duplicate BOOLEAN NOT NULL DEFAULT FALSE,
    is_dismissed BOOLEAN NOT NULL DEFAULT FALSE,
    einvoice_id TEXT UNIQUE CONSTRAINT expenses_einvoice_nonempty CHECK (einvoice_id IS NULL OR einvoice_id <> ''),
    reconciliation_status TEXT NOT NULL DEFAULT 'none'
        CHECK (reconciliation_status IN ('none', 'provisional', 'reconciled', 'statement_only', 'invoice_only')),
    metadata JSONB DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE dev.settlements (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    settlement_date DATE NOT NULL DEFAULT CURRENT_DATE,
    amount DECIMAL(12, 2) NOT NULL CHECK (amount > 0),
    payer TEXT NOT NULL,
    payee TEXT NOT NULL,
    project_label TEXT NOT NULL DEFAULT 'general',
    goal_id UUID REFERENCES dev.goals(id) ON DELETE SET NULL,
    notes TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE dev.ingestion_sources (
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

CREATE TABLE dev.expense_source_links (
    source_fingerprint TEXT PRIMARY KEY CHECK (source_fingerprint <> ''),
    expense_id UUID NOT NULL REFERENCES dev.expenses(id) ON DELETE CASCADE,
    source_type TEXT NOT NULL,
    source_id UUID REFERENCES dev.ingestion_sources(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Indexes
CREATE INDEX idx_dev_expenses_project ON dev.expenses(project_label);
CREATE INDEX idx_dev_expenses_goal ON dev.expenses(goal_id);
CREATE INDEX idx_dev_expenses_date ON dev.expenses(date);
CREATE INDEX idx_dev_expenses_reviewed ON dev.expenses(is_reviewed);
CREATE INDEX idx_dev_expenses_duplicate ON dev.expenses(is_duplicate);
CREATE INDEX idx_dev_expenses_dismissed ON dev.expenses(is_dismissed);
CREATE INDEX idx_dev_expenses_reconciliation_status ON dev.expenses(reconciliation_status);
CREATE INDEX idx_dev_expenses_date_amount_payer ON dev.expenses(date, amount, paid_by);
CREATE INDEX idx_dev_settlements_date ON dev.settlements(settlement_date);
CREATE INDEX idx_dev_ingestion_sources_status ON dev.ingestion_sources(status);
CREATE INDEX idx_dev_ingestion_sources_owner_hash ON dev.ingestion_sources(owner, content_hash);
CREATE INDEX idx_dev_expense_source_links_expense_id ON dev.expense_source_links(expense_id);

-- 2. Seed default categories in dev
INSERT INTO dev.expense_categories (name, icon, color) VALUES
('餐飲外食', 'utensils', '#f59e0b'),
('日常採買', 'shopping-cart', '#3b82f6'),
('育兒用品', 'baby', '#f43f5e'),
('裝潢工程', 'hammer', '#6366f1'),
('軟裝家具', 'sofa', '#8b5cf6'),
('交通機票', 'plane', '#10b981'),
('水電瓦斯', 'zap', '#f97316')
ON CONFLICT (name) DO NOTHING;

-- 3. RLS & Grants (include DELETE for app tables; lock ingestion tables to service_role ONLY)
ALTER TABLE dev.expense_categories ENABLE ROW LEVEL SECURITY;
ALTER TABLE dev.expenses ENABLE ROW LEVEL SECURITY;
ALTER TABLE dev.settlements ENABLE ROW LEVEL SECURITY;
ALTER TABLE dev.ingestion_sources ENABLE ROW LEVEL SECURITY;
ALTER TABLE dev.expense_source_links ENABLE ROW LEVEL SECURITY;

GRANT ALL ON dev.expense_categories, dev.expenses, dev.settlements TO anon, authenticated, service_role;

DROP POLICY IF EXISTS "Public Read/Write Access" ON dev.expense_categories;
CREATE POLICY "Public Read/Write Access" ON dev.expense_categories FOR ALL USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS "Public Read/Write Access" ON dev.expenses;
CREATE POLICY "Public Read/Write Access" ON dev.expenses FOR ALL USING (true) WITH CHECK (true);

DROP POLICY IF EXISTS "Public Read/Write Access" ON dev.settlements;
CREATE POLICY "Public Read/Write Access" ON dev.settlements FOR ALL USING (true) WITH CHECK (true);

-- Ensure remaining dev app tables also have DELETE policies (excluding service_role-only ingestion tables)
DO $$
DECLARE
    t TEXT;
BEGIN
    FOR t IN
        SELECT table_name FROM information_schema.tables
        WHERE table_schema = 'dev'
          AND table_name NOT IN ('ingestion_sources', 'expense_source_links', 'expense_categories', 'expenses', 'settlements')
    LOOP
        EXECUTE format('DROP POLICY IF EXISTS "Enable delete access for all users" ON dev.%I', t);
        EXECUTE format('CREATE POLICY "Enable delete access for all users" ON dev.%I FOR DELETE USING (true)', t);
    END LOOP;
END $$;

REVOKE ALL ON dev.ingestion_sources FROM PUBLIC, anon, authenticated;
REVOKE ALL ON dev.expense_source_links FROM PUBLIC, anon, authenticated;
GRANT ALL ON dev.ingestion_sources TO service_role;
GRANT ALL ON dev.expense_source_links TO service_role;

-- 4. RPCs in dev schema
CREATE OR REPLACE FUNCTION dev.get_split_settlement_summary_v2(
    p_project_label TEXT DEFAULT NULL,
    p_goal_id UUID DEFAULT NULL,
    p_start_date DATE DEFAULT NULL
) RETURNS TABLE (
    py_credit NUMERIC,
    py_debit NUMERIC,
    settled_by_py NUMERIC,
    settled_by_kigo NUMERIC
) LANGUAGE sql STABLE SET search_path = dev AS $$
    WITH exp_agg AS (
        SELECT
            COALESCE(SUM(CASE
                WHEN UPPER(e.paid_by) = 'PY' AND UPPER(e.paid_for) = 'KIGO' THEN e.amount
                WHEN UPPER(e.paid_by) = 'PY' AND UPPER(e.paid_for) = 'BOTH' THEN e.amount * 0.5
                ELSE 0
            END), 0) AS py_credit,
            COALESCE(SUM(CASE
                WHEN UPPER(e.paid_by) = 'KIGO' AND UPPER(e.paid_for) = 'PY' THEN e.amount
                WHEN UPPER(e.paid_by) = 'KIGO' AND UPPER(e.paid_for) = 'BOTH' THEN e.amount * 0.5
                ELSE 0
            END), 0) AS py_debit
        FROM dev.expenses e
        WHERE e.is_reviewed = TRUE
          AND e.is_dismissed = FALSE
          AND (p_start_date IS NULL OR e.date >= p_start_date)
    ),
    setl_agg AS (
        SELECT
            COALESCE(SUM(CASE WHEN UPPER(s.payer) = 'PY' THEN s.amount ELSE 0 END), 0) AS settled_by_py,
            COALESCE(SUM(CASE WHEN UPPER(s.payer) = 'KIGO' THEN s.amount ELSE 0 END), 0) AS settled_by_kigo
        FROM dev.settlements s
        WHERE (p_start_date IS NULL OR s.settlement_date >= p_start_date)
          AND (p_project_label IS NULL OR p_project_label = 'all' OR s.project_label = p_project_label)
          AND (p_goal_id IS NULL OR s.goal_id = p_goal_id)
    )
    SELECT e.py_credit, e.py_debit, s.settled_by_py, s.settled_by_kigo
    FROM exp_agg e CROSS JOIN setl_agg s;
$$;

GRANT EXECUTE ON FUNCTION dev.get_split_settlement_summary_v2(TEXT, UUID, DATE) TO anon, authenticated, service_role;

CREATE OR REPLACE FUNCTION dev.get_split_settlement_summary(
    p_project_label TEXT DEFAULT NULL,
    p_goal_id UUID DEFAULT NULL
) RETURNS TABLE (
    py_credit NUMERIC,
    py_debit NUMERIC,
    settled_by_py NUMERIC,
    settled_by_kigo NUMERIC
) LANGUAGE sql STABLE SET search_path = dev AS $$
    SELECT *
    FROM dev.get_split_settlement_summary_v2(
        p_project_label,
        p_goal_id,
        NULL
    );
$$;

GRANT EXECUTE ON FUNCTION dev.get_split_settlement_summary(TEXT, UUID) TO anon, authenticated, service_role;

CREATE OR REPLACE FUNCTION dev.get_split_settlement_breakdown(
    p_project_label TEXT DEFAULT NULL,
    p_goal_id UUID DEFAULT NULL,
    p_start_date DATE DEFAULT NULL
) RETURNS JSONB
LANGUAGE sql STABLE SET search_path = dev AS $$
    WITH filtered_exp AS (
        SELECT
            EXTRACT(YEAR FROM e.date)::INT AS yr,
            UPPER(e.paid_by) AS paid_by,
            UPPER(e.paid_for) AS paid_for,
            e.amount
        FROM dev.expenses e
        WHERE e.is_reviewed = TRUE
          AND e.is_dismissed = FALSE
          AND (p_start_date IS NULL OR e.date >= p_start_date)
    ),
    pair_agg AS (
        SELECT
            COUNT(*)::INT AS reviewed_count,
            COALESCE(SUM(CASE WHEN paid_by = 'PY' AND paid_for = 'BOTH' THEN amount ELSE 0 END), 0) AS py_both_raw,
            COALESCE(SUM(CASE WHEN paid_by = 'PY' AND paid_for = 'KIGO' THEN amount ELSE 0 END), 0) AS py_kigo_raw,
            COALESCE(SUM(CASE WHEN paid_by = 'PY' AND paid_for = 'PY' THEN amount ELSE 0 END), 0) AS py_py_raw,
            COALESCE(SUM(CASE WHEN paid_by = 'KIGO' AND paid_for = 'BOTH' THEN amount ELSE 0 END), 0) AS kigo_both_raw,
            COALESCE(SUM(CASE WHEN paid_by = 'KIGO' AND paid_for = 'PY' THEN amount ELSE 0 END), 0) AS kigo_py_raw,
            COALESCE(SUM(CASE WHEN paid_by = 'KIGO' AND paid_for = 'KIGO' THEN amount ELSE 0 END), 0) AS kigo_kigo_raw,
            COALESCE(SUM(CASE WHEN paid_by = 'BOTH' AND paid_for = 'BOTH' THEN amount ELSE 0 END), 0) AS both_both_raw
        FROM filtered_exp
    ),
    year_agg AS (
        SELECT
            yr AS year,
            COUNT(*)::INT AS count,
            COALESCE(SUM(amount), 0) AS raw_total,
            COALESCE(SUM(CASE
                WHEN paid_by = 'PY' AND paid_for = 'KIGO' THEN amount
                WHEN paid_by = 'PY' AND paid_for = 'BOTH' THEN amount * 0.5
                ELSE 0
            END), 0) AS py_credit,
            COALESCE(SUM(CASE
                WHEN paid_by = 'KIGO' AND paid_for = 'PY' THEN amount
                WHEN paid_by = 'KIGO' AND paid_for = 'BOTH' THEN amount * 0.5
                ELSE 0
            END), 0) AS py_debit
        FROM filtered_exp
        GROUP BY yr
        ORDER BY yr ASC
    ),
    setl_agg AS (
        SELECT
            COUNT(*)::INT AS settlement_count,
            COALESCE(SUM(CASE WHEN UPPER(s.payer) = 'PY' THEN s.amount ELSE 0 END), 0) AS settled_by_py,
            COALESCE(SUM(CASE WHEN UPPER(s.payer) = 'KIGO' THEN s.amount ELSE 0 END), 0) AS settled_by_kigo
        FROM dev.settlements s
        WHERE (p_start_date IS NULL OR s.settlement_date >= p_start_date)
          AND (p_project_label IS NULL OR p_project_label = 'all' OR s.project_label = p_project_label)
          AND (p_goal_id IS NULL OR s.goal_id = p_goal_id)
    )
    SELECT jsonb_build_object(
        'pairs', jsonb_build_object(
            'py_both_raw', p.py_both_raw,
            'py_kigo_raw', p.py_kigo_raw,
            'py_py_raw', p.py_py_raw,
            'kigo_both_raw', p.kigo_both_raw,
            'kigo_py_raw', p.kigo_py_raw,
            'kigo_kigo_raw', p.kigo_kigo_raw,
            'both_both_raw', p.both_both_raw
        ),
        'by_year', COALESCE(
            (
                SELECT jsonb_agg(
                    jsonb_build_object(
                        'year', y.year,
                        'raw_total', y.raw_total,
                        'py_credit', y.py_credit,
                        'py_debit', y.py_debit,
                        'count', y.count
                    )
                    ORDER BY y.year ASC
                )
                FROM year_agg y
            ),
            '[]'::jsonb
        ),
        'settled_by_py', s.settled_by_py,
        'settled_by_kigo', s.settled_by_kigo,
        'settlement_count', s.settlement_count,
        'reviewed_count', p.reviewed_count
    )
    FROM pair_agg p CROSS JOIN setl_agg s;
$$;

GRANT EXECUTE ON FUNCTION dev.get_split_settlement_breakdown(TEXT, UUID, DATE) TO anon, authenticated, service_role;

ALTER TABLE dev.settlements
    ADD COLUMN IF NOT EXISTS source_fingerprint TEXT;

CREATE UNIQUE INDEX IF NOT EXISTS idx_dev_settlements_source_fingerprint
    ON dev.settlements (source_fingerprint);

CREATE OR REPLACE FUNCTION dev.ingest_source_batch(
    p_source JSONB,
    p_inserts JSONB,
    p_reconciles JSONB
) RETURNS JSONB LANGUAGE plpgsql SECURITY DEFINER SET search_path = dev AS $$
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
            FALSE,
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
$$;

REVOKE ALL ON FUNCTION dev.ingest_source_batch(JSONB, JSONB, JSONB) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION dev.ingest_source_batch(JSONB, JSONB, JSONB) TO service_role;

-- 5. Expose dev schema to PostgREST
ALTER ROLE authenticator SET pgrst.db_schemas = 'public, dev';
NOTIFY pgrst, 'reload config';
