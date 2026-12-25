-- Banks and cards through Plaid: connected institutions (items), their accounts mapped to ledger accounts,
-- and every transaction the feed received (staged here; only classification posts to the ledger).
-- Access tokens are never stored here: they live in the secret store under the item's id.
CREATE TABLE bank_items (
  id TEXT PRIMARY KEY,                     -- Plaid item_id
  institution_id TEXT,
  institution TEXT,
  environment TEXT NOT NULL,               -- sandbox | production
  cursor TEXT,                             -- transactions/sync cursor (NULL: from the start)
  status TEXT NOT NULL DEFAULT 'ok' CHECK (status IN ('ok', 'login_required', 'error', 'removed')),
  error TEXT,
  update_status TEXT,                      -- Plaid's transactions_update_status
  last_sync_at TEXT,
  created_at TEXT NOT NULL,
  removed_at TEXT
);

CREATE TABLE bank_accounts (
  id TEXT PRIMARY KEY,                     -- Plaid account_id
  item_id TEXT NOT NULL REFERENCES bank_items(id),
  account_id TEXT REFERENCES accounts(id), -- the ledger account (NULL until the owner maps it)
  mode TEXT NOT NULL DEFAULT 'on' CHECK (mode IN ('on', 'off')),
  name TEXT,
  official_name TEXT,
  mask TEXT,
  type TEXT,                               -- depository, credit, loan, investment, other
  subtype TEXT,
  currency TEXT,
  balance_current TEXT,
  balance_available TEXT,
  balance_limit TEXT,
  balance_at TEXT,
  start TEXT,                              -- feed start: transactions before it are already in the books (NULL: whole history)
  created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX bank_accounts_ledger ON bank_accounts(account_id) WHERE account_id IS NOT NULL;

CREATE TABLE bank_transactions (
  id TEXT PRIMARY KEY,                     -- Plaid transaction_id
  bank_account_id TEXT NOT NULL REFERENCES bank_accounts(id),
  date TEXT NOT NULL,
  authorized_date TEXT,
  amount TEXT NOT NULL,                    -- Plaid's sign: positive = money left the account
  currency TEXT,
  name TEXT,
  merchant_name TEXT,
  merchant_entity_id TEXT,
  category TEXT,                           -- personal_finance_category.primary
  category_detailed TEXT,
  pending INTEGER NOT NULL DEFAULT 0,
  pending_transaction_id TEXT,
  payload TEXT NOT NULL,                   -- JSON: the transaction as received
  status TEXT NOT NULL DEFAULT 'new' CHECK (status IN (
    'new', 'pending', 'unmapped', 'waiting', 'posted', 'question', 'covered', 'before_start', 'ignored', 'removed', 'unsupported')),
  reason TEXT,
  entry_id TEXT REFERENCES entries(id),
  question_id TEXT REFERENCES questions(id),
  matched_id TEXT,                         -- the other side of a transfer between connected accounts
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX bank_transactions_status ON bank_transactions(status);
CREATE INDEX bank_transactions_account ON bank_transactions(bank_account_id, date);
