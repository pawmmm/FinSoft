"""Clients, approvals and tokens of the MCP server (the repository: SQL only, no protocol).

A client registers (OAuth dynamic registration), asks to be authorized (a *request*), and the owner approves it
on the approval page: that makes a *grant* (books and scopes) and a one-time code. The code is exchanged for an
access token (1 hour) and a refresh token (30 days, rotated on every use; a rotated token used again revokes the
grant). A personal token is a grant with no OAuth client and one long-lived token. Codes and tokens are stored as
SHA-256 hashes only."""

import hashlib
import json
import secrets
import time

from ..ledger import store

ACCESS_SECONDS = 3600
REFRESH_SECONDS = 30 * 24 * 3600
CODE_SECONDS = 300
REQUEST_SECONDS = 600
UNAPPROVED_CLIENT_SECONDS = 24 * 3600
TOUCH_SECONDS = 60                 # last use is recorded at most once a minute per grant


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _token(prefix):
    return f"{prefix}_{secrets.token_urlsafe(32)}"


class GrantStore:
    def __init__(self, ledger_path):
        self.path = ledger_path
        self._touched = {}

    def _db(self):
        return store.connect(self.path)

    # ---- clients ---------------------------------------------------------------------------
    def register_client(self, client_id, name, info):
        db = self._db()
        try:
            with db:
                cutoff = time.time() - UNAPPROVED_CLIENT_SECONDS
                for (old,) in db.execute("SELECT c.id FROM oauth_clients c WHERE NOT EXISTS (SELECT 1 FROM oauth_grants g "
                                         "WHERE g.client_id = c.id) AND c.registered_at < ?",
                                         (time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(cutoff)),)).fetchall():
                    db.execute("DELETE FROM oauth_requests WHERE client_id = ?", (old,))
                    db.execute("DELETE FROM oauth_clients WHERE id = ?", (old,))
                db.execute("INSERT INTO oauth_clients (id, name, info, registered_at) VALUES (?,?,?,?)",
                           (client_id, name, json.dumps(info, sort_keys=True), store.now()))
        finally:
            db.close()

    def client(self, client_id):
        db = self._db()
        try:
            row = db.execute("SELECT info FROM oauth_clients WHERE id = ?", (client_id,)).fetchone()
            return None if row is None else json.loads(row[0])
        finally:
            db.close()

    # ---- authorization requests --------------------------------------------------------------
    def create_request(self, client_id, params):
        request_id = secrets.token_urlsafe(18)
        db = self._db()
        try:
            with db:
                db.execute("DELETE FROM oauth_requests WHERE expires_at < ?", (int(time.time()),))
                db.execute("INSERT INTO oauth_requests (id, client_id, params, created_at, expires_at) VALUES (?,?,?,?,?)",
                           (request_id, client_id, json.dumps(params, sort_keys=True), store.now(), int(time.time()) + REQUEST_SECONDS))
        finally:
            db.close()
        return request_id

    def request(self, request_id):
        """An open, unexpired request with its client: {id, client_id, client_name, params, redirect_host}; else None."""
        db = self._db()
        try:
            row = db.execute("SELECT r.id, r.client_id, r.params, c.name, c.info FROM oauth_requests r JOIN oauth_clients c ON c.id = r.client_id "
                             "WHERE r.id = ? AND r.status = 'open' AND r.expires_at >= ?", (request_id, int(time.time()))).fetchone()
            if row is None:
                return None
            return {"id": row[0], "client_id": row[1], "params": json.loads(row[2]), "client_name": row[3], "client": json.loads(row[4])}
        finally:
            db.close()

    def approve(self, request_id, scopes, books, approved_by):
        """Approve a request: a grant (replacing the client's earlier grants) and a one-time code. Returns
        (request, code)."""
        found = self.request(request_id)
        if found is None:
            raise KeyError(request_id)
        params, code = found["params"], _token("fs_code")
        db = self._db()
        try:
            with db:
                if db.execute("UPDATE oauth_requests SET status = 'approved' WHERE id = ? AND status = 'open'", (request_id,)).rowcount != 1:
                    raise KeyError(request_id)
                for (old,) in db.execute("SELECT id FROM oauth_grants WHERE client_id = ? AND revoked_at IS NULL", (found["client_id"],)).fetchall():
                    self._revoke(db, old)
                grant_id = store.new_id("grant")
                name = found["client_name"] or "MCP client"
                db.execute("INSERT INTO oauth_grants (id, kind, client_id, name, approved_by, scopes, books, approved_at) VALUES (?,?,?,?,?,?,?,?)",
                           (grant_id, "oauth", found["client_id"], name, approved_by, json.dumps(scopes), json.dumps(books), store.now()))
                db.execute("INSERT INTO oauth_codes (code_hash, grant_id, client_id, redirect_uri, redirect_uri_explicit, code_challenge, scopes, "
                           "resource, expires_at) VALUES (?,?,?,?,?,?,?,?,?)",
                           (digest(code), grant_id, found["client_id"], params["redirect_uri"], int(params["redirect_uri_explicit"]),
                            params["code_challenge"], json.dumps(scopes), params.get("resource"), int(time.time()) + CODE_SECONDS))
                store.Ledger(db, approved_by).log("mcp_approve", grant_id, {"client": name, "scopes": scopes, "books": books})
        finally:
            db.close()
        return found, code

    def deny(self, request_id, actor):
        found = self.request(request_id)
        if found is None:
            raise KeyError(request_id)
        db = self._db()
        try:
            with db:
                db.execute("UPDATE oauth_requests SET status = 'denied' WHERE id = ?", (request_id,))
                store.Ledger(db, actor).log("mcp_deny", found["client_id"], {"client": found["client_name"]})
        finally:
            db.close()
        return found

    # ---- codes and tokens ------------------------------------------------------------------
    def code(self, client_id, code):
        db = self._db()
        try:
            row = db.execute("SELECT c.*, g.revoked_at FROM oauth_codes c JOIN oauth_grants g ON g.id = c.grant_id WHERE c.code_hash = ? "
                             "AND c.client_id = ?", (digest(code), client_id)).fetchone()
            if row is None or row["used_at"] or row["revoked_at"] or row["expires_at"] < time.time():
                return None
            return dict(row)
        finally:
            db.close()

    def _issue(self, db, grant_id, scopes, resource):
        access, refresh = _token("fs_at"), _token("fs_rt")
        moment, created = int(time.time()), store.now()
        db.execute("INSERT INTO oauth_tokens (token_hash, grant_id, kind, scopes, resource, expires_at, created_at) VALUES (?,?,?,?,?,?,?)",
                   (digest(access), grant_id, "access", json.dumps(scopes), resource, moment + ACCESS_SECONDS, created))
        db.execute("INSERT INTO oauth_tokens (token_hash, grant_id, kind, scopes, resource, expires_at, created_at) VALUES (?,?,?,?,?,?,?)",
                   (digest(refresh), grant_id, "refresh", json.dumps(scopes), resource, moment + REFRESH_SECONDS, created))
        return {"access_token": access, "refresh_token": refresh, "expires_in": ACCESS_SECONDS, "scopes": scopes}

    def exchange_code(self, client_id, code):
        """Spend a code: tokens for its grant, or None (used, expired, revoked)."""
        db = self._db()
        try:
            with db:
                row = db.execute("SELECT * FROM oauth_codes WHERE code_hash = ? AND client_id = ? AND used_at IS NULL AND expires_at >= ?",
                                 (digest(code), client_id, int(time.time()))).fetchone()
                if row is None:
                    return None
                db.execute("UPDATE oauth_codes SET used_at = ? WHERE code_hash = ?", (store.now(), row["code_hash"]))
                return self._issue(db, row["grant_id"], json.loads(row["scopes"]), row["resource"])
        finally:
            db.close()

    def token(self, token, kinds):
        """A live token with its grant: {grant_id, kind, scopes, books, resource, expires_at, name, client_id}, else
        None. A rotated refresh token used again revokes its grant (it may have been stolen)."""
        db = self._db()
        try:
            row = db.execute("SELECT t.*, g.books, g.name, g.client_id, g.revoked_at AS grant_revoked, g.approved_by FROM oauth_tokens t "
                             "JOIN oauth_grants g ON g.id = t.grant_id WHERE t.token_hash = ?", (digest(token),)).fetchone()
            if row is None or row["kind"] not in kinds or row["grant_revoked"]:
                return None
            if row["kind"] == "refresh" and row["replaced_by"]:
                with db:
                    self._revoke(db, row["grant_id"])
                    store.Ledger(db, "mcp").log("mcp_refresh_reused", row["grant_id"], {"client": row["name"]})
                return None
            if row["revoked_at"] or (row["expires_at"] is not None and row["expires_at"] < time.time()):
                return None
            return {"grant_id": row["grant_id"], "kind": row["kind"], "scopes": json.loads(row["scopes"]), "books": json.loads(row["books"]),
                    "resource": row["resource"], "expires_at": row["expires_at"], "name": row["name"], "client_id": row["client_id"],
                    "approved_by": row["approved_by"]}
        finally:
            db.close()

    def rotate(self, refresh_token, scopes=None):
        """Exchange a refresh token for a new pair carrying the grant's permissions as they are now (the owner may
        have changed them); the old one is marked replaced."""
        db = self._db()
        try:
            with db:
                row = db.execute("SELECT * FROM oauth_tokens WHERE token_hash = ? AND kind = 'refresh' AND revoked_at IS NULL "
                                 "AND replaced_by IS NULL", (digest(refresh_token),)).fetchone()
                if row is None:
                    return None
                approved = json.loads(db.execute("SELECT scopes FROM oauth_grants WHERE id = ?", (row["grant_id"],)).fetchone()[0])
                issued = self._issue(db, row["grant_id"], approved, row["resource"])     # what the owner approves now
                db.execute("UPDATE oauth_tokens SET replaced_by = ? WHERE token_hash = ?", (digest(issued["refresh_token"]), row["token_hash"]))
                return issued
        finally:
            db.close()

    def revoke_token(self, token):
        """A client giving up a token ends its grant's tokens (it is signing out)."""
        db = self._db()
        try:
            with db:
                row = db.execute("SELECT grant_id FROM oauth_tokens WHERE token_hash = ?", (digest(token),)).fetchone()
                if row:
                    db.execute("UPDATE oauth_tokens SET revoked_at = ? WHERE grant_id = ? AND revoked_at IS NULL", (store.now(), row[0]))
        finally:
            db.close()

    def touch(self, grant_id, tool=None):
        """Record a grant's last use (not in the audit log: that would mark the books as changed)."""
        moment = time.time()
        if tool is None and moment - self._touched.get(grant_id, 0) < TOUCH_SECONDS:
            return
        self._touched[grant_id] = moment
        db = self._db()
        try:
            with db:
                db.execute("UPDATE oauth_grants SET last_used_at = ?, last_tool = coalesce(?, last_tool) WHERE id = ?",
                           (store.now(), tool, grant_id))
        finally:
            db.close()

    # ---- connected apps --------------------------------------------------------------------
    def grants(self):
        db = self._db()
        try:
            return [{"id": r["id"], "kind": r["kind"], "name": r["name"], "approved_by": r["approved_by"], "scopes": json.loads(r["scopes"]),
                     "books": json.loads(r["books"]), "approved_at": r["approved_at"], "last_used_at": r["last_used_at"],
                     "last_tool": r["last_tool"],
                     "redirect": json.loads(r["info"]).get("redirect_uris") if r["info"] else None}
                    for r in db.execute("SELECT g.*, c.info FROM oauth_grants g LEFT JOIN oauth_clients c ON c.id = g.client_id "
                                        "WHERE g.revoked_at IS NULL ORDER BY g.approved_at DESC")]
        finally:
            db.close()

    def _revoke(self, db, grant_id):
        moment = store.now()
        db.execute("UPDATE oauth_grants SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL", (moment, grant_id))
        db.execute("UPDATE oauth_tokens SET revoked_at = ? WHERE grant_id = ? AND revoked_at IS NULL", (moment, grant_id))

    def revoke_grant(self, grant_id, actor):
        db = self._db()
        try:
            with db:
                row = db.execute("SELECT name FROM oauth_grants WHERE id = ? AND revoked_at IS NULL", (grant_id,)).fetchone()
                if row is None:
                    raise KeyError(grant_id)
                self._revoke(db, grant_id)
                store.Ledger(db, actor).log("mcp_revoke", grant_id, {"client": row[0]})
        finally:
            db.close()

    def change_grant(self, grant_id, scopes, books, actor):
        """Change what a connected app may do and which books it may use; its live tokens follow at once (a client
        asking for more later gets only what was approved here)."""
        db = self._db()
        try:
            with db:
                row = db.execute("SELECT name, scopes, books FROM oauth_grants WHERE id = ? AND revoked_at IS NULL", (grant_id,)).fetchone()
                if row is None:
                    raise KeyError(grant_id)
                db.execute("UPDATE oauth_grants SET scopes = ?, books = ? WHERE id = ?", (json.dumps(scopes), json.dumps(books), grant_id))
                db.execute("UPDATE oauth_tokens SET scopes = ? WHERE grant_id = ? AND revoked_at IS NULL", (json.dumps(scopes), grant_id))
                store.Ledger(db, actor).log("mcp_change", grant_id, {"client": row["name"],
                                                                     "scopes": {"from": json.loads(row["scopes"]), "to": scopes},
                                                                     "books": {"from": json.loads(row["books"]), "to": books}})
        finally:
            db.close()

    def personal_token(self, name, scopes, books, actor):
        """A grant with one token that lasts until revoked, for agents that cannot do OAuth. The token is returned
        once and never again."""
        token, grant_id = _token("fs_pt"), store.new_id("grant")
        db = self._db()
        try:
            with db:
                db.execute("INSERT INTO oauth_grants (id, kind, name, approved_by, scopes, books, approved_at) VALUES (?,?,?,?,?,?,?)",
                           (grant_id, "personal", name, actor, json.dumps(scopes), json.dumps(books), store.now()))
                db.execute("INSERT INTO oauth_tokens (token_hash, grant_id, kind, scopes, created_at) VALUES (?,?,?,?,?)",
                           (digest(token), grant_id, "personal", json.dumps(scopes), store.now()))
                store.Ledger(db, actor).log("mcp_personal_token", grant_id, {"name": name, "scopes": scopes, "books": books})
        finally:
            db.close()
        return grant_id, token
