"""The ledger of record: database access, schema migrations and posting.

Posting is the only way entries reach the ledger. ``post`` checks that every line names a known
account and asset, that amounts are exact decimals, that the lines balance for each entity, that no
line falls in a closed period, and that the entry's external id was not posted before. All SQL for the
ledger's write side lives here; read models live in their own modules.
"""

import json
import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, localcontext
from functools import wraps
from pathlib import Path

MIGRATIONS = Path(__file__).with_name("migrations")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix):
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def dec(value, what="amount"):
    """An exact decimal from a string (never a float)."""
    if isinstance(value, float):
        raise TypeError(f"{what} must not be a float")
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        raise ValueError(f"{what} is not a decimal: {value!r}") from None
    if not d.is_finite():
        raise ValueError(f"{what} is not finite: {value!r}")
    return d


PRECISION = 200                                 # digits: sums of long decimals (18-decimal coins, carried lot costs) stay exact


def exact(function):
    """Run a posting step at ``PRECISION`` digits. Python's default 28 rounds sums of long lot costs and
    quantities, which leaves an entry a hair out of balance (the ledger refuses it) or a lot a hair off."""
    @wraps(function)
    def run(*args, **kwargs):
        with localcontext() as context:
            context.prec = PRECISION
            return function(*args, **kwargs)
    return run


def text(d):
    """Canonical exact text for a decimal: no exponent, no trailing zeros."""
    s = format(d, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


class LedgerError(ValueError):
    pass


def connect(path, readonly=False):
    if readonly:
        # WAL databases need their shared-memory index; a 'mode=ro' open cannot create it after the last
        # writer has closed, so read-only is enforced with query_only on an ordinary connection instead
        if not Path(path).exists():
            raise FileNotFoundError(path)
        db = sqlite3.connect(path)
        db.execute("PRAGMA query_only = ON")
    else:
        db = sqlite3.connect(path)
        db.execute("PRAGMA journal_mode = WAL")
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def migrate(db):
    """Apply migrations not yet applied, in order. Returns the schema version."""
    db.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)")
    done = {r[0] for r in db.execute("SELECT version FROM schema_migrations")}
    for path in sorted(MIGRATIONS.glob("*.sql")):
        version = int(path.name.split("_", 1)[0])
        if version in done:
            continue
        with db:
            db.executescript(path.read_text())
            db.execute("INSERT INTO schema_migrations VALUES (?,?,?)", (version, path.name, now()))
    return max(done | {int(p.name.split("_", 1)[0]) for p in MIGRATIONS.glob("*.sql")})


def create(path):
    """Create a new ledger database (refuses an existing file)."""
    path = Path(path)
    if path.exists():
        raise FileExistsError(f"{path} exists")
    path.parent.mkdir(parents=True, exist_ok=True)
    db = connect(path)
    migrate(db)
    return db


@dataclass
class Line:
    account_id: str
    amount: object = "0"
    asset_id: str | None = None
    quantity: object = None
    role: str | None = None
    memo: str | None = None
    action: str | None = None
    network: str | None = None
    token_id: str | None = None
    cleared: str | None = None
    origin_ref: str | None = None
    tags: tuple = ()


@dataclass
class Entry:
    occurred_on: str
    kind: str
    origin: str
    lines: list = field(default_factory=list)
    occurred_at: str | None = None
    payee: str | None = None
    memo: str | None = None
    note: str | None = None
    number: str | None = None
    tx_hash: str | None = None
    external_id: str | None = None
    link_id: str | None = None
    id: str | None = None
    payee_id: str | None = None      # the registry's payee (its name becomes ``payee``)
    description: str | None = None   # the source's own wording, kept unchanged


