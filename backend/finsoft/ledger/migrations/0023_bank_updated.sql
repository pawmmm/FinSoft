-- When Plaid last fetched fresh data from the institution (Plaid's item status, last_successful_update), as of the
-- last sync. A sync only receives what Plaid already has, so this — not last_sync_at — tells how current an
-- institution's transactions are. NULL: not reported (liabilities) or not synced since this column was added.
ALTER TABLE bank_items ADD COLUMN bank_updated_at TEXT;
