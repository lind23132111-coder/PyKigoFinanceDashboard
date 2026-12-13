-- =====================================================================
-- Sync Script: sync_dev_schema_v5_1.sql
-- Purpose:
--   Mirror 'card_funding' bill_group constraint into dev.recurring_bills.
-- =====================================================================

ALTER TABLE dev.recurring_bills
    DROP CONSTRAINT IF EXISTS recurring_bills_bill_group_check;

ALTER TABLE dev.recurring_bills
    ADD CONSTRAINT recurring_bills_bill_group_check
    CHECK (bill_group IN ('housing_transfer', 'living', 'installment', 'card_funding'));

NOTIFY pgrst, 'reload schema';
