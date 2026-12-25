-- Private investments (startups, funds and similar holdings with no market price): one position per investment,
-- held in an account (the platform or the investing vehicle), and dated valuations ("marks") with their method,
-- source and rationale. An account with positions is valued by them; its ledger lines keep cost and cash flows.
CREATE TABLE private_positions (
  id TEXT PRIMARY KEY,
  account_id TEXT NOT NULL REFERENCES accounts(id),
  name TEXT NOT NULL,                -- the company (or fund) now
  name_at_investment TEXT,
  vehicle TEXT,                      -- the SPV, syndicate or fund the money went through
  holder TEXT,                       -- who invested, when an account holds several investors' positions
  kind TEXT NOT NULL DEFAULT 'company' CHECK (kind IN ('company', 'fund', 'fees')),
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'acquired', 'folded', 'ipo', 'exited')),
  invested_on TEXT NOT NULL,
  exited_on TEXT,
  invested TEXT NOT NULL,            -- USD put in (cost)
  distributions TEXT NOT NULL DEFAULT '0',   -- USD received back
  details TEXT,                      -- JSON: instrument, round, entry valuation or cap, fund look-through, notes
  origin TEXT NOT NULL,
  external_ref TEXT,
  created_at TEXT NOT NULL,
  UNIQUE (account_id, external_ref)
);
CREATE INDEX private_positions_account ON private_positions(account_id);

CREATE TABLE private_marks (
  id TEXT PRIMARY KEY,
  position_id TEXT NOT NULL REFERENCES private_positions(id) ON DELETE CASCADE,
  as_of TEXT NOT NULL,               -- the day the value holds from
  value TEXT NOT NULL,               -- USD value of the whole position (0 after an exit or a fold)
  method TEXT NOT NULL CHECK (method IN ('cost', 'round', 'exit', 'fold', 'update', 'platform', 'judgement', 'year_end')),
  source TEXT,
  rationale TEXT,
  inputs TEXT,                       -- JSON: the figures behind a computed mark (entry and new round valuation, …)
  origin TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX private_marks_position ON private_marks(position_id, as_of);