class Ledger:
    """Write access to the ledger of record."""

    def __init__(self, db, actor="system"):
        self.db, self.actor = db, actor
        self._accounts = {}
        self._periods = None

    # ---- reference data ----------------------------------------------------------------------
    def account(self, account_id):
        if account_id not in self._accounts:
            row = self.db.execute("SELECT id, entity_id, type, is_financial FROM accounts WHERE id = ?", (account_id,)).fetchone()
            if row is None:
                raise LedgerError(f"unknown account {account_id}")
            self._accounts[account_id] = dict(row)
        return self._accounts[account_id]

    def closed_through(self, entity_id):
        if self._periods is None:
            self._periods = dict(self.db.execute("SELECT entity_id, closed_through FROM periods"))
        return self._periods.get(entity_id)

    def log(self, action, subject=None, detail=None):
        self.db.execute("INSERT INTO audit_log (at, actor, action, subject, detail) VALUES (?,?,?,?,?)",
                        (now(), self.actor, action, subject, None if detail is None else json.dumps(detail, default=str)))

    # ---- posting -----------------------------------------------------------------------------
    def check(self, entry, allow_closed=False):
        with localcontext() as context:
            context.prec = PRECISION
            self._check(entry, allow_closed)

    def _check(self, entry, allow_closed):
        if not entry.lines:
            raise LedgerError("an entry needs lines")
        totals = {}
        for line in entry.lines:
            account = self.account(line.account_id)
            amount = dec(line.amount)
            if line.quantity is not None:
                dec(line.quantity, "quantity")
                if line.asset_id is None:
                    raise LedgerError("a quantity needs an asset")
            if account["is_financial"] and line.asset_id is None and amount != 0:
                raise LedgerError("a line on a financial account needs its asset (a dollar amount is asset USD)")
            if line.asset_id == "USD" and line.quantity is not None and dec(line.quantity) != amount:
                raise LedgerError("a USD line's quantity must equal its amount")
            totals[account["entity_id"]] = totals.get(account["entity_id"], Decimal(0)) + amount
            closed = self.closed_through(account["entity_id"])
            if closed and entry.occurred_on <= closed and not allow_closed:
                raise LedgerError(f"{entry.occurred_on} is in a closed period for {account['entity_id']}")
        unbalanced = {e: t for e, t in totals.items() if t != 0}
        if unbalanced:
            raise LedgerError(f"entry does not balance: {unbalanced}")

    def post(self, entry, allow_closed=False, log=True):
        """Post an entry with its lines; returns its id. ``allow_closed`` is for seeding and imports only."""
        self.check(entry, allow_closed)
        if entry.payee_id is not None:
            entry.payee = Payees(self.db, self.actor).name(entry.payee_id)
        elif entry.payee:                        # a payee's exact name (case ignored) is that payee; other text stays text
            entry.payee_id = Payees(self.db, self.actor).find(entry.payee)
            if entry.payee_id:
                entry.payee = Payees(self.db, self.actor).name(entry.payee_id)
        entry.id = entry.id or new_id("e")
        try:
            self.db.execute(
                "INSERT INTO entries (id, occurred_on, occurred_at, kind, payee, memo, note, number, tx_hash, origin, external_id, "
                "status, link_id, created_at, payee_id, description) VALUES (?,?,?,?,?,?,?,?,?,?,?,'posted',?,?,?,?)",
                (entry.id, entry.occurred_on, entry.occurred_at, entry.kind, entry.payee, entry.memo, entry.note, entry.number,
                 entry.tx_hash, entry.origin, entry.external_id, entry.link_id, now(), entry.payee_id, entry.description))
        except sqlite3.IntegrityError as error:
            if "UNIQUE" in str(error):
                raise LedgerError(f"already posted: {entry.origin} {entry.external_id}") from None
            raise
        for n, line in enumerate(entry.lines):
            line_id = new_id("l")
            line._id = line_id
            self.db.execute(
                "INSERT INTO lines (id, entry_id, account_id, amount, asset_id, quantity, role, action, memo, network, token_id, "
                "cleared, origin_ref, position) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (line_id, entry.id, line.account_id, text(dec(line.amount)), line.asset_id,
                 None if line.quantity is None else text(dec(line.quantity)), line.role, line.action, line.memo, line.network,
                 line.token_id, line.cleared, line.origin_ref, n))
            for tag in line.tags:
                self.db.execute("INSERT OR IGNORE INTO line_tags VALUES (?,?)", (line_id, tag))
        if log:
            self.log("post", entry.id, {"origin": entry.origin, "external_id": entry.external_id})
        return entry.id


