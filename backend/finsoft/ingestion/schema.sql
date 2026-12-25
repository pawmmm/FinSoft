PRAGMA application_id = 1179209289;
PRAGMA user_version = 1;
CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
CREATE TABLE owners(
 id TEXT PRIMARY KEY, label TEXT NOT NULL, tax_scope TEXT NOT NULL,
 created_at TEXT NOT NULL
);
CREATE TABLE credentials(
 id TEXT PRIMARY KEY, provider TEXT NOT NULL, label TEXT NOT NULL,
 configured INTEGER NOT NULL DEFAULT 0, last_nonce INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE sources(
 id TEXT PRIMARY KEY, label TEXT NOT NULL, provider TEXT NOT NULL,
 owner_id TEXT REFERENCES owners(id), credential_id TEXT NOT NULL REFERENCES credentials(id),
 config_json TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE jobs(
 id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(id),
 mode TEXT NOT NULL, status TEXT NOT NULL, plan_json TEXT NOT NULL,
 request_limit INTEGER NOT NULL, requests_used INTEGER NOT NULL DEFAULT 0,
 error_code TEXT, message TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX one_open_job_per_source ON jobs(source_id)
 WHERE status IN ('queued','running','paused','blocked');
CREATE TABLE job_streams(
 job_id TEXT NOT NULL REFERENCES jobs(id), name TEXT NOT NULL,
 cursor_json TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL DEFAULT 'queued',
 pages INTEGER NOT NULL DEFAULT 0, new_records INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(job_id,name)
);
CREATE TABLE payloads(
 sha256 TEXT PRIMARY KEY, body BLOB NOT NULL, bytes INTEGER NOT NULL,
 content_type TEXT NOT NULL
);
CREATE TABLE fetches(
 id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id), stream TEXT NOT NULL,
 requested_at TEXT NOT NULL, request_json TEXT NOT NULL, http_status INTEGER,
 payload_sha256 TEXT REFERENCES payloads(sha256)
);
CREATE TABLE records(
 id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(id),
 family TEXT NOT NULL, external_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
 record_json TEXT NOT NULL, observed_at TEXT NOT NULL,
 fetch_id TEXT NOT NULL REFERENCES fetches(id), job_id TEXT NOT NULL REFERENCES jobs(id),
 tx_hash TEXT, block_number INTEGER,
 UNIQUE(source_id,family,external_id,fingerprint)
);
CREATE INDEX source_records ON records(source_id,observed_at DESC,id);
CREATE INDEX receipt_candidates ON records(source_id,tx_hash,block_number);
CREATE TABLE coverage(
 id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(id),
 job_id TEXT NOT NULL REFERENCES jobs(id), stream TEXT NOT NULL,
 range_start TEXT, range_end TEXT, anchor_json TEXT NOT NULL,
 status TEXT NOT NULL, recorded_at TEXT NOT NULL, UNIQUE(job_id,stream)
);
CREATE TABLE checkpoints(
 source_id TEXT NOT NULL REFERENCES sources(id), stream TEXT NOT NULL,
 range_end TEXT NOT NULL, anchor_json TEXT NOT NULL,
 PRIMARY KEY(source_id,stream)
);
CREATE TRIGGER preserve_payloads_update BEFORE UPDATE ON payloads BEGIN SELECT RAISE(ABORT,'immutable payload'); END;
CREATE TRIGGER preserve_payloads_delete BEFORE DELETE ON payloads BEGIN SELECT RAISE(ABORT,'immutable payload'); END;
CREATE TRIGGER preserve_fetches_update BEFORE UPDATE ON fetches BEGIN SELECT RAISE(ABORT,'immutable fetch'); END;
CREATE TRIGGER preserve_fetches_delete BEFORE DELETE ON fetches BEGIN SELECT RAISE(ABORT,'immutable fetch'); END;
CREATE TRIGGER preserve_records_update BEFORE UPDATE ON records BEGIN SELECT RAISE(ABORT,'immutable record'); END;
CREATE TRIGGER preserve_records_delete BEFORE DELETE ON records BEGIN SELECT RAISE(ABORT,'immutable record'); END;
