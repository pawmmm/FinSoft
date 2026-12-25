-- When Plaid's own last attempt to fetch from the institution failed (Plaid's item status, last_failed_update), as
-- of the last sync. Later than bank_updated_at: Plaid cannot reach the institution, which is different from its
-- next fetch simply not having happened yet. NULL: no failure reported, or not synced since this column was added.
ALTER TABLE bank_items ADD COLUMN bank_failed_at TEXT;
