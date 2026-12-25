-- Loans and mortgages through Plaid Liabilities. A loan institution is an item of its own (product
-- 'liabilities'): it has no transaction feed, only the lender's figures — balance, rate, escrow, last payment,
-- year-to-date principal and interest. Each change of those figures is kept as a snapshot so a payment can be
-- split into principal (the balance drop) and interest (the year-to-date interest added).
ALTER TABLE bank_items ADD COLUMN product TEXT NOT NULL DEFAULT 'transactions' CHECK (product IN ('transactions', 'liabilities'));

CREATE TABLE bank_loans (
  bank_account_id TEXT PRIMARY KEY REFERENCES bank_accounts(id),
  kind TEXT NOT NULL,                      -- mortgage | student
  details TEXT NOT NULL,                   -- JSON: Plaid's liability record as last received
  updated_at TEXT NOT NULL
);

CREATE TABLE bank_loan_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  bank_account_id TEXT NOT NULL REFERENCES bank_accounts(id),
  taken_at TEXT NOT NULL,
  balance TEXT,                            -- principal outstanding (Plaid's current balance)
  ytd_principal TEXT,
  ytd_interest TEXT,
  escrow_balance TEXT,
  last_payment_date TEXT,
  last_payment_amount TEXT
);
CREATE INDEX bank_loan_snapshots_account ON bank_loan_snapshots (bank_account_id, id);
