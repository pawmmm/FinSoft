"""Users, kept in the ledger (``users`` table); changes are in the audit log."""

import re
import uuid

from ..ledger import store
from .passwords import hash_password, verify_password

NAME = re.compile(r"[A-Za-z0-9._@-]{2,64}")


class Users:
    def __init__(self, ledger_path):
        self.path = ledger_path

    def _read(self):
        return store.connect(self.path, readonly=True)

    def count(self):
        db = self._read()
        try:
            return db.execute("SELECT count(*) FROM users WHERE disabled = 0").fetchone()[0]
        finally:
            db.close()

    def get(self, user_id):
        db = self._read()
        try:
            row = db.execute("SELECT id, name, role, session_version FROM users WHERE id = ? AND disabled = 0", (user_id,)).fetchone()
            return dict(row) if row else None
        finally:
            db.close()

    def list(self):
        db = self._read()
        try:
            return [dict(r) for r in db.execute("SELECT id, name, role, disabled, created_at FROM users ORDER BY name")]
        finally:
            db.close()

    def authenticate(self, name, password):
        """The user, or None. Takes the same time whether or not the name exists."""
        db = self._read()
        try:
            row = db.execute("SELECT id, name, role, session_version, password FROM users WHERE name = ? AND disabled = 0",
                             (name or "",)).fetchone()
        finally:
            db.close()
        ok = verify_password(password, row["password"] if row else None)
        return {k: row[k] for k in ("id", "name", "role", "session_version")} if ok and row else None

    def add(self, name, password, role="owner", actor="admin"):
        if not NAME.fullmatch(name or ""):
            raise ValueError("A user name has 2–64 letters, digits or . _ @ -")
        digest = hash_password(password)
        db = store.connect(self.path)
        try:
            with db:
                if db.execute("SELECT 1 FROM users WHERE name = ?", (name,)).fetchone():
                    raise ValueError("That user name is taken")
                user_id = "u_" + uuid.uuid4().hex[:16]
                db.execute("INSERT INTO users (id, name, password, role, created_at) VALUES (?,?,?,?,?)",
                           (user_id, name, digest, role, store.now()))
                store.Ledger(db, actor).log("user_add", user_id, {"name": name, "role": role})
            return user_id
        finally:
            db.close()

    def set_password(self, name, password, actor="admin"):
        """New password; every existing session of the user ends."""
        digest = hash_password(password)
        db = store.connect(self.path)
        try:
            with db:
                row = db.execute("SELECT id FROM users WHERE name = ?", (name,)).fetchone()
                if row is None:
                    raise KeyError(name)
                db.execute("UPDATE users SET password = ?, session_version = session_version + 1 WHERE id = ?", (digest, row[0]))
                store.Ledger(db, actor).log("user_password", row[0], None)
        finally:
            db.close()

    def set_disabled(self, name, disabled, actor="admin"):
        db = store.connect(self.path)
        try:
            with db:
                row = db.execute("SELECT id FROM users WHERE name = ?", (name,)).fetchone()
                if row is None:
                    raise KeyError(name)
                db.execute("UPDATE users SET disabled = ?, session_version = session_version + 1 WHERE id = ?",
                           (int(bool(disabled)), row[0]))
                store.Ledger(db, actor).log("user_disable" if disabled else "user_enable", row[0], None)
        finally:
            db.close()
