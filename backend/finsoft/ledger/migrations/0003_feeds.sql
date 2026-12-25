-- Feeds: how far each sync source has been read, and what became of every transaction a feed saw.
CREATE TABLE feed_cursors (
  source_id TEXT PRIMARY KEY,              -- a sync source (crypto-ingestion.sqlite)
  last_rowid INTEGER NOT NULL,             -- the last sync record read
  updated_at TEXT NOT NULL
);

CREATE TABLE feed_items (
  id TEXT PRIMARY KEY,
  network TEXT NOT NULL,
  tx_hash TEXT NOT NULL,
  account_id TEXT NOT NULL REFERENCES accounts(id),
  source_id TEXT,
  occurred_at TEXT NOT NULL,
  payload TEXT NOT NULL,                   -- JSON: the movements seen
  status TEXT NOT NULL CHECK (status IN ('posted', 'question', 'covered', 'before_start', 'ignored')),
  reason TEXT,
  entry_id TEXT REFERENCES entries(id),
  question_id TEXT REFERENCES questions(id),
  created_at TEXT NOT NULL,
  UNIQUE (network, tx_hash, account_id)
);
CREATE INDEX feed_items_status ON feed_items(status);
CREATE INDEX entries_tx ON entries(tx_hash);
