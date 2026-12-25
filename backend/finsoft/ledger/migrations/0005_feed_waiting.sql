-- Feed items can wait for the rest of a transaction's records ('incomplete') and record activity on chains
-- FinSoft has no reader for yet ('unsupported'); neither is a question. Earlier "cannot read" questions are
-- withdrawn and their transactions read again.
CREATE TABLE feed_items_new (
  id TEXT PRIMARY KEY,
  network TEXT NOT NULL,
  tx_hash TEXT NOT NULL,
  account_id TEXT NOT NULL REFERENCES accounts(id),
  source_id TEXT,
  occurred_at TEXT NOT NULL,
  payload TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('posted', 'question', 'covered', 'before_start', 'ignored', 'incomplete', 'unsupported')),
  reason TEXT,
  entry_id TEXT REFERENCES entries(id),
  question_id TEXT REFERENCES questions(id),
  created_at TEXT NOT NULL,
  UNIQUE (network, tx_hash, account_id)
);
INSERT INTO feed_items_new SELECT * FROM feed_items;
DROP TABLE feed_items;
ALTER TABLE feed_items_new RENAME TO feed_items;
CREATE INDEX feed_items_status ON feed_items(status);

UPDATE feed_items SET status = 'incomplete', reason = 'read again: its details are synced now', question_id = NULL
WHERE question_id IN (SELECT id FROM questions WHERE kind = 'undecoded' AND status = 'open');
UPDATE questions SET status = 'dismissed', answered_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now'),
       answer = '{"action": "withdrawn", "why": "not a question: FinSoft reads the transaction once its details are synced"}'
WHERE kind = 'undecoded' AND status = 'open';
