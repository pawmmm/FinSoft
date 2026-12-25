-- Itemised purchases from any merchant (online orders, receipts), submitted by agents (docs/mcp.md). A purchase is
-- keyed by its merchant and order number; its items carry the category the agent gave; its payments (card charges,
-- refunds, gift cards, points) are matched to the bank feed's transactions, and a matched charge is filed split by
-- its items' categories. Nothing here is a ledger entry: entries are posted by the bank feed.
CREATE TABLE merchants (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL UNIQUE COLLATE NOCASE,
  payee_patterns TEXT NOT NULL,      -- JSON: normalised words a bank payee or description contains for this merchant
  created_at TEXT NOT NULL
);

CREATE TABLE purchases (
  id TEXT PRIMARY KEY,
  merchant_id TEXT NOT NULL REFERENCES merchants(id),
  order_ref TEXT NOT NULL,
  ordered_on TEXT NOT NULL,
  subtotal TEXT NOT NULL,            -- the items
  tax TEXT NOT NULL DEFAULT '0',
  shipping TEXT NOT NULL DEFAULT '0',
  discount TEXT NOT NULL DEFAULT '0',
  total TEXT NOT NULL,
  url TEXT,
  books TEXT NOT NULL,               -- JSON: the books the submitting connection may use (where its payments may match)
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'matched', 'partly_matched')),
  evidence TEXT,                     -- JSON [{sha256, path, kind, bytes}]
  fingerprint TEXT NOT NULL,         -- what was submitted, to tell a resubmission from a change
  revision INTEGER NOT NULL DEFAULT 1,
  origin TEXT NOT NULL,              -- 'mcp:<client>'
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE (merchant_id, order_ref)
);

CREATE TABLE purchase_items (
  id TEXT PRIMARY KEY,
  purchase_id TEXT NOT NULL REFERENCES purchases(id) ON DELETE CASCADE,
  position INTEGER NOT NULL,
  item_ref TEXT NOT NULL,            -- the merchant's item id, else the position
  name TEXT NOT NULL,
  quantity TEXT NOT NULL DEFAULT '1',
  unit_price TEXT,
  amount TEXT NOT NULL,              -- the line's total before tax and shipping
  category TEXT,                     -- as the agent gave it: a category id or name (resolved in the paying owner's books)
  UNIQUE (purchase_id, item_ref)
);

CREATE TABLE purchase_payments (
  id TEXT PRIMARY KEY,
  purchase_id TEXT NOT NULL REFERENCES purchases(id) ON DELETE CASCADE,
  payment_ref TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('charge', 'refund')),
  paid_on TEXT NOT NULL,
  amount TEXT NOT NULL,              -- positive
  card_last4 TEXT,
  method TEXT NOT NULL DEFAULT 'card' CHECK (method IN ('card', 'gift_card', 'points', 'other')),
  items TEXT,                        -- JSON: the item_refs it covers (NULL: the order's items)
  status TEXT NOT NULL DEFAULT 'unmatched' CHECK (status IN ('unmatched', 'matched', 'asked', 'ambiguous', 'not_banked', 'kept')),
  reason TEXT,
  bank_transaction_id TEXT,
  entry_id TEXT REFERENCES entries(id),
  refile INTEGER NOT NULL DEFAULT 0, -- the owner chose the order's split for a charge they had filed
  matched_at TEXT,
  UNIQUE (purchase_id, payment_ref)
);
CREATE INDEX purchase_payments_open ON purchase_payments(status, amount);
CREATE INDEX purchase_payments_bank ON purchase_payments(bank_transaction_id);
