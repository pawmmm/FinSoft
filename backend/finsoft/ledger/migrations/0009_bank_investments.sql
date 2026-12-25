-- Brokerage accounts through Plaid Investments. An institution connected for investments is an item with
-- product 'investments' (bank_items is rebuilt to allow it). Its cash movements (dividends, interest, fees,
-- deposits, withdrawals) are staged in bank_transactions like a bank's and classified the same way; trades of
-- securities are staged in bank_trades; the broker's positions in bank_holdings; Plaid's securities in
-- bank_securities, each mapped to one of the ledger's assets (asked when FinSoft cannot tell which).
PRAGMA foreign_keys = OFF;
BEGIN;
CREATE TABLE bank_items_new (
  id TEXT PRIMARY KEY,
  institution_id TEXT,
  institution TEXT,
  environment TEXT NOT NULL,
  cursor TEXT,
  status TEXT NOT NULL DEFAULT 'ok' CHECK (status IN ('ok', 'login_required', 'error', 'removed')),
  error TEXT,
  update_status TEXT,
  last_sync_at TEXT,
  created_at TEXT NOT NULL,
  removed_at TEXT,
  product TEXT NOT NULL DEFAULT 'transactions' CHECK (product IN ('transactions', 'liabilities', 'investments'))
);
INSERT INTO bank_items_new SELECT id, institution_id, institution, environment, cursor, status, error, update_status, last_sync_at,
                                  created_at, removed_at, product FROM bank_items;
DROP TABLE bank_items;
ALTER TABLE bank_items_new RENAME TO bank_items;

CREATE TABLE bank_securities (
  id TEXT PRIMARY KEY,                     -- Plaid security_id
  asset_id TEXT REFERENCES assets(id),     -- the ledger's security (NULL until identified)
  ticker TEXT,
  name TEXT,
  cusip TEXT,
  isin TEXT,
  type TEXT,
  cash_equivalent INTEGER NOT NULL DEFAULT 0,
  close_price TEXT,
  close_price_as_of TEXT,
  updated_at TEXT NOT NULL
);

CREATE TABLE bank_holdings (
  bank_account_id TEXT NOT NULL REFERENCES bank_accounts(id),
  security_id TEXT NOT NULL REFERENCES bank_securities(id),
  quantity TEXT NOT NULL,
  price TEXT,
  price_as_of TEXT,
  value TEXT,
  cost_basis TEXT,                         -- the broker's total cost of the position (NULL: not reported)
  currency TEXT,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (bank_account_id, security_id)
);

CREATE TABLE bank_trades (
  id TEXT PRIMARY KEY,                     -- Plaid investment_transaction_id
  bank_account_id TEXT NOT NULL REFERENCES bank_accounts(id),
  security_id TEXT REFERENCES bank_securities(id),
  date TEXT NOT NULL,
  type TEXT,
  subtype TEXT,
  quantity TEXT NOT NULL,                  -- positive bought, negative sold
  price TEXT,
  amount TEXT NOT NULL,                    -- Plaid's sign: positive when cash left the account (a purchase)
  fees TEXT,
  name TEXT,
  currency TEXT,
  payload TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'unmapped', 'waiting', 'posted', 'covered', 'before_start',
                                                       'ignored', 'unsupported', 'question')),
  reason TEXT,
  entry_id TEXT REFERENCES entries(id),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX bank_trades_account ON bank_trades (bank_account_id, date);
COMMIT;
PRAGMA foreign_keys = ON;