class Payees:
    """Writes to the payee registry (docs/payees.md), on the caller's connection and in its transaction; every change is
    in the audit log. An entry's ``payee`` text is kept equal to its payee's name."""

    def __init__(self, db, actor="system"):
        self.db, self.ledger = db, Ledger(db, actor)

    @staticmethod
    def clean_name(name):
        name = " ".join((name or "").split())
        if not 1 <= len(name) <= 120:
            raise LedgerError("A payee's name has 1 to 120 characters")
        return name

    def _live(self, payee_id):
        row = self.db.execute("SELECT id, name, merged_into FROM payees WHERE id = ?", (payee_id,)).fetchone()
        if row is None:
            raise LedgerError(f"unknown payee {payee_id}")
        if row["merged_into"]:
            raise LedgerError(f"{row['name']} was merged into another payee")
        return row

    def name(self, payee_id):
        return self._live(payee_id)["name"]

    def find(self, name):
        """The payee of that name (case ignored), following merges; None when there is none."""
        row = self.db.execute("SELECT id, merged_into FROM payees WHERE name = ?", (" ".join((name or "").split()),)).fetchone()
        seen = set()
        while row is not None and row["merged_into"] and row["id"] not in seen:
            seen.add(row["id"])
            row = self.db.execute("SELECT id, merged_into FROM payees WHERE id = ?", (row["merged_into"],)).fetchone()
        return row["id"] if row else None

    def ensure(self, name, origin):
        """The payee of that name, created when there is none."""
        name = self.clean_name(name)
        found = self.find(name)
        if found:
            return found
        payee_id = new_id("pay")
        self.db.execute("INSERT INTO payees (id, name, created_at) VALUES (?,?,?)", (payee_id, name, now()))
        self.ledger.log("payee_create", payee_id, {"name": name, "origin": origin})
        return payee_id

    def add_alias(self, payee_id, kind, pattern, origin, memo=None):
        """Say that a wording (``text``: normalised words it contains) or a Plaid merchant (``merchant``: its entity id)
        means this payee. A pattern already given to another payee is refused; given to this one, its memo is updated."""
        from ..payees import norm
        self._live(payee_id)
        if kind not in ("text", "merchant"):
            raise LedgerError("An alias is 'text' or 'merchant'")
        pattern = norm(pattern) if kind == "text" else (pattern or "").strip()
        if kind == "text" and len(pattern) < 3 or not pattern or len(pattern) > 200:
            raise LedgerError("An alias needs at least 3 letters (words with digits are left out)")
        memo = " ".join(memo.split())[:200] or None if memo else None
        row = self.db.execute("SELECT id, payee_id, memo FROM payee_aliases WHERE kind = ? AND pattern = ?", (kind, pattern)).fetchone()
        if row and row["payee_id"] != payee_id:
            other = self.db.execute("SELECT name FROM payees WHERE id = ?", (row["payee_id"],)).fetchone()["name"]
            raise LedgerError(f"“{pattern}” already means {other}")
        if row:
            if memo and memo != row["memo"]:
                self.db.execute("UPDATE payee_aliases SET memo = ? WHERE id = ?", (memo, row["id"]))
                self.ledger.log("payee_alias_memo", row["id"], {"payee": payee_id, "from": row["memo"], "to": memo})
            return row["id"]
        alias_id = new_id("pa")
        self.db.execute("INSERT INTO payee_aliases (id, payee_id, kind, pattern, memo, origin, created_at) VALUES (?,?,?,?,?,?,?)",
                        (alias_id, payee_id, kind, pattern, memo, origin, now()))
        self.ledger.log("payee_alias_add", alias_id, {"payee": payee_id, "kind": kind, "pattern": pattern, "memo": memo, "origin": origin})
        return alias_id

    def remove_alias(self, alias_id):
        row = self.db.execute("SELECT * FROM payee_aliases WHERE id = ?", (alias_id,)).fetchone()
        if row is None:
            raise KeyError(alias_id)
        self.db.execute("DELETE FROM payee_aliases WHERE id = ?", (alias_id,))
        self.ledger.log("payee_alias_remove", alias_id, {k: row[k] for k in ("payee_id", "kind", "pattern", "memo")})

    def rename(self, payee_id, name):
        """Rename a payee; its entries' payee text follows."""
        old = self._live(payee_id)["name"]
        name = self.clean_name(name)
        if name == old:
            return
        other = self.find(name)
        if other and other != payee_id:
            raise LedgerError(f"There is already a payee named {name} (merge them instead)")
        self.db.execute("UPDATE payees SET name = ? WHERE id = ?", (name, payee_id))
        n = self.db.execute("UPDATE entries SET payee = ? WHERE payee_id = ?", (name, payee_id)).rowcount
        self.ledger.log("payee_rename", payee_id, {"from": old, "to": name, "entries": n})

    def merge(self, source_id, target_id):
        """Merge a payee into another: its aliases, entries and purchases move to the target, and it points to it."""
        if source_id == target_id:
            raise LedgerError("A payee cannot be merged into itself")
        source, target = self._live(source_id), self._live(target_id)
        moved = 0
        for a in self.db.execute("SELECT id, kind, pattern FROM payee_aliases WHERE payee_id = ?", (source_id,)).fetchall():
            self.db.execute("UPDATE payee_aliases SET payee_id = ? WHERE id = ?", (target_id, a["id"]))
            moved += 1
        n = self.db.execute("UPDATE entries SET payee_id = ?, payee = ? WHERE payee_id = ?", (target_id, target["name"], source_id)).rowcount
        p = self.db.execute("UPDATE purchases SET merchant_id = ? WHERE merchant_id = ?", (target_id, source_id)).rowcount
        self.db.execute("UPDATE rules SET params = json_set(params, '$.key', ?) WHERE kind = 'bank_payee' AND json_extract(params, '$.key') = ?",
                        ("payee:" + target_id, "payee:" + source_id))      # the payee's filing rules follow it
        self.db.execute("UPDATE payees SET merged_into = ? WHERE id = ?", (target_id, source_id))
        self.ledger.log("payee_merge", source_id, {"from": source["name"], "into": target_id, "name": target["name"],
                                                   "aliases": moved, "entries": n, "purchases": p})

    def backfill(self, entry_ids, payee_id=None, memo=None):
        """Name past entries that have no payee (the history clean-up): each keeps its text as its description; with
        ``payee_id`` it gets that payee, without one its text was not a payee but what the entry is, and moves to the memo
        when the memo is empty. ``memo``: with a payee, what the text said besides it (a project, a plan), set where the
        memo is empty. Entries that have a payee by now are left alone. Returns the ids changed; the caller logs them."""
        name = self.name(payee_id) if payee_id else None
        changed = []
        for entry_id in entry_ids:
            e = self.db.execute("SELECT payee, payee_id, memo, description, status FROM entries WHERE id = ?", (entry_id,)).fetchone()
            if e is None or e["payee_id"] or e["status"] != "posted" or not e["payee"]:
                continue
            if payee_id:
                self.db.execute("UPDATE entries SET payee_id = ?, payee = ?, description = coalesce(description, ?), "
                                "memo = coalesce(memo, ?) WHERE id = ?", (payee_id, name, e["payee"], memo or None, entry_id))
            else:
                self.db.execute("UPDATE entries SET payee = NULL, memo = coalesce(memo, ?), description = coalesce(description, ?) "
                                "WHERE id = ?", (e["payee"], e["payee"], entry_id))
            changed.append(entry_id)
        return changed

    def assign(self, entry_id, payee_id, memo=None, description=None):
        """Give an entry its payee (its payee text becomes the payee's name); a memo or description is set only where the
        entry has none (an owner's memo is never replaced; the source's wording is never changed)."""
        name = self.name(payee_id)
        e = self.db.execute("SELECT payee, payee_id, memo, description FROM entries WHERE id = ?", (entry_id,)).fetchone()
        if e is None:
            raise KeyError(entry_id)
        changed = {}
        if e["payee_id"] != payee_id or e["payee"] != name:
            changed.update(payee_id=payee_id, payee=name)
        if memo and not e["memo"]:
            changed["memo"] = memo
        if description and not e["description"]:
            changed["description"] = description
        if changed:
            self.db.execute(f"UPDATE entries SET {', '.join(f'{k} = ?' for k in changed)} WHERE id = ?", [*changed.values(), entry_id])
            self.ledger.log("payee_assign", entry_id, {k: {"from": e[k], "to": v} for k, v in changed.items()})
        return changed


