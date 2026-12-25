-- Readings of property accounts' values (real estate, vehicles, equipment): what the property is worth from a day on,
-- by whom and how (an online estimate, an appraisal, a sale price, the owner's judgement). Each active reading is
-- posted to the ledger as a revaluation entry (property/service.py); this table keeps its provenance. A value far from
-- the balance waits for the owner (status 'pending', with a question) before it is posted.
CREATE TABLE account_valuations (
  id TEXT PRIMARY KEY,
  account_id TEXT NOT NULL REFERENCES accounts(id),
  as_of TEXT NOT NULL,               -- the day the value holds from
  value TEXT NOT NULL,               -- USD
  low TEXT,                          -- the source's range, when it gives one
  high TEXT,
  source TEXT NOT NULL,              -- who says so: an estimate service, an appraiser, the owner
  method TEXT NOT NULL CHECK (method IN ('estimate', 'appraisal', 'sale', 'judgement')),
  url TEXT,
  evidence TEXT,                     -- JSON: {sha256, path, kind} of what the value was read from
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'pending', 'rejected')),
  origin TEXT NOT NULL,              -- 'mcp:<client>', 'manual'
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE (account_id, as_of, source)
);
CREATE INDEX account_valuations_account ON account_valuations(account_id, as_of);
