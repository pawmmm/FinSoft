-- Retirement accounts are marked per account (IRA, Roth, 401(k), pension…): activity inside one is not taxed as it
-- happens, so a disposal's gain or loss goes to "Retirement account gains and losses" (not to realized gains), and
-- its income to categories of retirement accounts. Accounts of a retirement-plan owner start marked.
ALTER TABLE accounts ADD COLUMN retirement INTEGER NOT NULL DEFAULT 0;
UPDATE accounts SET retirement = 1 WHERE is_financial = 1 AND entity_id IN (SELECT id FROM entities WHERE kind = 'retirement_plan');