COMPANY_KINDS = frozenset({"company", "s_corp"})


def separate_books(kind_a, entity_a, kind_b, entity_b):
    """Two companies keep separate books. Money between them is not a transfer and books no due from or due to;
    each book files its own side, and they connect only through a bill and its payment."""
    return entity_a != entity_b and kind_a in COMPANY_KINDS and kind_b in COMPANY_KINDS


# Categories FinSoft names and posts to itself (crypto gambling deposits, retirement account income and expenses,
# brokerage dividends); like its other own accounts, found by a key so the owner may rename them.
SYSTEM_CATEGORIES = frozenset({"Gambling", "Retirement accounts income", "Retirement account expense", "Dividend income"})


def system_account(db, entity, type_, subtype, name, origin):
    """The account FinSoft posts to for (type, subtype, name) in an owner's books — found by its key (so a renamed one
    is still found), else by name (and keyed), else created. Categories the owner names (subtype 'category', not one of
    FinSoft's) are found by name only."""
    keyed = subtype != "category" or name in SYSTEM_CATEGORIES
    key = f"{subtype}:{name}"
    if keyed:
        row = db.execute("SELECT id FROM accounts WHERE entity_id = ? AND type = ? AND system_key = ? AND is_financial = 0",
                         (entity, type_, key)).fetchone()
        if row:
            return row[0]
    row = db.execute("SELECT id FROM accounts WHERE entity_id = ? AND type = ? AND subtype = ? AND name = ? AND is_financial = 0 "
                     "AND system_key IS NULL", (entity, type_, subtype, name)).fetchone() if keyed else \
        db.execute("SELECT id FROM accounts WHERE entity_id = ? AND type = ? AND subtype = ? AND name = ?", (entity, type_, subtype, name)).fetchone()
    if row:
        if keyed:
            db.execute("UPDATE accounts SET system_key = ? WHERE id = ?", (key, row[0]))
        return row[0]
    account_id = new_id("a")
    db.execute("INSERT INTO accounts (id, entity_id, type, subtype, name, origin, system_key, created_at) VALUES (?,?,?,?,?,?,?,?)",
               (account_id, entity, type_, subtype, name, origin, key if keyed else None, now()))
    return account_id


# The equity accounts a company files its owners' money on, chosen per company (Rules page):
# {company entity: {"contributions": account id, "distributions": account id}}.
OWNER_EQUITY_SETTING = "owner_equity_accounts"
OWNER_EQUITY_NAMES = {"contributions": "Owner contributions", "distributions": "Owner distributions"}


def owner_equity_choices(db, company):
    """{subtype: [(id, name)]}: the company's open equity accounts its owners' money in (contributions) or out
    (distributions) can be filed on."""
    out = {s: [] for s in OWNER_EQUITY_NAMES}
    for r in db.execute("SELECT id, name, subtype FROM accounts WHERE entity_id = ? AND type = 'equity' AND is_financial = 0 "
                        "AND closed_on IS NULL AND subtype IN ('contributions', 'distributions') ORDER BY name COLLATE NOCASE", (company,)):
        out[r[2]].append((r[0], r[1]))
    return out


def owner_equity_chosen(db, company):
    """{subtype: account id} the owner chose for the company (only accounts still open and of that kind)."""
    row = db.execute("SELECT value FROM settings WHERE name = ?", (OWNER_EQUITY_SETTING,)).fetchone()
    chosen = (json.loads(row[0]) if row else {}).get(company) or {}
    open_ = {s: {i for i, _ in accounts} for s, accounts in owner_equity_choices(db, company).items()}
    return {s: chosen[s] for s in OWNER_EQUITY_NAMES if chosen.get(s) in open_[s]}


