-- A payment made with a card that belongs to another book (a company card used for an order submitted to the personal
-- book): 'elsewhere'. It cannot match here; the charge is that book's. Rebuilt to widen the status check.
CREATE TABLE purchase_payments_new (
  id TEXT PRIMARY KEY,
  purchase_id TEXT NOT NULL REFERENCES purchases(id) ON DELETE CASCADE,
  payment_ref TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('charge', 'refund')),
  paid_on TEXT NOT NULL,
  amount TEXT NOT NULL,              -- positive
  card_last4 TEXT,
  method TEXT NOT NULL DEFAULT 'card' CHECK (method IN ('card', 'gift_card', 'points', 'other')),
  items TEXT,                        -- JSON: the item_refs it covers (NULL: the order's items)
  status TEXT NOT NULL DEFAULT 'unmatched'
    CHECK (status IN ('unmatched', 'matched', 'asked', 'ambiguous', 'not_banked', 'kept', 'elsewhere')),
  reason TEXT,
  bank_transaction_id TEXT,
  entry_id TEXT REFERENCES entries(id),
  refile INTEGER NOT NULL DEFAULT 0, -- the owner chose the order's split for a charge they had filed
  matched_at TEXT,
  UNIQUE (purchase_id, payment_ref)
);
INSERT INTO purchase_payments_new SELECT id, purchase_id, payment_ref, kind, paid_on, amount, card_last4, method, items, status, reason,
  bank_transaction_id, entry_id, refile, matched_at FROM purchase_payments;
DROP TABLE purchase_payments;
ALTER TABLE purchase_payments_new RENAME TO purchase_payments;
CREATE INDEX purchase_payments_open ON purchase_payments(status, amount);
CREATE INDEX purchase_payments_bank ON purchase_payments(bank_transaction_id);
