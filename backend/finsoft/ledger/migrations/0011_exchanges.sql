-- Exchanges connected directly with a read-only API key (Kraken): one connection per ledger account, and every
-- ledger entry the exchange reports (staged here; only classification posts to the ledger). The key and secret
-- are never stored here: ``key_service``/``key_account`` name where the secret store keeps them.
CREATE TABLE exchange_connections (
  id TEXT PRIMARY KEY REFERENCES accounts(id),   -- the ledger account
  exchange TEXT NOT NULL CHECK (exchange IN ('kraken')),
  key_service TEXT NOT NULL,
  key_account TEXT NOT NULL,
  label TEXT,
  start TEXT,                                    -- entries before it are the books' (kept for review)
  status TEXT NOT NULL DEFAULT 'ok' CHECK (status IN ('ok', 'error', 'removed')),
  error TEXT,
  last_nonce INTEGER NOT NULL DEFAULT 0,
  balances TEXT,                                 -- JSON: the exchange's balances as last read
  balance_at TEXT,
  last_sync_at TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE exchange_entries (
  id TEXT PRIMARY KEY,                           -- the exchange's ledger entry id
  connection_id TEXT NOT NULL REFERENCES exchange_connections(id),
  refid TEXT NOT NULL,                           -- entries of one trade, transfer or reward share it
  time TEXT NOT NULL,
  type TEXT,
  subtype TEXT,
  asset TEXT NOT NULL,                           -- the exchange's code (XXBT, ETH2.S, ZUSD, …)
  coin TEXT NOT NULL,                            -- the ledger's asset (BTC, ETH, USD, …)
  amount TEXT NOT NULL,
  fee TEXT NOT NULL,
  balance TEXT,
  payload TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'waiting', 'posted', 'covered', 'before_start', 'ignored', 'unsupported')),
  reason TEXT,
  entry_id TEXT REFERENCES entries(id),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX exchange_entries_ref ON exchange_entries (connection_id, refid);