def owner_equity_account(db, company, owner, subtype, origin):
    """The company's equity account an owner's money in (``contributions``) or out (``distributions``) is filed on:
    the one the owner chose for the company, else the company's only open account of that kind, else FinSoft's own
    "Owner contributions — <owner>" / "Owner distributions — <owner>"."""
    chosen = owner_equity_chosen(db, company).get(subtype)
    if chosen:
        return chosen
    accounts = owner_equity_choices(db, company)[subtype]
    if len(accounts) == 1:
        return accounts[0][0]
    name = db.execute("SELECT name FROM entities WHERE id = ?", (owner,)).fetchone()[0]
    return system_account(db, company, "equity", subtype, f"{OWNER_EQUITY_NAMES[subtype]} — {name}", origin)


def between_accounts(db, src_entity, dst_entity, origin):
    """(source's account, destination's account) for money crossing owners: person → company is the person's
    *Transfers with <company>* and the company's contributions account, company → person the company's distributions
    account and the person's transfers account, otherwise a transfer on both. Two companies keep separate books:
    never between them (ValueError)."""
    entities = {r[0]: (r[1], r[2]) for r in db.execute("SELECT id, name, kind FROM entities WHERE id IN (?, ?)", (src_entity, dst_entity))}
    (src_name, src_kind), (dst_name, dst_kind) = entities[src_entity], entities[dst_entity]
    if separate_books(src_kind, src_entity, dst_kind, dst_entity):
        raise ValueError("Two companies keep separate books: each files its own side")
    src_co, dst_co = src_kind in COMPANY_KINDS, dst_kind in COMPANY_KINDS
    src = owner_equity_account(db, src_entity, dst_entity, "distributions", origin) if src_co and not dst_co else \
        system_account(db, src_entity, "equity", "transfers", f"Transfers with {dst_name}", origin)
    dst = owner_equity_account(db, dst_entity, src_entity, "contributions", origin) if dst_co and not src_co else \
        system_account(db, dst_entity, "equity", "transfers", f"Transfers with {src_name}", origin)
    return src, dst


