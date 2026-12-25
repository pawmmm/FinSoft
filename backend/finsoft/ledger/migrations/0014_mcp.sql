-- Agents connect to FinSoft's MCP server through OAuth 2.1 (see docs/mcp.md): a client registers, the owner approves
-- it on the approval page (books and scopes), and the client receives short-lived access tokens and rotating refresh
-- tokens. Codes and tokens are stored only as SHA-256 hashes. A personal token is a grant with no OAuth client.
CREATE TABLE oauth_clients (
  id TEXT PRIMARY KEY,               -- the client_id given at registration
  name TEXT,
  info TEXT NOT NULL,                -- JSON: the registered client information (redirect URIs, auth method, scope)
  registered_at TEXT NOT NULL
);

CREATE TABLE oauth_requests (       -- an authorization waiting for the owner's approval
  id TEXT PRIMARY KEY,
  client_id TEXT NOT NULL REFERENCES oauth_clients(id) ON DELETE CASCADE,
  params TEXT NOT NULL,              -- JSON: redirect URI, state, scopes, code challenge, resource
  created_at TEXT NOT NULL,
  expires_at INTEGER NOT NULL,       -- unix seconds
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'approved', 'denied'))
);

CREATE TABLE oauth_grants (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL CHECK (kind IN ('oauth', 'personal')),
  client_id TEXT REFERENCES oauth_clients(id),
  name TEXT NOT NULL,                -- shown on Connected apps and in the audit log (mcp:<name>)
  approved_by TEXT NOT NULL,
  scopes TEXT NOT NULL,              -- JSON list
  books TEXT NOT NULL,               -- JSON list of book ids
  approved_at TEXT NOT NULL,
  revoked_at TEXT,
  last_used_at TEXT,
  last_tool TEXT
);

CREATE TABLE oauth_codes (
  code_hash TEXT PRIMARY KEY,
  grant_id TEXT NOT NULL REFERENCES oauth_grants(id),
  client_id TEXT NOT NULL,
  redirect_uri TEXT NOT NULL,
  redirect_uri_explicit INTEGER NOT NULL,
  code_challenge TEXT NOT NULL,
  scopes TEXT NOT NULL,
  resource TEXT,
  expires_at INTEGER NOT NULL,
  used_at TEXT
);

CREATE TABLE oauth_tokens (
  token_hash TEXT PRIMARY KEY,
  grant_id TEXT NOT NULL REFERENCES oauth_grants(id),
  kind TEXT NOT NULL CHECK (kind IN ('access', 'refresh', 'personal')),
  scopes TEXT NOT NULL,
  resource TEXT,
  expires_at INTEGER,                -- unix seconds; NULL: until revoked (personal tokens)
  created_at TEXT NOT NULL,
  revoked_at TEXT,
  replaced_by TEXT                   -- a refresh token rotated into another
);
CREATE INDEX oauth_tokens_grant ON oauth_tokens(grant_id);
