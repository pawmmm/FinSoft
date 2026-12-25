-- Other numbers a connected card is used under: a virtual card, a reissued or replacement card, an authorised user's
-- card. A merchant shows the number the card was charged with; the bank feed reports the account's own last digits.
-- Matching a purchase's payment accepts the account's last digits or any of these (purchases/matching.py).
CREATE TABLE bank_card_numbers (
  bank_account_id TEXT NOT NULL REFERENCES bank_accounts(id),
  last4 TEXT NOT NULL CHECK (length(last4) = 4 AND last4 NOT GLOB '*[^0-9]*'),
  note TEXT,                         -- what it is, e.g. "virtual card"
  added_by TEXT NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (bank_account_id, last4)
);
