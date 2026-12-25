CREATE TABLE wallet_registry(
 id TEXT PRIMARY KEY, label TEXT NOT NULL, kind TEXT NOT NULL,
 network TEXT, identifier TEXT NOT NULL, details_json TEXT NOT NULL,
 status TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE wallet_aliases(
 import_key TEXT PRIMARY KEY, wallet_id TEXT NOT NULL REFERENCES wallet_registry(id),
 label TEXT NOT NULL, sheet TEXT NOT NULL, row_number INTEGER NOT NULL,
 source_sha256 TEXT NOT NULL, original_json TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE wallet_sources(
 wallet_id TEXT NOT NULL REFERENCES wallet_registry(id),
 source_id TEXT NOT NULL REFERENCES sources(id),
 relationship TEXT NOT NULL, PRIMARY KEY(wallet_id,source_id)
);
CREATE TABLE source_revisions(
 id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(id),
 previous_config_json TEXT NOT NULL, config_json TEXT NOT NULL, recorded_at TEXT NOT NULL
);
CREATE TRIGGER preserve_source_revisions_update BEFORE UPDATE ON source_revisions BEGIN SELECT RAISE(ABORT,'immutable source configuration history'); END;
CREATE TRIGGER preserve_source_revisions_delete BEFORE DELETE ON source_revisions BEGIN SELECT RAISE(ABORT,'immutable source configuration history'); END;
CREATE TRIGGER preserve_wallet_aliases_update BEFORE UPDATE ON wallet_aliases BEGIN SELECT RAISE(ABORT,'immutable wallet input'); END;
CREATE TRIGGER preserve_wallet_aliases_delete BEFORE DELETE ON wallet_aliases BEGIN SELECT RAISE(ABORT,'immutable wallet input'); END;
PRAGMA user_version=2;
