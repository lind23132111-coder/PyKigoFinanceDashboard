-- ============================================================================
-- Migration: 20261214_aa_settlement_breakdown
-- Purpose:
--   Provide a single-call DB-side breakdown RPC for the couple AA settlement
--   card so users can expand and verify exactly how py_credit, py_debit,
--   personal spend, settlements, and per-year totals reconcile to NT$0.
-- ============================================================================

CREATE OR REPLACE FUNCTION public.get_split_settlement_breakdown(
    p_project_label TEXT DEFAULT NULL,
    p_goal_id UUID DEFAULT NULL,
    p_start_date DATE DEFAULT NULL
) RETURNS JSONB
LANGUAGE sql STABLE SET search_path = public AS $$
    WITH filtered_exp AS (
        SELECT
            EXTRACT(YEAR FROM e.date)::INT AS yr,
            UPPER(e.paid_by) AS paid_by,
            UPPER(e.paid_for) AS paid_for,
            e.amount
        FROM public.expenses e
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
        FROM public.settlements s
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

GRANT EXECUTE ON FUNCTION public.get_split_settlement_breakdown(TEXT, UUID, DATE) TO anon, authenticated, service_role;