class Editor:
    """Edits to reference data (names, books), each recorded in the audit log."""

    def __init__(self, path, actor="owner"):
        self.path, self.actor = Path(path), actor

    def as_actor(self, actor):
        return Editor(self.path, actor)

    def _open(self):
        db = connect(self.path)
        return db, Ledger(db, self.actor)

    def rename_account(self, account_id, name):
        """Rename an account or category (1–80 characters). Returns the stored name."""
        name = " ".join((name or "").split())
        if not 1 <= len(name) <= 80:
            raise LedgerError("A name needs 1 to 80 characters")
        db, ledger = self._open()
        try:
            with db:
                row = db.execute("SELECT entity_id, parent_id, type, name FROM accounts WHERE id = ?", (account_id,)).fetchone()
                if row is None:
                    raise KeyError(account_id)
                clash = db.execute("SELECT 1 FROM accounts WHERE entity_id = ? AND coalesce(parent_id, '') = ? AND type = ? "
                                   "AND name = ? AND id != ?", (row["entity_id"], row["parent_id"] or "", row["type"], name,
                                                                account_id)).fetchone()
                if clash:
                    raise LedgerError("Another account of the same kind already has that name")
                db.execute("UPDATE accounts SET name = ? WHERE id = ?", (name, account_id))
                ledger.log("rename", account_id, {"from": row["name"], "to": name})
            return name
        finally:
            db.close()

    def set_active(self, account_id, active):
        """Mark a financial account active or inactive. An inactive account is closed: left out of the account lists
        (side menu, home page) — its history and balance stay in the books."""
        db, ledger = self._open()
        try:
            with db:
                row = db.execute("SELECT is_financial, is_hidden, closed_on FROM accounts WHERE id = ?", (account_id,)).fetchone()
                if row is None:
                    raise KeyError(account_id)
                if not row["is_financial"]:
                    raise LedgerError("Only an account (not a category) can be made inactive")
                closed = None
                if not active:
                    closed = row["closed_on"] or db.execute("SELECT max(e.occurred_on) FROM lines l JOIN entries e ON e.id = l.entry_id "
                                                            "WHERE l.account_id = ? AND e.status = 'posted'", (account_id,)).fetchone()[0] \
                        or now()[:10]
                db.execute("UPDATE accounts SET is_hidden = ?, closed_on = ? WHERE id = ?", (int(not active), closed, account_id))
                ledger.log("account_active", account_id, {"from": not row["is_hidden"], "to": bool(active), "closed_on": closed})
            return bool(active)
        finally:
            db.close()

    def set_retirement(self, account_id, retirement):
        """Mark a financial account as a retirement account (activity inside is not taxed as it happens) or not."""
        db, ledger = self._open()
        try:
            with db:
                row = db.execute("SELECT is_financial, retirement FROM accounts WHERE id = ?", (account_id,)).fetchone()
                if row is None:
                    raise KeyError(account_id)
                if not row["is_financial"]:
                    raise LedgerError("Only an account (not a category) can be a retirement account")
                db.execute("UPDATE accounts SET retirement = ? WHERE id = ?", (int(bool(retirement)), account_id))
                ledger.log("account_retirement", account_id, {"from": bool(row["retirement"]), "to": bool(retirement)})
            return bool(retirement)
        finally:
            db.close()

    def set_catch_all(self, account_id, catch_all):
        """Mark a category as a catch-all (where spending lands when nobody chose a category) or not."""
        db, ledger = self._open()
        try:
            with db:
                row = db.execute("SELECT type, is_financial, catch_all FROM accounts WHERE id = ?", (account_id,)).fetchone()
                if row is None:
                    raise KeyError(account_id)
                if row["is_financial"] or row["type"] not in ("income", "expense"):
                    raise LedgerError("Only a category can be a catch-all")
                db.execute("UPDATE accounts SET catch_all = ? WHERE id = ?", (int(bool(catch_all)), account_id))
                ledger.log("account_catch_all", account_id, {"from": bool(row["catch_all"]), "to": bool(catch_all)})
            return bool(catch_all)
        finally:
            db.close()

    def set_report_line(self, account_id, line):
        """Where an account appears on the company statements (``books.taxonomy.REPORT_LINES``); None: its default."""
        from ..books.taxonomy import report_lines_for
        db, ledger = self._open()
        try:
            with db:
                row = db.execute("SELECT type, report_line FROM accounts WHERE id = ?", (account_id,)).fetchone()
                if row is None:
                    raise KeyError(account_id)
                if line is not None and line not in report_lines_for(row["type"]):
                    raise LedgerError(f"A {row['type']} account cannot be on the {line} line")
                db.execute("UPDATE accounts SET report_line = ? WHERE id = ?", (line, account_id))
                ledger.log("account_report_line", account_id, {"from": row["report_line"], "to": line})
            return line
        finally:
            db.close()

    def editable(self, db, entry_id, account_id):
        """Why a transaction's lines cannot have their category or account changed from ``account_id``'s register, or None."""
        e = db.execute("SELECT occurred_on, status FROM entries WHERE id = ?", (entry_id,)).fetchone()
        if e is None or e["status"] != "posted":
            return "not a posted transaction"
        lines = db.execute("SELECT l.*, a.entity_id FROM lines l JOIN accounts a ON a.id = l.account_id WHERE l.entry_id = ?", (entry_id,)).fetchall()
        mine = [l for l in lines if l["account_id"] == account_id]
        if not mine:
            return "it does not touch this account"
        if any(l["asset_id"] not in (None, "USD") for l in lines):
            return "it moves a coin or security (its lots would change)"
        if db.execute("SELECT 1 FROM reliefs WHERE entry_id = ?", (entry_id,)).fetchone() or db.execute(
                "SELECT 1 FROM lots WHERE line_id IN (SELECT id FROM lines WHERE entry_id = ?)", (entry_id,)).fetchone():
            return "it has lots"
        return None                               # filed (closed) years too: the owner may correct a category there

    def in_closed_period(self, db, entry_id):
        return bool(db.execute("SELECT 1 FROM entries e JOIN lines l ON l.entry_id = e.id JOIN accounts a ON a.id = l.account_id "
                               "JOIN periods p ON p.entity_id = a.entity_id WHERE e.id = ? AND e.occurred_on <= p.closed_through",
                               (entry_id,)).fetchone())

    def set_text(self, entry_id, payee=None, memo=None):
        """Change a transaction's description (payee) and/or memo; ``None`` leaves a field as it is, an empty text clears
        it. Descriptions change nothing in the books' figures, so any posted transaction can have them changed, filed years
        included. Every change is in the audit log."""
        fields = {k: " ".join(v.split()) or None for k, v in (("payee", payee), ("memo", memo)) if v is not None}
        if not fields:
            raise LedgerError("Nothing to change")
        if len(fields.get("payee") or "") > 200 or len(fields.get("memo") or "") > 500:
            raise LedgerError("A description has at most 200 characters, a memo 500")
        db, ledger = self._open()
        try:
            with db:
                e = db.execute("SELECT payee, payee_id, memo, status FROM entries WHERE id = ?", (entry_id,)).fetchone()
                if e is None:
                    raise KeyError(entry_id)
                if e["status"] != "posted":
                    raise LedgerError("Only a posted transaction can be changed")
                if "payee" in fields:            # a payee is the registry's: found by name, else created
                    payees = Payees(db, self.actor)
                    fields["payee_id"] = payees.ensure(fields["payee"], self.actor) if fields["payee"] else None
                    if fields["payee_id"]:
                        fields["payee"] = payees.name(fields["payee_id"])
                changed = {k: v for k, v in fields.items() if e[k] != v}
                if changed:
                    db.execute(f"UPDATE entries SET {', '.join(f'{k} = ?' for k in changed)} WHERE id = ?", [*changed.values(), entry_id])
                    ledger.log("edit_text", entry_id, {k: {"from": e[k], "to": v} for k, v in changed.items()})
            return {"id": entry_id, **{k: v for k, v in fields.items() if k != "payee_id"}}
        finally:
            db.close()

    def change_counter(self, entry_id, account_id, target_id, line_id=None):
        """Change what a transaction on ``account_id`` was posted against — one line of a split (``line_id``), or the
        only one — to a category, or another account of the same owner (a transfer). A line through Transfers in
        transit loses its other side (the linked entry moving that amount is voided — e.g. a transfer "from savings" that
        savings never sent). Every change is in the audit log (marked when it is in a filed year); a transaction that moves
        a coin or security, or has lots, is not changed here."""
        db, ledger = self._open()
        try:
            with db:
                why = self.editable(db, entry_id, account_id)
                if why:
                    raise LedgerError(f"This transaction cannot be changed here: {why}")
                e = db.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
                lines = db.execute("SELECT l.*, a.entity_id, a.subtype, a.name FROM lines l JOIN accounts a ON a.id = l.account_id "
                                   "WHERE l.entry_id = ? ORDER BY l.position", (entry_id,)).fetchall()
                mine = [l for l in lines if l["account_id"] == account_id]
                others = [l for l in lines if l["account_id"] != account_id]
                if line_id is None:
                    if len(others) != 1:
                        raise LedgerError("Choose which line of the split to change")
                    old = others[0]
                else:
                    old = next((l for l in others if l["id"] == line_id), None)
                    if old is None:
                        raise LedgerError("That line is not part of this transaction")
                target = db.execute("SELECT * FROM accounts WHERE id = ?", (target_id,)).fetchone()
                if target is None:
                    raise KeyError(target_id)
                if target["id"] in (account_id, old["account_id"]):
                    raise LedgerError("Choose a different category or account")
                if target["entity_id"] != mine[0]["entity_id"]:
                    raise LedgerError("Choose a category or account of the same owner (across owners, enter it by hand)")
                if target["is_financial"]:
                    line = ("USD", old["amount"], "cash")
                elif target["type"] in ("income", "expense"):
                    line = (None, None, "counter")
                else:
                    raise LedgerError("Choose a category or one of your accounts")
                voided = []
                if old["subtype"] == "in_transit" and e["link_id"]:
                    for p in db.execute("SELECT id FROM entries WHERE link_id = ? AND id != ? AND status = 'posted'", (e["link_id"], entry_id)).fetchall():
                        plines = db.execute("SELECT l.amount, a.subtype FROM lines l JOIN accounts a ON a.id = l.account_id WHERE l.entry_id = ?",
                                            (p[0],)).fetchall()
                        if not any(pl["subtype"] == "in_transit" and Decimal(pl["amount"]) == -Decimal(old["amount"]) for pl in plines):
                            continue                          # the other side of another line
                        if db.execute("SELECT 1 FROM reliefs WHERE entry_id = ?", (p[0],)).fetchone():
                            raise LedgerError("The other side of this transfer has lots; change it there first")
                        db.execute("UPDATE entries SET status = 'void' WHERE id = ?", (p[0],))
                        ledger.log("void", p[0], {"why": f"the other side of {entry_id}, changed in the register"})
                        voided.append(p[0])
                        break
                    for table in ("bank_transactions", "exchange_entries"):
                        if voided and db.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone():
                            db.execute(f"UPDATE {table} SET status = 'new', entry_id = NULL, reason = 'its transaction was changed in the register' "
                                       f"WHERE entry_id IN ({','.join('?' * len(voided))})", voided)
                    if not any(l["subtype"] == "in_transit" for l in others if l["id"] != old["id"]):
                        db.execute("UPDATE entries SET link_id = NULL WHERE id = ?", (entry_id,))
                db.execute("UPDATE lines SET account_id = ?, asset_id = ?, quantity = ?, role = ? WHERE id = ?",
                           (target_id, line[0], line[1], line[2], old["id"]))
                if len(lines) == 2:
                    kind = "transfer" if target["is_financial"] else ("deposit" if Decimal(mine[0]["amount"]) > 0 else "payment")
                    db.execute("UPDATE entries SET kind = ? WHERE id = ?", (kind, entry_id))
                ledger.log("change_counter", entry_id, {"account": account_id, "line": old["id"], "from": old["account_id"],
                                                        "from_name": old["name"], "to": target_id, "to_name": target["name"], "voided": voided,
                                                        **({"filed_year": True} if self.in_closed_period(db, entry_id) else {})})
            return {"id": entry_id, "to": target_id, "voided": voided}
        finally:
            db.close()

    def set_setting(self, name, value):
        """Store an installation setting (JSON value) in the ledger, recorded in the audit log."""
        if not name or len(name) > 80:
            raise LedgerError("A setting needs a name of 1 to 80 characters")
        db, ledger = self._open()
        try:
            with db:
                row = db.execute("SELECT value FROM settings WHERE name = ?", (name,)).fetchone()
                db.execute("INSERT INTO settings VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                           (name, json.dumps(value, sort_keys=True)))
                ledger.log("setting", name, {"from": json.loads(row[0]) if row else None, "to": value})
        finally:
            db.close()

    def set_home(self, book_id, widgets):
        """The Home page sections of a book, in order (ledger setting ``home_widgets``: {book: [section ids]});
        ``None`` returns the book to the default for its kind. Recorded in the audit log."""
        if widgets is not None and (len(widgets) != len(set(widgets)) or len(widgets) > 20):
            raise LedgerError("List each Home section once (at most 20)")
        db, ledger = self._open()
        try:
            with db:
                if db.execute("SELECT 1 FROM books WHERE id = ?", (book_id,)).fetchone() is None:
                    raise KeyError(book_id)
                row = db.execute("SELECT value FROM settings WHERE name = 'home_widgets'").fetchone()
                layouts = json.loads(row[0]) if row else {}
                before = layouts.get(book_id)
                if widgets is None:
                    layouts.pop(book_id, None)
                else:
                    layouts[book_id] = list(widgets)
                db.execute("INSERT INTO settings VALUES ('home_widgets', ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                           (json.dumps(layouts, sort_keys=True),))
                ledger.log("home_widgets", book_id, {"from": before, "to": widgets})
            return widgets
        finally:
            db.close()

    def save_report(self, book_id, report_id, title, categories):
        """A book's saved report (ledger setting ``saved_reports``: {book: [{id, title, categories}]}): the income and
        expense categories of the book it adds up, in the order given (a top-level category brings its sub-categories).
        ``report_id`` None adds a report. Recorded in the audit log. Returns the report."""
        title = " ".join((title or "").split())
        if not 1 <= len(title) <= 80:
            raise LedgerError("A report needs a title of 1 to 80 characters")
        categories = list(dict.fromkeys(categories or []))
        if not 1 <= len(categories) <= 200:
            raise LedgerError("Choose 1 to 200 categories")
        db, ledger = self._open()
        try:
            with db:
                if db.execute("SELECT 1 FROM books WHERE id = ?", (book_id,)).fetchone() is None:
                    raise KeyError(book_id)
                entities = {r[0] for r in db.execute("SELECT entity_id FROM book_entities WHERE book_id = ?", (book_id,))}
                found = {r["id"]: r for r in db.execute(f"SELECT id, entity_id, type FROM accounts WHERE id IN "
                                                        f"({','.join('?' * len(categories))})", categories)}
                if any(c not in found or found[c]["entity_id"] not in entities or found[c]["type"] not in ("income", "expense")
                       for c in categories):
                    raise LedgerError("Choose income and expense categories of this book")
                row = db.execute("SELECT value FROM settings WHERE name = 'saved_reports'").fetchone()
                saved = json.loads(row[0]) if row else {}
                mine = saved.setdefault(book_id, [])
                before = next((r for r in mine if r["id"] == report_id), None) if report_id else None
                if report_id is not None and before is None:
                    raise KeyError(report_id)
                if any(r["title"].casefold() == title.casefold() and r["id"] != report_id for r in mine):
                    raise LedgerError("This book already has a report with that title")
                report = {"id": report_id or new_id("r"), "title": title, "categories": categories}
                if before is None:
                    if len(mine) >= 50:
                        raise LedgerError("A book keeps at most 50 saved reports")
                    mine.append(report)
                else:
                    mine[mine.index(before)] = report
                db.execute("INSERT INTO settings VALUES ('saved_reports', ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                           (json.dumps(saved, sort_keys=True),))
                ledger.log("saved_report", f"{book_id}:{report['id']}", {"from": before, "to": report})
            return report
        finally:
            db.close()

    def delete_report(self, book_id, report_id):
        """Remove a book's saved report (the categories and the books are not changed). Recorded in the audit log."""
        db, ledger = self._open()
        try:
            with db:
                row = db.execute("SELECT value FROM settings WHERE name = 'saved_reports'").fetchone()
                saved = json.loads(row[0]) if row else {}
                before = next((r for r in saved.get(book_id, []) if r["id"] == report_id), None)
                if before is None:
                    raise KeyError(report_id)
                saved[book_id] = [r for r in saved[book_id] if r["id"] != report_id]
                if not saved[book_id]:
                    saved.pop(book_id)
                db.execute("UPDATE settings SET value = ? WHERE name = 'saved_reports'", (json.dumps(saved, sort_keys=True),))
                ledger.log("saved_report", f"{book_id}:{report_id}", {"from": before, "to": None})
            return report_id
        finally:
            db.close()

    def update_book(self, book_id, name=None, entities=None):
        db, ledger = self._open()
        try:
            with db:
                row = db.execute("SELECT name FROM books WHERE id = ?", (book_id,)).fetchone()
                if row is None:
                    raise KeyError(book_id)
                change = {}
                if name is not None:
                    name = " ".join(name.split())
                    if not 1 <= len(name) <= 80:
                        raise LedgerError("A name needs 1 to 80 characters")
                    db.execute("UPDATE books SET name = ? WHERE id = ?", (name, book_id))
                    change["name"] = {"from": row["name"], "to": name}
                if entities is not None:
                    known = {r[0] for r in db.execute("SELECT id FROM entities")}
                    if not entities or set(entities) - known:
                        raise LedgerError("A book combines one or more existing entities")
                    before = [r[0] for r in db.execute("SELECT entity_id FROM book_entities WHERE book_id = ?", (book_id,))]
                    db.execute("DELETE FROM book_entities WHERE book_id = ?", (book_id,))
                    db.executemany("INSERT INTO book_entities VALUES (?,?)", [(book_id, e) for e in entities])
                    change["entities"] = {"from": before, "to": list(entities)}
                ledger.log("update_book", book_id, change)
        finally:
            db.close()
