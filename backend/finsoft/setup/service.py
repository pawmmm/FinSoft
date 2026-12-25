"""Creates an installation's books once, from the owner's answers.

A missing ledger is built beside its destination and moved there complete, so a failure leaves nothing behind and nothing
that runs meanwhile sees half a ledger. A ledger that exists without books (``finsoft ledger init``) is filled in one
transaction. A ledger that has any owner or book is never touched."""

import json
import os
import re
import threading
from datetime import date
from decimal import Decimal
from pathlib import Path

from ..ledger import store
from ..ledger.store import Entry, Ledger, Line
from . import starter

ORIGIN = "manual"
PERSONAL = "personal"                         # the first personal book's id, and its owner's


class AlreadySetUp(RuntimeError):
    pass


def _slug(name, taken):
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:32].strip("-") or "company"
    slug, n = base, 2
    while slug in taken:
        slug, n = f"{base}-{n}", n + 1
    return slug


class SetupService:
    def __init__(self, path, today=date.today, after=None):
        """``after``: called once the books exist (e.g. to wake the feeds)."""
        self.path, self.today, self.after = Path(path), today, after
        self._lock = threading.Lock()

    def status(self):
        """Whether the installation still needs its books."""
        return {"needed": not self._has_books(), "account_kinds": [
            {"id": k, "name": label, "owed": type_ == "liability"} for k, (type_, _, label) in starter.ACCOUNT_KINDS.items()]}

    def _has_books(self):
        if not self.path.exists():
            return False
        db = store.connect(self.path, readonly=True)
        try:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            return any(t in tables and db.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone() for t in ("books", "entities"))
        finally:
            db.close()

    def create(self, answers, actor="owner"):
        """Create the books; returns what was made. AlreadySetUp when the ledger has any."""
        with self._lock:
            if self._has_books():
                raise AlreadySetUp("This installation already has its books; set-up changes nothing.")
            self._check_days(answers)
            made = self._fill(self.path, answers, actor) if self.path.exists() else self._build(answers, actor)
        if self.after:
            self.after()
        return made

    def _check_days(self, answers):
        today = self.today().isoformat()
        for a in [*answers.accounts, *(a for c in answers.companies for a in c.accounts)]:
            if a.as_of and a.as_of > today:
                raise ValueError(f"The balance of {a.name} is dated in the future")

    def _build(self, answers, actor):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        draft = self.path.with_name(f".{self.path.name}.{store.new_id("setup")}")
        try:
            made = self._fill(draft, answers, actor)
            os.chmod(draft, 0o600)
            try:
                os.link(draft, self.path)             # unlike a rename, never replaces a ledger made meanwhile
            except FileExistsError:
                raise AlreadySetUp("Another set-up finished first; nothing was changed.") from None
            except OSError:                           # a file system without hard links (some mounted volumes)
                if self.path.exists():
                    raise AlreadySetUp("Another set-up finished first; nothing was changed.") from None
                os.rename(draft, self.path)
            return made
        finally:
            self._discard(draft)

    @staticmethod
    def _discard(draft):
        for suffix in ("", "-wal", "-shm"):
            Path(str(draft) + suffix).unlink(missing_ok=True)

    def _fill(self, path, answers, actor):
        db = store.connect(path)
        try:
            store.migrate(db)
            with db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT 1 FROM entities LIMIT 1").fetchone() or db.execute("SELECT 1 FROM books LIMIT 1").fetchone():
                    raise AlreadySetUp("This installation already has its books; set-up changes nothing.")
                return self._write(db, answers, actor)
        finally:
            db.close()

    # ---- writing (inside one transaction) ----------------------------------------------------
    def _write(self, db, answers, actor):
        ledger = Ledger(db, actor)
        db.execute("INSERT OR IGNORE INTO assets (id, kind, symbol, name) VALUES ('USD', 'currency', 'USD', 'US dollar')")
        books = [self._book(db, ledger, PERSONAL, answers.name, answers.book_name, "individual", "personal", 0, answers,
                            starter.PERSONAL if answers.starter_categories else ())]
        shares, taken = {}, {PERSONAL}
        for position, company in enumerate(answers.companies, 1):
            identifier = _slug(company.name, taken)
            taken.add(identifier)
            categories = (starter.COMPANY if company.starter_categories else ()) + starter.COMPANY_EQUITY
            books.append(self._book(db, ledger, identifier, company.name, company.name, company.kind, "company", position, company,
                                    categories, company.basis, company.fiscal_year_start))
            share = Decimal(company.ownership_percent) / 100
            if share:
                shares[identifier] = store.text(share)
        if shares:
            value = {PERSONAL: shares}
            db.execute("INSERT INTO settings VALUES ('company_ownership', ?)", (json.dumps(value, sort_keys=True),))
            ledger.log("setting", "company_ownership", {"from": None, "to": value})
        ledger.log("setup", None, {"books": [b["id"] for b in books]})
        return {"books": books}

    def _book(self, db, ledger, identifier, owner, name, entity_kind, kind, position, answers, categories, basis="cash",
              fiscal_year_start="01-01"):
        """One owner with a book of their own, its categories and accounts; the owner and the book share an id."""
        now = store.now()
        db.execute("INSERT INTO entities (id, name, kind, basis, fiscal_year_start, created_at) VALUES (?,?,?,?,?,?)",
                   (identifier, owner, entity_kind, basis, fiscal_year_start, now))
        db.execute("INSERT INTO books (id, name, kind, position) VALUES (?,?,?,?)", (identifier, name, kind, position))
        db.execute("INSERT INTO book_entities VALUES (?,?)", (identifier, identifier))
        for category, type_, subtype, line in categories:
            db.execute("INSERT INTO accounts (id, entity_id, type, subtype, name, origin, report_line, catch_all, created_at) "
                       "VALUES (?,?,?,?,?,?,?,?,?)", (store.new_id("a"), identifier, type_, subtype, category, ORIGIN, line,
                                                      int(category == starter.CATCH_ALL), now))
        accounts = [(a.name, a.kind, a.balance, a.as_of) for a in answers.accounts] or [("Cash", "cash", None, None)]
        made = []                                # a book shows once it has an account, so it always gets one
        for account_name, account_kind, balance, as_of in accounts:
            type_, subtype, _ = starter.ACCOUNT_KINDS[account_kind]
            account_id = store.new_id("a")
            db.execute("INSERT INTO accounts (id, entity_id, type, subtype, name, is_financial, origin, created_at) VALUES (?,?,?,?,?,1,?,?)",
                       (account_id, identifier, type_, subtype, account_name, ORIGIN, now))
            made.append({"id": account_id, "name": account_name, "kind": account_kind})
            amount = store.dec(balance or "0") * (-1 if type_ == "liability" else 1)
            if amount:
                equity = store.system_account(db, identifier, "equity", "opening_balance", "Opening balance", ORIGIN)
                ledger.post(Entry(as_of or self.today().isoformat(), "opening", ORIGIN,
                                  [Line(account_id, amount, "USD", amount, "cash"), Line(equity, -amount, role="counter")],
                                  memo="Opening balance entered at set-up"))
        ledger.log("book_create", identifier, {"name": name, "kind": kind, "owner_kind": entity_kind, "basis": basis,
                                               "fiscal_year_start": fiscal_year_start, "accounts": [a["name"] for a in made],
                                               "categories": len(categories)})
        return {"id": identifier, "name": name, "kind": kind, "accounts": made}
