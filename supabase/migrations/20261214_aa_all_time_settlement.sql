-- ============================================================================
-- Migration: 20261214_aa_all_time_settlement
-- Purpose:
--   Restore couple AA settlement aggregation to all-time (no date cutover)
--   while retaining automated ingestion cutover at 2026-04-01.
--   - public.get_split_settlement_summary_v2(p_project_label, p_goal_id, p_start_date DEFAULT NULL)
--     now aggregates all reviewed, non-dismissed expenses and all settlements
--     when p_start_date IS NULL, while preserving optional p_start_date filtering.
--   - public.get_split_settlement_summary(p_project_label, p_goal_id) delegates
--     to v2 with p_start_date = NULL.
-- ============================================================================

CREATE OR REPLACE FUNCTION public.get_split_settlement_summary_v2(
    p_project_label TEXT DEFAULT NULL,
    p_goal_id UUID DEFAULT NULL,
    p_start_date DATE DEFAULT NULL
) RETURNS TABLE (
    py_credit NUMERIC,
    py_debit NUMERIC,
    settled_by_py NUMERIC,
    settled_by_kigo NUMERIC
) LANGUAGE sql STABLE SET search_path = public AS $$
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
        FROM public.expenses e
        WHERE e.is_reviewed = TRUE
          AND e.is_dismissed = FALSE
          AND (p_start_date IS NULL OR e.date >= p_start_date)
    ),
    setl_agg AS (
        SELECT
            COALESCE(SUM(CASE WHEN UPPER(s.payer) = 'PY' THEN s.amount ELSE 0 END), 0) AS settled_by_py,
            COALESCE(SUM(CASE WHEN UPPER(s.payer) = 'KIGO' THEN s.amount ELSE 0 END), 0) AS settled_by_kigo
        FROM public.settlements s
        WHERE (p_start_date IS NULL OR s.settlement_date >= p_start_date)
          AND (p_project_label IS NULL OR p_project_label = 'all' OR s.project_label = p_project_label)
          AND (p_goal_id IS NULL OR s.goal_id = p_goal_id)
    )
    SELECT e.py_credit, e.py_debit, s.settled_by_py, s.settled_by_kigo
    FROM exp_agg e CROSS JOIN setl_agg s;
$$;

GRANT EXECUTE ON FUNCTION public.get_split_settlement_summary_v2(TEXT, UUID, DATE) TO anon, authenticated, service_role;

CREATE OR REPLACE FUNCTION public.get_split_settlement_summary(
    p_project_label TEXT DEFAULT NULL,
    p_goal_id UUID DEFAULT NULL
) RETURNS TABLE (
    py_credit NUMERIC,
    py_debit NUMERIC,
    settled_by_py NUMERIC,
    settled_by_kigo NUMERIC
) LANGUAGE sql STABLE SET search_path = public AS $$
    SELECT *
    FROM public.get_split_settlement_summary_v2(
        p_project_label,
        p_goal_id,
        NULL
    );
$$;

GRANT EXECUTE ON FUNCTION public.get_split_settlement_summary(TEXT, UUID) TO anon, authenticated, service_role;
