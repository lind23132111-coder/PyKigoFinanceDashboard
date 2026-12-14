-- ============================================================================
-- Migration: 20261214_aa_cutover_20260401
-- Purpose:
--   Formalize couple AA split cutover at 2026-04-01.
--   All expenses and settlements prior to 2026-04-01 were manually reconciled
--   and settled (CNY 2026 settlement) and are preserved read-only for history
--   without distorting the ongoing post-April AA balance.
--
-- Design:
--   - Introduce public.get_split_settlement_summary_v2(p_project_label, p_goal_id, p_start_date)
--     with default p_start_date = DATE '2026-04-01' and explicit SET search_path = public.
--   - Replace existing 2-arg public.get_split_settlement_summary(p_project_label, p_goal_id)
--     in-place (no DROP FUNCTION, zero PostgREST overload ambiguity) to delegate
--     to v2 with DATE '2026-04-01'.
-- ============================================================================

CREATE OR REPLACE FUNCTION public.get_split_settlement_summary_v2(
    p_project_label TEXT DEFAULT NULL,
    p_goal_id UUID DEFAULT NULL,
    p_start_date DATE DEFAULT DATE '2026-04-01'
) RETURNS TABLE (
    py_credit NUMERIC,
    py_debit NUMERIC,
    settled_by_py NUMERIC,
    settled_by_kigo NUMERIC
) LANGUAGE sql STABLE SET search_path = public AS $$
    WITH params AS (
        SELECT COALESCE(p_start_date, DATE '2026-04-01') AS start_date
    ),
    exp_agg AS (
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
        CROSS JOIN params p
        WHERE e.is_reviewed = TRUE
          AND e.is_dismissed = FALSE
          AND e.date >= p.start_date
    ),
    setl_agg AS (
        SELECT
            COALESCE(SUM(CASE WHEN UPPER(s.payer) = 'PY' THEN s.amount ELSE 0 END), 0) AS settled_by_py,
            COALESCE(SUM(CASE WHEN UPPER(s.payer) = 'KIGO' THEN s.amount ELSE 0 END), 0) AS settled_by_kigo
        FROM public.settlements s
        CROSS JOIN params p
        WHERE s.settlement_date >= p.start_date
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
        DATE '2026-04-01'
    );
$$;

GRANT EXECUTE ON FUNCTION public.get_split_settlement_summary(TEXT, UUID) TO anon, authenticated, service_role;
