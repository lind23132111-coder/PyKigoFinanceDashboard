-- ============================================================================
-- Migration: 20261214_auto_couple_settlements
-- Purpose:
--   Add idempotent source_fingerprint tracking to public.settlements so
--   automated couple-to-couple bank transfers (PY <-> Kigo) can be recorded
--   directly into settlements without duplicating manual records or re-runs.
-- ============================================================================

ALTER TABLE public.settlements
    ADD COLUMN IF NOT EXISTS source_fingerprint TEXT;

-- Standard non-partial UNIQUE index (PostgreSQL NULLS DISTINCT allows unlimited manual NULL rows
-- while remaining compatible with PostgREST `on_conflict=source_fingerprint` without a WHERE predicate).
CREATE UNIQUE INDEX IF NOT EXISTS idx_settlements_source_fingerprint
    ON public.settlements (source_fingerprint);
