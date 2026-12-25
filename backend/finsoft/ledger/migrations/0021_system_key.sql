-- The accounts FinSoft names and posts to itself (fees, crypto income, realized gains by term, clearing and transfer
-- accounts, opening balances…) are found by a stable key, not their name, so the owner may rename them.
ALTER TABLE accounts ADD COLUMN system_key TEXT;
UPDATE accounts SET system_key = subtype || ':' || name
  WHERE is_financial = 0 AND subtype IS NOT NULL
    AND (subtype != 'category' OR name IN ('Gambling', 'Retirement accounts income', 'Retirement account expense', 'Dividend income'));
CREATE INDEX accounts_system_key ON accounts(entity_id, type, system_key);
