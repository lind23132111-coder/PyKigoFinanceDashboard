-- =====================================================================
-- Migration: 20261213_recurring_card_funding_v5_1.sql
-- Purpose:
--   Allow 'card_funding' in public.recurring_bills.bill_group so multi-tranche
--   credit card payments & account transfers can be aggregated monthly by
--   counterparty account without double-counting into living expenses.
-- =====================================================================

ALTER TABLE public.recurring_bills
    DROP CONSTRAINT IF EXISTS recurring_bills_bill_group_check;

ALTER TABLE public.recurring_bills
    ADD CONSTRAINT recurring_bills_bill_group_check
    CHECK (bill_group IN ('housing_transfer', 'living', 'installment', 'card_funding'));

NOTIFY pgrst, 'reload schema';
