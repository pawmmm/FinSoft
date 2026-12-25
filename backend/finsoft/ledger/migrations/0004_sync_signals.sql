-- Change checks: the last cheap signal of each wallet source (balance, newest signature, transaction
-- count) and each chain's last checked block; a wallet syncs only when its signal changes.
CREATE TABLE sync_signals (
  key TEXT PRIMARY KEY,                    -- 'source:<sync source id>' or 'net:<network>'
  value TEXT NOT NULL,                     -- JSON
  checked_at TEXT NOT NULL,
  changed_at TEXT
);
