-- FinSoft ledger of record: a double-entry general ledger for several entities, viewed as books.
-- Amounts and quantities are exact decimal strings. Debits are positive, credits negative; the
-- lines of an entry balance for each entity. See docs/architecture.md.

CREATE TABLE entities (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('individual', 's_corp', 'company', 'retirement_plan')),
  taxable INTEGER NOT NULL DEFAULT 1,
  basis TEXT NOT NULL DEFAULT 'cash' CHECK (basis IN ('cash', 'accrual')),
  fiscal_year_start TEXT NOT NULL DEFAULT '01-01',      -- MM-DD
  closed_on TEXT,                                       -- the entity itself (e.g. a dissolved company)
  created_at TEXT NOT NULL
);

CREATE TABLE books (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('personal', 'company')),
  position INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE book_entities (
  book_id TEXT NOT NULL REFERENCES books(id) ON DELETE CASCADE,
  entity_id TEXT NOT NULL REFERENCES entities(id),
  PRIMARY KEY (book_id, entity_id)
);

-- Chart of accounts, per entity. Financial accounts (bank, card, wallet, …) are balance-sheet
-- accounts with is_financial = 1; personal books call income and expense accounts categories.
CREATE TABLE accounts (
  id TEXT PRIMARY KEY,
  entity_id TEXT NOT NULL REFERENCES entities(id),
  parent_id TEXT REFERENCES accounts(id),
  type TEXT NOT NULL CHECK (type IN ('asset', 'liability', 'equity', 'income', 'expense')),
  subtype TEXT,              -- bank, credit_card, cash, loan, investment, property, vehicle, asset, crypto_wallet,
                             -- crypto_exchange, crypto_service, clearing, opening_balance, transfers, contributions,
                             -- distributions, due_from, due_to, realized_gain, …
  name TEXT NOT NULL,
  number TEXT,
  is_financial INTEGER NOT NULL DEFAULT 0,
  custody TEXT CHECK (custody IN ('self', 'broker', 'custodial')),
  institution TEXT,
  opened_on TEXT,
  closed_on TEXT,
  is_hidden INTEGER NOT NULL DEFAULT 0,
  placement TEXT,            -- books view override: 'group/subgroup'
  asset_class TEXT,          -- books view override for unconventional holdings (art, startups)
  secured_by TEXT REFERENCES accounts(id),
  connection_id TEXT,
  origin TEXT NOT NULL,      -- 'manual', 'seed', 'feed:<connection>', 'import:<system>'
  origin_ref TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX accounts_entity ON accounts(entity_id, type);
CREATE UNIQUE INDEX accounts_name ON accounts(entity_id, coalesce(parent_id, ''), type, name);

CREATE TABLE account_addresses (
  account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  network TEXT NOT NULL,
  address TEXT NOT NULL,
  label TEXT,
  PRIMARY KEY (account_id, network, address)
);

CREATE TABLE assets (
  id TEXT PRIMARY KEY,       -- 'USD', a coin ('BTC'), 'security:<n>', or a token id
  kind TEXT NOT NULL CHECK (kind IN ('currency', 'security', 'crypto', 'nft', 'property')),
  symbol TEXT,
  name TEXT,
  network TEXT,
  contract TEXT,
  decimals INTEGER,
  excluded TEXT              -- reason it is not a holding (spam, …)
);

CREATE TABLE entries (
  id TEXT PRIMARY KEY,
  occurred_on TEXT NOT NULL,
  occurred_at TEXT,
  kind TEXT NOT NULL,        -- payment, deposit, transfer, trade, income, opening, adjustment, journal, history
  payee TEXT,
  memo TEXT,
  note TEXT,                 -- the owner's or FinSoft's note on the transaction
  number TEXT,
  tx_hash TEXT,
  origin TEXT NOT NULL,      -- 'seed:<system>', 'feed:<connection>', 'question:<id>', 'manual', 'import:<system>'
  external_id TEXT,
  status TEXT NOT NULL DEFAULT 'posted' CHECK (status IN ('posted', 'void')),
  link_id TEXT,              -- entries of different entities recording one movement share a link id
  created_at TEXT NOT NULL,
  UNIQUE (origin, external_id)
);
CREATE INDEX entries_day ON entries(occurred_on);
CREATE INDEX entries_link ON entries(link_id);

-- A line posts a USD amount to an account; lines on accounts that hold assets also carry the asset
-- and quantity (USD cash: quantity = amount). 'history' entries carry quantities only (amount 0).
CREATE TABLE lines (
  id TEXT PRIMARY KEY,
  entry_id TEXT NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
  account_id TEXT NOT NULL REFERENCES accounts(id),
  amount TEXT NOT NULL,
  asset_id TEXT REFERENCES assets(id),
  quantity TEXT,
  role TEXT,                 -- principal, fee, cost, value, gain, counter, …
  action TEXT,               -- investment action (Bought, Sold, Div, ReinvDiv, …)
  memo TEXT,
  network TEXT,              -- crypto: the chain of the movement
  token_id TEXT,             -- crypto: the token the movement was recorded in
  cleared TEXT,
  origin_ref TEXT,
  position INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX lines_entry ON lines(entry_id);
CREATE INDEX lines_account ON lines(account_id, asset_id);

CREATE TABLE line_tags (
  line_id TEXT NOT NULL REFERENCES lines(id) ON DELETE CASCADE,
  tag TEXT NOT NULL,
  PRIMARY KEY (line_id, tag)
);

-- Tax lots: an acquisition held in one account. Reliefs record what a disposal used.
CREATE TABLE lots (
  id TEXT PRIMARY KEY,
  account_id TEXT NOT NULL REFERENCES accounts(id),
  asset_id TEXT NOT NULL REFERENCES assets(id),
  acquired_on TEXT NOT NULL,
  quantity TEXT NOT NULL,    -- remaining
  cost TEXT,                 -- remaining cost; NULL = unknown
  original_quantity TEXT NOT NULL,
  original_cost TEXT,
  line_id TEXT REFERENCES lines(id),
  origin TEXT NOT NULL,      -- purchase, income, transfer, opening, seed, …
  parent_lot_id TEXT REFERENCES lots(id),
  created_at TEXT NOT NULL
);
CREATE INDEX lots_holding ON lots(account_id, asset_id);

CREATE TABLE reliefs (
  id TEXT PRIMARY KEY,
  entry_id TEXT NOT NULL REFERENCES entries(id),
  line_id TEXT REFERENCES lines(id),
  lot_id TEXT REFERENCES lots(id),
  account_id TEXT NOT NULL REFERENCES accounts(id),
  asset_id TEXT NOT NULL REFERENCES assets(id),
  quantity TEXT NOT NULL,
  acquired_on TEXT NOT NULL,
  cost TEXT,                 -- NULL = unknown basis
  proceeds TEXT,
  term TEXT NOT NULL CHECK (term IN ('short', 'long')),
  kind TEXT NOT NULL,        -- sale, trade, payment, gambling deposit, fee, …
  method TEXT NOT NULL,      -- how the lots were identified
  identified_at TEXT NOT NULL
);
CREATE INDEX reliefs_entry ON reliefs(entry_id);

CREATE TABLE prices (
  asset_id TEXT NOT NULL REFERENCES assets(id),
  at TEXT NOT NULL,          -- ISO time; a daily close is stored at the day's end, 'YYYY-MM-DDT23:59:59Z'
  price TEXT NOT NULL,
  source TEXT NOT NULL,
  grade TEXT NOT NULL CHECK (grade IN ('market', 'valuation', 'recorded')),
  PRIMARY KEY (asset_id, at, source)
);

CREATE TABLE rules (
  id TEXT PRIMARY KEY,
  scope TEXT NOT NULL,       -- 'global', 'entity:<id>', 'book:<id>'
  kind TEXT NOT NULL,        -- company, intercompany_note, income_receipt, lot_method, …
  params TEXT NOT NULL,      -- JSON
  description TEXT,
  effective_from TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE questions (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,        -- unknown_outflow, unknown_inflow, complex, …
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'answered', 'dismissed')),
  account_id TEXT REFERENCES accounts(id),
  occurred_at TEXT,
  summary TEXT NOT NULL,
  payload TEXT NOT NULL,     -- JSON: the staged movement
  answer TEXT,               -- JSON
  entry_id TEXT REFERENCES entries(id),
  origin TEXT NOT NULL,
  external_id TEXT,
  created_at TEXT NOT NULL,
  answered_at TEXT,
  UNIQUE (origin, external_id)
);

-- Closed periods: entries dated on or before closed_through are locked for that entity.
CREATE TABLE periods (
  entity_id TEXT PRIMARY KEY REFERENCES entities(id),
  closed_through TEXT NOT NULL,
  note TEXT
);

CREATE TABLE settings (
  name TEXT PRIMARY KEY,
  value TEXT NOT NULL        -- JSON
);

CREATE TABLE audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  subject TEXT,
  detail TEXT                -- JSON
);
