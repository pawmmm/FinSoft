"""Accounting for an agent acting as the books' accountant: the chart of accounts, journal entries (find, read, post,
void, move a line, describe), reconciliation against statements, and closing filed years.

Every call names the books its caller may use; every account and entry it reads or changes must belong to one of
those books' owners (entities). Writes go through the ledger's own posting rules (balanced per owner, never into a
closed period) and are in the audit log under the caller. Nothing is deleted: a wrong entry is voided, and kept.

What stays with the feeds: coins and securities move only through the crypto, exchange and brokerage feeds and their
questions (their lots are FinSoft's records), so entries here are in US dollars, and a transaction a feed recorded is
changed by moving its category line, by answering its question, or by re-identifying its lots — not voided here,
except a bank transaction replaced in the same call by its corrected entry. A lot recorded with unknown cost can be
given the cost a record shows (with its US dollar line on the account), never an estimate."""

import json
import re
import sqlite3
from datetime import date
from decimal import Decimal
from pathlib import Path

from ..books.taxonomy import LINE_NAMES, report_line, report_lines_for
from ..ledger import store
from ..ledger.store import Entry, Ledger, LedgerError, Line, separate_books, text

ZERO = Decimal(0)
AMOUNT = re.compile(r"^-?\d{1,15}(\.\d{1,18})?$")
DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ORIGIN = "manual"
ENTRY_KINDS = ("journal", "adjustment", "payment", "deposit", "transfer")
MAX_LINES = 50
OUTSIDE = "(another book)"

# What an agent may create: kind -> (type, subtype, financial). Financial accounts hold US dollars and appear in the
# books' account lists (banks, cards, loans, receivables, fixed assets); the rest are categories and accounting detail.
KINDS = {
    "income_category": ("income", "category", False),
    "expense_category": ("expense", "category", False),
    "bank": ("asset", "bank", True),
    "cash": ("asset", "cash", True),
    "receivable": ("asset", "receivable", True),
    "other_current_asset": ("asset", "other_asset", True),
    "fixed_asset": ("asset", "asset", True),
    "investment": ("asset", "investment", True),
    "property": ("asset", "property", True),
    "vehicle": ("asset", "vehicle", True),
    "gold": ("asset", "gold", True),     # gold held as property (coins, bars): valued like property, asset class gold
    "clearing": ("asset", "clearing", False),
    "credit_card": ("liability", "credit_card", True),
    "loan": ("liability", "loan", True),
    "payable": ("liability", "payable", True),
    "owner_contributions": ("equity", "contributions", False),
    "owner_distributions": ("equity", "distributions", False),
    "equity_other": ("equity", "clearing", False),
}
NO_USD = ("crypto_wallet",)          # self-custody wallets hold coins only: their lines come from the crypto feed


class AccountingError(ValueError):
    """A request that cannot be done; the message says why and what to do instead."""


def _day(value, what="date"):
    if not isinstance(value, str) or not DAY.match(value):
        raise AccountingError(f"The {what} must be YYYY-MM-DD")
    try:
        date.fromisoformat(value)
    except ValueError:
        raise AccountingError(f"The {what} {value} is not a real day") from None
    return value


def _amount(value, what="amount"):
    value = str(value).strip().replace(",", "")
    if not AMOUNT.match(value):
        raise AccountingError(f"The {what} {value!r} must be a plain decimal number of US dollars, e.g. 1250.00 or -604.12")
    return Decimal(value)


def _name(value, what="name"):
    value = " ".join((value or "").split())
    if not 1 <= len(value) <= 80:
        raise AccountingError(f"A {what} needs 1 to 80 characters")
    return value


def _detail(value):
    try:
        return json.loads(value) if value else None
    except ValueError:
        return value


class AccountingService:
    def __init__(self, path, today=None):
        self.path = Path(path)
        self.today = today or (lambda: date.today().isoformat())

    # ---- connections and scope ---------------------------------------------------------------
    def _read(self):
        return store.connect(self.path, readonly=True)

    def _write(self):
        return store.connect(self.path)

    @staticmethod
    def _entities(db, books, book=None):
        """The owners (entities) of the caller's books, or of one of them."""
        if book is not None:
            if book not in books:
                raise AccountingError(f"This connection was not approved for the book {book!r}. Approved: {', '.join(books) or 'none'}.")
            books = [book]
        if not books:
            return set()
        marks = ",".join("?" * len(books))
        return {r[0] for r in db.execute(f"SELECT entity_id FROM book_entities WHERE book_id IN ({marks})", list(books))}

    @staticmethod
    def _account(db, account_id, entities):
        row = db.execute("""SELECT a.*, p.name AS parent_name, e.name AS entity_name, e.kind AS entity_kind,
                                   e.fiscal_year_start
                            FROM accounts a LEFT JOIN accounts p ON p.id = a.parent_id JOIN entities e ON e.id = a.entity_id
                            WHERE a.id = ?""", (account_id,)).fetchone()
        if row is None or row["entity_id"] not in entities:
            raise AccountingError(f"No account {account_id!r} in the books this connection may use (see accounts_list)")
        return row

    @staticmethod
    def _book_of(db):
        out = {}
        for book, entity in db.execute("SELECT book_id, entity_id FROM book_entities ORDER BY rowid"):
            out.setdefault(entity, book)
        return out

    @staticmethod
    def _closed(db):
        return dict(db.execute("SELECT entity_id, closed_through FROM periods"))

    @staticmethod
    def _path(row):
        return f"{row['parent_name']}:{row['name']}" if row["parent_name"] and not row["is_financial"] else row["name"]

    def _entity_for(self, db, books, book, entity_id):
        entities = self._entities(db, books, book)
        if entity_id is not None:
            if entity_id not in entities:
                raise AccountingError(f"The book {book!r} has no owner {entity_id!r}; its owners: {', '.join(sorted(entities))}")
            return entity_id
        if len(entities) == 1:
            return next(iter(entities))
        if book in entities:
            return book
        raise AccountingError(f"The book {book!r} combines several owners ({', '.join(sorted(entities))}); name one as entity_id")

    # ---- chart of accounts -------------------------------------------------------------------
    def accounts(self, books, book=None, include_inactive=False, as_of=None, kind=None):
        """The chart of accounts with each account's balance on ``as_of`` (default today): what was posted to it, at book
        value in US dollars (debits positive, credits negative); income and expense accounts also with this fiscal year to
        that day."""
        as_of = _day(as_of or self.today(), "as_of date")
        db = self._read()
        try:
            entities = self._entities(db, books, book)
            if not entities:
                return []
            marks = ",".join("?" * len(entities))
            starts = dict(db.execute(f"SELECT id, fiscal_year_start FROM entities WHERE id IN ({marks})", list(entities)))
            fiscal = {}
            for e, md in starts.items():
                start = f"{as_of[:4]}-{md or '01-01'}"
                fiscal[e] = start if start <= as_of else f"{int(as_of[:4]) - 1}-{md or '01-01'}"
            totals, year = {}, {}
            for account_id, entity, day, amount in db.execute(f"""
                    SELECT l.account_id, a.entity_id, e.occurred_on, l.amount FROM lines l JOIN entries e ON e.id = l.entry_id
                    JOIN accounts a ON a.id = l.account_id WHERE a.entity_id IN ({marks}) AND e.status = 'posted'
                    AND e.occurred_on <= ?""", list(entities) + [as_of]):
                value = Decimal(amount)
                totals[account_id] = totals.get(account_id, ZERO) + value
                if day >= fiscal[entity]:
                    year[account_id] = year.get(account_id, ZERO) + value
            book_of = self._book_of(db)
            out = []
            for r in db.execute(f"""SELECT a.*, p.name AS parent_name, e.name AS entity_name FROM accounts a
                                    LEFT JOIN accounts p ON p.id = a.parent_id JOIN entities e ON e.id = a.entity_id
                                    WHERE a.entity_id IN ({marks}) ORDER BY e.name, a.type, coalesce(p.name, a.name), a.name""",
                                 list(entities)):
                active = not (r["is_hidden"] or r["closed_on"])
                if not include_inactive and not active and totals.get(r["id"], ZERO) == 0:
                    continue
                if kind is not None and r["type"] != kind:
                    continue
                line = report_line(dict(r))
                row = {"id": r["id"], "name": r["name"], "path": self._path(r), "parent_id": r["parent_id"], "type": r["type"],
                       "subtype": r["subtype"], "financial": bool(r["is_financial"]), "active": active,
                       "statement_line": line, "statement_line_name": LINE_NAMES.get(line), "number": r["number"],
                       "owner": r["entity_id"], "owner_name": r["entity_name"], "book": book_of.get(r["entity_id"]),
                       "balance": text(totals.get(r["id"], ZERO))}
                if r["type"] in ("income", "expense"):
                    row["fiscal_year_to_date"] = text(year.get(r["id"], ZERO))
                    row["fiscal_year_start"] = fiscal[r["entity_id"]]
                out.append(row)
            return out
        finally:
            db.close()

    def create_account(self, books, book, name, kind, actor, parent_id=None, statement_line=None, number=None, entity_id=None):
        """A new account or category in a book's chart of accounts."""
        if kind not in KINDS:
            raise AccountingError(f"Unknown kind {kind!r}; one of: {', '.join(KINDS)}")
        type_, subtype, financial = KINDS[kind]
        name = _name(name)
        if statement_line is not None and statement_line not in report_lines_for(type_):
            raise AccountingError(f"A {type_} account cannot be on the {statement_line!r} line; one of: "
                                  f"{', '.join(sorted(report_lines_for(type_)))}")
        if number is not None and not re.fullmatch(r"[A-Za-z0-9 ._-]{1,20}", number):
            raise AccountingError("An account number has 1 to 20 letters, digits, spaces, dots, dashes or underscores")
        db = self._write()
        try:
            with db:
                entity = self._entity_for(db, books, book, entity_id)
                if parent_id is not None:
                    parent = self._account(db, parent_id, {entity})
                    if parent["type"] != type_ or bool(parent["is_financial"]) != financial:
                        raise AccountingError(f"{parent['name']} is a {parent['type']} {'account' if parent['is_financial'] else 'category'}; "
                                              f"a {kind} goes under an account of its own kind")
                    if parent["parent_id"]:
                        raise AccountingError(f"{parent['name']} is itself under another account; FinSoft keeps one level of sub-accounts")
                account_id = store.new_id("a")
                try:
                    db.execute("INSERT INTO accounts (id, entity_id, parent_id, type, subtype, name, number, is_financial, origin, "
                               "report_line, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                               (account_id, entity, parent_id, type_, subtype, name, number, int(financial), ORIGIN, statement_line,
                                store.now()))
                except sqlite3.IntegrityError:
                    raise AccountingError(f"{name} already exists there (same owner, kind and parent)") from None
                Ledger(db, actor).log("account_create", account_id, {"entity": entity, "name": name, "kind": kind, "type": type_,
                                                                     "subtype": subtype, "parent_id": parent_id,
                                                                     "statement_line": statement_line, "number": number})
            return next(a for a in self.accounts(books, book, include_inactive=True) if a["id"] == account_id)
        finally:
            db.close()

    def update_account(self, books, account_id, actor, name=None, active=None, statement_line=None, parent_id=None,
                       clear_statement_line=False, clear_parent=False):
        """Rename an account, make it inactive or active, set where it shows on the statements, or set its parent."""
        db = self._read()
        try:
            entities = self._entities(db, books)
            row = self._account(db, account_id, entities)
        finally:
            db.close()
        editor = store.Editor(self.path, actor)
        try:
            if name is not None:
                editor.rename_account(account_id, name)
            if active is not None:
                editor.set_active(account_id, active)
            if statement_line is not None or clear_statement_line:
                editor.set_report_line(account_id, None if clear_statement_line else statement_line)
        except LedgerError as error:
            raise AccountingError(str(error)) from None
        if parent_id is not None or clear_parent:
            db = self._write()
            try:
                with db:
                    if parent_id is not None:
                        parent = self._account(db, parent_id, {row["entity_id"]})
                        if parent_id == account_id or parent["parent_id"]:
                            raise AccountingError("Choose a top-level account of the same owner as the parent")
                        if parent["type"] != row["type"] or parent["is_financial"] != row["is_financial"]:
                            raise AccountingError("The parent must be the same kind of account (type, and account or category)")
                        if db.execute("SELECT 1 FROM accounts WHERE parent_id = ?", (account_id,)).fetchone():
                            raise AccountingError(f"{row['name']} has accounts under it; FinSoft keeps one level of sub-accounts")
                    try:
                        db.execute("UPDATE accounts SET parent_id = ? WHERE id = ?", (parent_id, account_id))
                    except sqlite3.IntegrityError:
                        raise AccountingError("An account with that name already exists under that parent") from None
                    Ledger(db, actor).log("account_parent", account_id, {"from": row["parent_id"], "to": parent_id})
            finally:
                db.close()
        return next(a for a in self.accounts(books, include_inactive=True) if a["id"] == account_id)

    # ---- entries -----------------------------------------------------------------------------
    def _entries_view(self, db, ids, entities):
        """Entries with their lines, as an agent reads them; accounts of other books are not named."""
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        closed = self._closed(db)
        lines = {}
        for l in db.execute(f"""SELECT l.*, a.name, a.is_financial, a.type, a.subtype, a.entity_id, p.name AS parent_name
                                FROM lines l JOIN accounts a ON a.id = l.account_id LEFT JOIN accounts p ON p.id = a.parent_id
                                WHERE l.entry_id IN ({marks}) ORDER BY l.entry_id, l.position""", ids):
            mine = l["entity_id"] in entities
            lines.setdefault(l["entry_id"], []).append({
                "line_id": l["id"], "account_id": l["account_id"] if mine else None,
                "account": self._path(l) if mine else OUTSIDE, "type": l["type"] if mine else None, "owner": l["entity_id"],
                "amount": text(Decimal(l["amount"])), "asset": l["asset_id"],
                "quantity": None if l["quantity"] is None else text(Decimal(l["quantity"])), "memo": l["memo"],
                "role": l["role"], "cleared": {"R": "reconciled", "c": "cleared"}.get(l["cleared"])})
        lots = {r[0] for r in db.execute(f"SELECT entry_id FROM reliefs WHERE entry_id IN ({marks}) UNION "
                                         f"SELECT l.entry_id FROM lots t JOIN lines l ON l.id = t.line_id WHERE l.entry_id IN ({marks})",
                                         ids + ids)}
        out = []
        for e in db.execute(f"SELECT * FROM entries WHERE id IN ({marks})", ids):
            ls = lines.get(e["id"], [])
            filed = any(closed.get(l["owner"]) and e["occurred_on"] <= closed[l["owner"]] for l in ls)
            out.append({"id": e["id"], "date": e["occurred_on"], "kind": e["kind"], "status": e["status"], "payee": e["payee"],
                        "memo": e["memo"], "note": e["note"], "number": e["number"], "origin": e["origin"],
                        "reference": e["external_id"] if e["origin"] == ORIGIN else None, "tx_hash": e["tx_hash"],
                        "link_id": e["link_id"], "filed_year": filed, "has_lots": e["id"] in lots, "lines": ls})
        order = {i: n for n, i in enumerate(ids)}
        return sorted(out, key=lambda e: order[e["id"]])

    def find_entries(self, books, book=None, account_id=None, start=None, end=None, search=None, amount=None, origin=None,
                     include_void=False, limit=50, offset=0):
        """Entries touching the caller's books, newest first, filtered by account, dates, words (payee, memo, note,
        number, transaction hash, line memos), an amount (either sign, exact) and origin."""
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        db = self._read()
        try:
            entities = self._entities(db, books, book)
            if not entities:
                return {"total": 0, "entries": []}
            marks = ",".join("?" * len(entities))
            where = [f"e.id IN (SELECT l.entry_id FROM lines l JOIN accounts a ON a.id = l.account_id WHERE a.entity_id IN ({marks}))"]
            args = list(entities)
            if not include_void:
                where.append("e.status = 'posted'")
            if account_id is not None:
                self._account(db, account_id, entities)
                where.append("e.id IN (SELECT entry_id FROM lines WHERE account_id = ?)")
                args.append(account_id)
            if start is not None:
                where.append("e.occurred_on >= ?")
                args.append(_day(start, "start date"))
            if end is not None:
                where.append("e.occurred_on <= ?")
                args.append(_day(end, "end date"))
            if search:
                like = f"%{search.strip()}%"
                where.append("(e.payee LIKE ? OR e.memo LIKE ? OR e.note LIKE ? OR e.number LIKE ? OR e.tx_hash LIKE ? OR "
                             "e.id IN (SELECT entry_id FROM lines WHERE memo LIKE ?))")
                args += [like] * 6
            if amount is not None:
                value = abs(_amount(amount))
                where.append("e.id IN (SELECT entry_id FROM lines WHERE amount IN (?, ?)" +
                             (f" AND account_id = ?" if account_id else "") + ")")
                args += [text(value), text(-value)] + ([account_id] if account_id else [])
            if origin:
                where.append("e.origin LIKE ?")
                args.append(origin.rstrip("*") + "%" if origin.endswith("*") else origin)
            sql = " AND ".join(where)
            total = db.execute(f"SELECT count(*) FROM entries e WHERE {sql}", args).fetchone()[0]
            ids = [r[0] for r in db.execute(f"SELECT e.id FROM entries e WHERE {sql} ORDER BY e.occurred_on DESC, "
                                            "coalesce(e.occurred_at, '') DESC, e.rowid DESC LIMIT ? OFFSET ?", args + [limit, offset])]
            return {"total": total, "offset": offset, "entries": self._entries_view(db, ids, entities)}
        finally:
            db.close()

    def get_entry(self, books, entry_id):
        """One entry in full: its lines, the lots it disposed of and created, the bank or exchange transaction behind
        it, the question that posted it, and its history in the audit log."""
        db = self._read()
        try:
            entities = self._entities(db, books)
            view = self._entries_view(db, [entry_id], entities)
            if not view or not any(l["owner"] in entities for l in view[0]["lines"]):
                raise AccountingError(f"No entry {entry_id!r} in the books this connection may use")
            entry = view[0]
            dec = lambda v: None if v is None else text(Decimal(v))
            entry["lots_disposed"] = [{"lot_id": r["lot_id"], "account_id": r["account_id"], "asset": r["asset_id"],
                                       "quantity": dec(r["quantity"]), "acquired_on": r["acquired_on"], "cost": dec(r["cost"]),
                                       "proceeds": dec(r["proceeds"]), "term": r["term"], "kind": r["kind"]}
                                      for r in db.execute("SELECT * FROM reliefs WHERE entry_id = ? ORDER BY acquired_on", (entry_id,))]
            entry["lots_created"] = [{"lot_id": r["id"], "account_id": r["account_id"], "asset": r["asset_id"],
                                      "acquired_on": r["acquired_on"], "quantity_left": dec(r["quantity"]), "cost_left": dec(r["cost"]),
                                      "original_quantity": dec(r["original_quantity"]), "original_cost": dec(r["original_cost"])}
                                     for r in db.execute("SELECT t.* FROM lots t JOIN lines l ON l.id = t.line_id WHERE l.entry_id = ?",
                                                         (entry_id,))]
            entry["bank_transactions"] = [{"id": r["id"], "date": r["date"], "description": r["merchant_name"] or r["name"],
                                           "amount_out": r["amount"], "account": r["account"], "status": r["status"]}
                                          for r in db.execute("""SELECT t.*, a.name AS account FROM bank_transactions t
                                              JOIN bank_accounts b ON b.id = t.bank_account_id LEFT JOIN accounts a ON a.id = b.account_id
                                              WHERE t.entry_id = ?""", (entry_id,))]
            entry["questions"] = [{"id": r["id"], "kind": r["kind"], "status": r["status"], "summary": r["summary"],
                                   "answer": _detail(r["answer"])}
                                  for r in db.execute("SELECT * FROM questions WHERE entry_id = ?", (entry_id,))]
            entry["history"] = [{"at": r["at"], "actor": r["actor"], "action": r["action"], "detail": _detail(r["detail"])}
                                for r in db.execute("SELECT * FROM audit_log WHERE subject = ? ORDER BY id", (entry_id,))]
            return entry
        finally:
            db.close()

    def _build(self, db, entities, spec):
        """An ``Entry`` from an agent's spec, checked against the caller's books."""
        day = _day(spec.get("date"))
        if day > self.today():
            raise AccountingError(f"{day} is in the future; enter it on or after the day it happens")
        kind = spec.get("kind") or "journal"
        if kind not in ENTRY_KINDS:
            raise AccountingError(f"Unknown entry kind {kind!r}; one of: {', '.join(ENTRY_KINDS)}")
        raw = spec.get("lines") or []
        if not 2 <= len(raw) <= MAX_LINES:
            raise AccountingError(f"An entry has 2 to {MAX_LINES} lines")
        lines, kinds, owners = [], {}, set()
        for n, item in enumerate(raw, 1):
            account = self._account(db, item.get("account_id"), entities)
            amount = _amount(item.get("amount"), f"amount of line {n}")
            if amount == 0:
                raise AccountingError(f"Line {n} is zero; leave it out")
            if account["subtype"] in NO_USD:
                raise AccountingError(f"{account['name']} is a self-custody wallet: its coins move only through the crypto feed "
                                      "and its questions, not by journal entry")
            if account["closed_on"] and day > account["closed_on"]:
                raise AccountingError(f"{account['name']} was closed on {account['closed_on']}; make it active first or use another account")
            memo = (item.get("memo") or "").strip() or None
            if memo and len(memo) > 500:
                raise AccountingError("A line memo has at most 500 characters")
            usd = text(amount)
            lines.append(Line(account["id"], usd, "USD" if account["is_financial"] else None, usd if account["is_financial"] else None,
                              role="journal", memo=memo))
            kinds[account["entity_id"]] = account["entity_kind"]
            owners.add(account["entity_id"])
        owners = sorted(owners)
        for a in owners:
            for b in owners:
                if separate_books(kinds[a], a, kinds[b], b):
                    raise AccountingError("Two companies keep separate books: enter each company's side as its own entry")
        texts = {}
        for field, size in (("payee", 200), ("memo", 500), ("note", 1000), ("number", 40)):
            value = " ".join((spec.get(field) or "").split()) or None
            if value and len(value) > size:
                raise AccountingError(f"The {field} has at most {size} characters")
            texts[field] = value
        reference = (spec.get("reference") or "").strip() or None
        if reference and not re.fullmatch(r"[A-Za-z0-9:._/-]{1,80}", reference):
            raise AccountingError("A reference has 1 to 80 letters, digits or : . _ / -")
        return Entry(day, kind, ORIGIN, lines, external_id=reference, **texts)

    def _effects(self, db, entry, pending=False):
        """Each touched account's balance on the entry's day after it (``pending``: the entry is not posted yet)."""
        out = []
        for account_id in dict.fromkeys(l.account_id for l in entry.lines):
            a = db.execute("SELECT name FROM accounts WHERE id = ?", (account_id,)).fetchone()
            total = sum((Decimal(r[0]) for r in db.execute(
                "SELECT l.amount FROM lines l JOIN entries e ON e.id = l.entry_id WHERE l.account_id = ? AND e.status = 'posted' "
                "AND e.occurred_on <= ?", (account_id, entry.occurred_on))), ZERO)
            if pending:
                total += sum((Decimal(l.amount) for l in entry.lines if l.account_id == account_id), ZERO)
            out.append({"account_id": account_id, "account": a["name"], "balance_on_day": text(total)})
        return out

    def _warnings(self, db, entry):
        out = []
        for line in entry.lines:
            feed = db.execute("SELECT b.start, b.name FROM bank_accounts b WHERE b.account_id = ? AND b.mode = 'on' AND b.ignored = 0",
                              (line.account_id,)).fetchone()
            if feed and (feed["start"] is None or entry.occurred_on >= feed["start"]):
                out.append(f"{feed['name']} has a bank feed: when the bank reports a transaction of {line.amount} within a few days of "
                           f"{entry.occurred_on}, the feed takes this entry as its record instead of filing it again")
        return out

    def post_entry(self, books, spec, actor, dry_run=False, after=None):
        """Post a balanced journal entry in US dollars (``dry_run``: check it and show its effect without posting). A
        ``reference`` makes it safe to send again: the same reference with the same content is ``unchanged``.
        ``after(db, ledger, entry)`` runs in the posting's transaction (a record that must stand or fall with it)."""
        db = self._write()
        try:
            entities = self._entities(db, books)
            entry = self._build(db, entities, spec)
            ledger = Ledger(db, actor)
            if entry.external_id:
                found = db.execute("SELECT id FROM entries WHERE origin = ? AND external_id = ?", (ORIGIN, entry.external_id)).fetchone()
                if found:
                    old = self._entries_view(db, [found[0]], entities)[0]
                    same = old["date"] == entry.occurred_on and sorted((l["account_id"], l["amount"]) for l in old["lines"]) == \
                        sorted((l.account_id, l.amount) for l in entry.lines)
                    if not same:
                        raise AccountingError(f"The reference {entry.external_id!r} was already used for entry {found[0]} with other "
                                              "content; use a new reference, or void that entry with a replacement")
                    return {"status": "unchanged", "entry": old, "effects": [], "warnings": []}
            try:
                ledger.check(entry)
            except LedgerError as error:
                raise AccountingError(str(error)) from None
            payees = store.Payees(db, actor)
            known = payees.find(entry.payee) if entry.payee else None
            if dry_run:
                lines = [{"account_id": l.account_id, "account": db.execute("SELECT name FROM accounts WHERE id = ?", (l.account_id,)).fetchone()[0],
                          "amount": l.amount, "memo": l.memo} for l in entry.lines]
                warnings = self._warnings(db, entry) + ([f"{entry.payee} is a new payee (see payees_list for the names in use)"]
                                                        if entry.payee and not known else [])
                return {"status": "preview", "entry": {"id": None, "date": entry.occurred_on, "kind": entry.kind,
                                                       "payee": payees.name(known) if known else entry.payee,
                                                       "memo": entry.memo, "note": entry.note, "number": entry.number,
                                                       "reference": entry.external_id, "lines": lines},
                        "effects": self._effects(db, entry, pending=True), "warnings": warnings}
            with db:
                if entry.payee:                      # the payee named is the registry's: found by name, else created
                    entry.payee_id = known or payees.ensure(entry.payee, actor)
                ledger.post(entry, log=False)
                ledger.log("post", entry.id, {"origin": ORIGIN, "reference": entry.external_id, "via": actor})
                if after is not None:
                    after(db, ledger, entry)
            return {"status": "posted", "entry": self._entries_view(db, [entry.id], entities)[0], "effects": self._effects(db, entry),
                    "warnings": self._warnings(db, entry)}
        finally:
            db.close()

    def _voidable(self, db, entry_id, entities):
        e = db.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
        if e is None:
            raise AccountingError(f"No entry {entry_id!r}")
        owners = {r[0] for r in db.execute("SELECT DISTINCT a.entity_id FROM lines l JOIN accounts a ON a.id = l.account_id "
                                           "WHERE l.entry_id = ?", (entry_id,))}
        if not owners <= entities:
            raise AccountingError(f"No entry {entry_id!r} in the books this connection may use" if not owners & entities else
                                  "This entry also records another book's side; ask the owner to change it in FinSoft")
        if e["status"] != "posted":
            raise AccountingError("This entry is already void")
        closed = self._closed(db)
        if any(closed.get(o) and e["occurred_on"] <= closed[o] for o in owners):
            raise AccountingError(f"{e['occurred_on']} is in a closed (filed) year: correct it with an entry in an open period")
        for table, what in (("feed_items", "the crypto feed"), ("exchange_entries", "an exchange feed"),
                            ("bank_trades", "a brokerage feed"), ("purchase_payments", "a submitted purchase")):
            if db.execute(f"SELECT 1 FROM {table} WHERE entry_id = ?", (entry_id,)).fetchone():
                raise AccountingError(f"This entry is {what}'s record of a transaction: change its category line with entry_move_line, "
                                      "answer its question, or re-identify its lots instead of voiding it")
        if db.execute("SELECT 1 FROM lines WHERE entry_id = ? AND role = 'basis'", (entry_id,)).fetchone():
            raise AccountingError("This entry records the cost of lots that had none (lot_set_cost); the lots keep that cost, so "
                                  "it is not voided here: ask the owner to correct it in FinSoft")
        made = db.execute("""SELECT t.id FROM lots t JOIN lines l ON l.id = t.line_id WHERE l.entry_id = ?
                             AND (t.quantity != t.original_quantity OR EXISTS (SELECT 1 FROM reliefs r WHERE r.lot_id = t.id))""",
                          (entry_id,)).fetchall()
        if made:
            raise AccountingError("Coins or securities this entry brought in were later sold or moved (its lots were used); "
                                  "void those later transactions first, or ask the owner")
        return e

    def void_entry(self, books, entry_id, reason, actor, replacement=None, dry_run=False):
        """Void an entry (kept, marked void; lots it used are given back). ``replacement``: the corrected entry, posted in
        the same step; a bank transaction the voided entry recorded then points at the replacement, which must move the
        same amount on that account."""
        reason = " ".join((reason or "").split())
        if not 3 <= len(reason) <= 500:
            raise AccountingError("Say why in 3 to 500 characters")
        db = self._write()
        try:
            entities = self._entities(db, books)
            e = self._voidable(db, entry_id, entities)
            new = self._build(db, entities, replacement) if replacement is not None else None
            bank = [dict(r) for r in db.execute("SELECT t.id, b.account_id, t.amount FROM bank_transactions t JOIN bank_accounts b "
                                                "ON b.id = t.bank_account_id WHERE t.entry_id = ?", (entry_id,))]
            for t in bank:
                moved = sum((Decimal(l.amount) for l in (new.lines if new else []) if l.account_id == t["account_id"]), ZERO)
                if new is None:
                    raise AccountingError("This entry is the bank feed's record of a bank transaction: give its corrected entry as "
                                          "the replacement, or change its category line with entry_move_line")
                if moved != -Decimal(t["amount"]):
                    raise AccountingError(f"The replacement must move {text(-Decimal(t['amount']))} on the bank account, as the bank "
                                          f"transaction did (it moves {text(moved)})")
            ledger = Ledger(db, actor)
            if new is not None:
                try:
                    ledger.check(new)
                except LedgerError as error:
                    raise AccountingError(f"The replacement: {error}") from None
            view = self._entries_view(db, [entry_id], entities)[0]
            if dry_run:
                return {"status": "preview", "voided": view, "replacement": None if new is None else {
                    "date": new.occurred_on, "lines": [{"account_id": l.account_id, "amount": l.amount, "memo": l.memo} for l in new.lines]},
                    "bank_transactions": [t["id"] for t in bank]}
            with db:
                reliefs = [dict(r) for r in db.execute("SELECT * FROM reliefs WHERE entry_id = ?", (entry_id,))]
                for r in reliefs:
                    if r["lot_id"]:
                        lot = db.execute("SELECT quantity, cost FROM lots WHERE id = ?", (r["lot_id"],)).fetchone()
                        db.execute("UPDATE lots SET quantity = ?, cost = ? WHERE id = ?",
                                   (text(Decimal(lot["quantity"]) + Decimal(r["quantity"])),
                                    None if lot["cost"] is None or r["cost"] is None else text(Decimal(lot["cost"]) + Decimal(r["cost"])),
                                    r["lot_id"]))
                db.execute("DELETE FROM reliefs WHERE entry_id = ?", (entry_id,))
                lots = [dict(r) for r in db.execute("SELECT t.* FROM lots t JOIN lines l ON l.id = t.line_id WHERE l.entry_id = ?", (entry_id,))]
                db.execute("DELETE FROM lots WHERE line_id IN (SELECT id FROM lines WHERE entry_id = ?)", (entry_id,))
                db.execute("UPDATE entries SET status = 'void' WHERE id = ?", (entry_id,))
                new_id = None
                if new is not None:
                    new.link_id = e["link_id"]
                    new_id = ledger.post(new, log=False)
                    ledger.log("post", new_id, {"origin": ORIGIN, "reference": new.external_id, "replaces": entry_id})
                    if bank:
                        db.execute(f"UPDATE bank_transactions SET entry_id = ?, status = 'posted', reason = ?, updated_at = ? "
                                   f"WHERE id IN ({','.join('?' * len(bank))})",
                                   [new_id, "re-entered by the accountant", store.now(), *[t["id"] for t in bank]])
                    db.execute("UPDATE questions SET entry_id = ? WHERE entry_id = ?", (new_id, entry_id))
                ledger.log("void", entry_id, {"why": reason, "replacement": new_id, "reliefs": reliefs, "lots_removed": lots,
                                              "bank_transactions": [t["id"] for t in bank]})
            return {"status": "voided", "voided": self._entries_view(db, [entry_id], entities)[0],
                    "replacement": None if new_id is None else self._entries_view(db, [new_id], entities)[0]}
        finally:
            db.close()

    def move_line(self, books, entry_id, line_id, to_account_id, actor, memo=None):
        """Post one line of an entry to another account or category of the same owner (re-filing a category, moving a
        clearing balance): the amount, day and other lines stay."""
        db = self._write()
        try:
            entities = self._entities(db, books)
            e = db.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
            line = db.execute("SELECT l.*, a.entity_id, a.name, a.is_financial FROM lines l JOIN accounts a ON a.id = l.account_id "
                              "WHERE l.id = ? AND l.entry_id = ?", (line_id, entry_id)).fetchone()
            if e is None or line is None or line["entity_id"] not in entities:
                raise AccountingError(f"No line {line_id!r} of entry {entry_id!r} in the books this connection may use")
            if e["status"] != "posted":
                raise AccountingError("This entry is void")
            closed = self._closed(db).get(line["entity_id"])
            if closed and e["occurred_on"] <= closed:
                raise AccountingError(f"{e['occurred_on']} is in a closed (filed) year: correct it with an entry in an open period")
            if line["asset_id"] not in (None, "USD"):
                raise AccountingError("This line moves a coin or security; its lots are the feed's records")
            if db.execute("SELECT 1 FROM reliefs WHERE entry_id = ? AND account_id = ?", (entry_id, line["account_id"])).fetchone():
                raise AccountingError("This line's account had lots disposed of by this entry; re-identify lots instead")
            if line["role"] == "gain" and db.execute("SELECT 1 FROM reliefs WHERE entry_id = ?", (entry_id,)).fetchone():
                raise AccountingError("This is a realized gain worked out from the entry's lots; it stays on its gain account")
            if db.execute("SELECT 1 FROM bank_transactions t JOIN bank_accounts b ON b.id = t.bank_account_id WHERE t.entry_id = ? "
                          "AND b.account_id = ?", (entry_id, line["account_id"])).fetchone():
                raise AccountingError("This line is the bank's side of a bank transaction; move the other line (its category), or void "
                                      "the entry with a replacement")
            target = self._account(db, to_account_id, {line["entity_id"]})
            if target["id"] == line["account_id"]:
                raise AccountingError("The line is already on that account")
            if target["subtype"] in NO_USD:
                raise AccountingError(f"{target['name']} is a self-custody wallet: its coins move only through the crypto feed")
            asset, quantity = ("USD", line["amount"]) if target["is_financial"] else (None, None)
            with db:
                db.execute("UPDATE lines SET account_id = ?, asset_id = ?, quantity = ?, memo = coalesce(?, memo) WHERE id = ?",
                           (target["id"], asset, quantity, memo, line_id))
                Ledger(db, actor).log("move_line", entry_id, {"line": line_id, "from": line["account_id"], "from_name": line["name"],
                                                              "to": target["id"], "to_name": target["name"], "amount": line["amount"]})
            return self._entries_view(db, [entry_id], entities)[0]
        finally:
            db.close()

    def describe_entry(self, books, entry_id, actor, payee=None, memo=None):
        """Change an entry's payee or memo (never its figures; allowed in filed years)."""
        db = self._read()
        try:
            entities = self._entities(db, books)
            if not db.execute("SELECT 1 FROM lines l JOIN accounts a ON a.id = l.account_id WHERE l.entry_id = ? AND a.entity_id IN "
                              f"({','.join('?' * len(entities))})", [entry_id, *entities]).fetchone():
                raise AccountingError(f"No entry {entry_id!r} in the books this connection may use")
        finally:
            db.close()
        try:
            store.Editor(self.path, actor).set_text(entry_id, payee, memo)
        except LedgerError as error:
            raise AccountingError(str(error)) from None
        return self.get_entry(books, entry_id)

    # ---- lot costs ---------------------------------------------------------------------------
    def set_lot_cost(self, books, costs, evidence, actor, counter_account_id=None, dry_run=False):
        """Give lots whose cost is unknown the cost a record shows (``costs``: [{lot_id, cost}], US dollars for the whole
        lot), with the ``evidence`` (where each cost was found, the owner's decision). Each cost goes on its lot and, in
        US dollars, on the lot's account against Opening balance (or ``counter_account_id``, an equity account), so the
        account's book value keeps matching its lots: one entry per owner and day, on the day the lot came in or, if
        that year is closed, the first open day. Only lots not used since they came in; a cost is never estimated here.
        ``dry_run``: check and show it without changing anything."""
        evidence = " ".join((evidence or "").split())
        if not 10 <= len(evidence) <= 1000:
            raise AccountingError("Give the evidence for the costs in 10 to 1000 characters: the record each cost was found in")
        if not costs or len(costs) > 200:
            raise AccountingError("Give 1 to 200 lots with their cost")
        db = self._write()
        try:
            entities = self._entities(db, books)
            closed = self._closed(db)
            groups, seen = {}, set()
            for item in costs:
                lot_id = item.get("lot_id")
                if lot_id in seen:
                    raise AccountingError(f"Lot {lot_id} is named twice")
                seen.add(lot_id)
                lot = db.execute("""SELECT t.*, a.entity_id, a.name AS account, e.occurred_on AS came_on FROM lots t
                                    JOIN accounts a ON a.id = t.account_id LEFT JOIN lines l ON l.id = t.line_id
                                    LEFT JOIN entries e ON e.id = l.entry_id WHERE t.id = ?""", (lot_id,)).fetchone()
                if lot is None or lot["entity_id"] not in entities:
                    raise AccountingError(f"No lot {lot_id!r} in the books this connection may use (entry_get lists an entry's lots)")
                if lot["cost"] is not None or lot["original_cost"] is not None:
                    raise AccountingError(f"Lot {lot_id} already has a cost; only a lot whose cost is unknown can be given one")
                if Decimal(lot["quantity"]) != Decimal(lot["original_quantity"]) or \
                        db.execute("SELECT 1 FROM reliefs WHERE lot_id = ?", (lot_id,)).fetchone():
                    raise AccountingError(f"Lot {lot_id} was used since it came in (sold or moved out): the transactions that used it "
                                          "were recorded with unknown basis; ask the owner to correct them in FinSoft")
                cost = _amount(item.get("cost"), f"cost of lot {lot_id}")
                if cost < 0:
                    raise AccountingError(f"The cost of lot {lot_id} cannot be negative")
                day = (lot["came_on"] or lot["acquired_on"])[:10]
                end = closed.get(lot["entity_id"])
                if end and day <= end:
                    day = date.fromordinal(date.fromisoformat(end).toordinal() + 1).isoformat()
                groups.setdefault((lot["entity_id"], day), []).append((dict(lot), cost))
            counter = None
            if counter_account_id is not None:
                counter = self._account(db, counter_account_id, entities)
                if counter["type"] != "equity":
                    raise AccountingError(f"{counter['name']} is not an equity account; costs found for lots already held go to equity "
                                          "(default: Opening balance)")
                if {e for e, _ in groups} != {counter["entity_id"]}:
                    raise AccountingError(f"{counter['name']} belongs to another owner than these lots")
            planned = []
            for (entity, day), items in sorted(groups.items()):
                lines = [Line(lot["account_id"], text(cost), lot["asset_id"], "0", role="basis",
                              memo=f"Cost of lot {lot['id']}: {lot['original_quantity']} {lot['asset_id']} acquired {lot['acquired_on']}")
                         for lot, cost in items if cost != 0]
                entry = None
                if lines:
                    target = counter["id"] if counter is not None else \
                        store.system_account(db, entity, "equity", "opening_balance", "Opening balance", ORIGIN)
                    lines.append(Line(target, text(-sum((c for _, c in items), ZERO)), role="counter"))
                    entry = Entry(day, "adjustment", ORIGIN, lines, memo="Cost of lots whose cost was unknown, from the record named",
                                  note=evidence)
                    try:
                        Ledger(db, actor).check(entry)
                    except LedgerError as error:
                        raise AccountingError(str(error)) from None
                planned.append((entry, items))
            lots = [{"lot_id": lot["id"], "account_id": lot["account_id"], "account": lot["account"], "asset": lot["asset_id"],
                     "quantity": text(Decimal(lot["quantity"])), "acquired_on": lot["acquired_on"], "cost": text(cost)}
                    for _, items in planned for lot, cost in items]
            if dry_run:
                name = lambda a: db.execute("SELECT name FROM accounts WHERE id = ?", (a,)).fetchone()[0]
                return {"status": "preview", "lots": lots, "entries": [
                    {"date": e.occurred_on, "memo": e.memo, "note": e.note,
                     "lines": [{"account_id": l.account_id, "account": name(l.account_id), "amount": l.amount, "asset": l.asset_id,
                                "memo": l.memo} for l in e.lines]} for e, _ in planned if e is not None]}
            with db:
                ledger = Ledger(db, actor)
                for entry, items in planned:
                    if entry is not None:
                        ledger.post(entry, log=False)
                        ledger.log("post", entry.id, {"origin": ORIGIN, "via": actor, "lot_cost": [lot["id"] for lot, _ in items]})
                    for lot, cost in items:
                        db.execute("UPDATE lots SET cost = ?, original_cost = ? WHERE id = ?", (text(cost), text(cost), lot["id"]))
                        ledger.log("lot_cost", lot["id"], {"cost": text(cost), "entry": entry.id if entry else None, "evidence": evidence})
            ids = [e.id for e, _ in planned if e is not None]
            return {"status": "posted", "lots": lots, "entries": self._entries_view(db, ids, entities) if ids else []}
        finally:
            db.close()

    # ---- reconciliation ----------------------------------------------------------------------
    def _usd_lines(self, db, account_id, through=None):
        sql = ("SELECT l.id, l.entry_id, l.amount, l.cleared, l.memo AS line_memo, e.occurred_on, e.payee, e.memo FROM lines l "
               "JOIN entries e ON e.id = l.entry_id WHERE l.account_id = ? AND e.status = 'posted' AND (l.asset_id = 'USD' OR l.asset_id IS NULL)")
        args = [account_id]
        if through is not None:
            sql += " AND e.occurred_on <= ?"
            args.append(through)
        return [dict(r) for r in db.execute(sql + " ORDER BY e.occurred_on, e.rowid", args)]

    def reconciliation(self, books, account_id, statement_date):
        """Where an account stands against a statement: its reconciled balance (lines already reconciled), its balance in the
        books on the statement day, and the lines through that day not yet reconciled."""
        statement_date = _day(statement_date, "statement date")
        db = self._read()
        try:
            account = self._account(db, account_id, self._entities(db, books))
            if not account["is_financial"]:
                raise AccountingError("Only an account (a bank, card, loan…) is reconciled, not a category")
            every = self._usd_lines(db, account_id)
            reconciled = sum((Decimal(l["amount"]) for l in every if l["cleared"] == "R"), ZERO)
            book = sum((Decimal(l["amount"]) for l in every if l["occurred_on"] <= statement_date), ZERO)
            open_ = [l for l in every if l["cleared"] != "R" and l["occurred_on"] <= statement_date]
            last = db.execute("SELECT detail FROM audit_log WHERE action = 'reconcile' AND subject = ? ORDER BY id DESC LIMIT 1",
                              (account_id,)).fetchone()
            return {"account_id": account_id, "account": account["name"], "statement_date": statement_date,
                    "reconciled_balance": text(reconciled), "book_balance_on_statement_date": text(book),
                    "last_reconciliation": _detail(last[0]) if last else None,
                    "not_reconciled": [{"line_id": l["id"], "entry_id": l["entry_id"], "date": l["occurred_on"], "payee": l["payee"],
                                        "memo": l["line_memo"] or l["memo"], "amount": text(Decimal(l["amount"])),
                                        "cleared": l["cleared"] == "c"} for l in open_[-500:]],
                    "not_reconciled_count": len(open_),
                    "not_reconciled_total": text(sum((Decimal(l["amount"]) for l in open_), ZERO))}
        finally:
            db.close()

    def reconcile(self, books, account_id, statement_date, statement_balance, actor, line_ids=None, dry_run=False):
        """Reconcile an account to a statement: the lines the statement shows (``line_ids``; default every line through the
        statement day not yet reconciled) plus those reconciled before must come to the statement's ending balance, to
        the cent. Then they are marked reconciled; otherwise nothing is marked and the difference is returned."""
        statement_date = _day(statement_date, "statement date")
        balance = _amount(statement_balance, "statement balance")
        db = self._write()
        try:
            account = self._account(db, account_id, self._entities(db, books))
            if not account["is_financial"]:
                raise AccountingError("Only an account (a bank, card, loan…) is reconciled, not a category")
            every = self._usd_lines(db, account_id)
            reconciled = sum((Decimal(l["amount"]) for l in every if l["cleared"] == "R"), ZERO)
            candidates = {l["id"]: l for l in every if l["cleared"] != "R" and l["occurred_on"] <= statement_date}
            if line_ids is None:
                chosen = list(candidates.values())
            else:
                missing = [i for i in line_ids if i not in candidates]
                if missing:
                    raise AccountingError(f"Not open lines of {account['name']} through {statement_date}: {', '.join(missing[:10])}")
                chosen = [candidates[i] for i in dict.fromkeys(line_ids)]
            total = reconciled + sum((Decimal(l["amount"]) for l in chosen), ZERO)
            difference = balance - total
            result = {"account_id": account_id, "account": account["name"], "statement_date": statement_date,
                      "statement_balance": text(balance), "reconciled_before": text(reconciled), "lines": len(chosen),
                      "cleared_balance": text(total), "difference": text(difference)}
            if difference.quantize(Decimal("0.01")) != 0:
                return {**result, "status": "difference"}
            if dry_run:
                return {**result, "status": "preview"}
            with db:
                ids = [l["id"] for l in chosen]
                for n in range(0, len(ids), 500):
                    part = ids[n:n + 500]
                    db.execute(f"UPDATE lines SET cleared = 'R' WHERE id IN ({','.join('?' * len(part))})", part)
                Ledger(db, actor).log("reconcile", account_id, {"statement_date": statement_date, "statement_balance": text(balance),
                                                                "lines": len(ids), "line_ids": ids})
            return {**result, "status": "reconciled"}
        finally:
            db.close()

    # ---- periods -----------------------------------------------------------------------------
    def periods(self, books):
        db = self._read()
        try:
            entities = self._entities(db, books)
            closed = self._closed(db)
            return [{"owner": r["id"], "owner_name": r["name"], "book": self._book_of(db).get(r["id"]),
                     "fiscal_year_start": r["fiscal_year_start"], "basis": r["basis"], "closed_through": closed.get(r["id"])}
                    for r in db.execute("SELECT * FROM entities ORDER BY name") if r["id"] in entities]
        finally:
            db.close()

    def close_period(self, books, book, through, actor, dry_run=False):
        """Close a book's years through a fiscal year end (a filed year): nothing can be posted, voided or moved there
        afterwards; corrections go into an open period. Reopening is the owner's, in FinSoft."""
        through = _day(through, "closing day")
        if through >= self.today():
            raise AccountingError("Only a year that has ended can be closed")
        db = self._write()
        try:
            entities = sorted(self._entities(db, books, book))
            if not entities:
                raise AccountingError(f"The book {book!r} has no owners")
            closed = self._closed(db)
            plan = []
            for entity in entities:
                start = db.execute("SELECT fiscal_year_start FROM entities WHERE id = ?", (entity,)).fetchone()[0] or "01-01"
                next_day = date.fromordinal(date.fromisoformat(through).toordinal() + 1).isoformat()
                if next_day[5:] != start:
                    raise AccountingError(f"{through} is not the end of a fiscal year for {entity} (its years start on {start})")
                if closed.get(entity) and closed[entity] >= through:
                    raise AccountingError(f"{entity} is already closed through {closed[entity]}")
                open_ = db.execute("""SELECT count(*) FROM questions q JOIN accounts a ON a.id = q.account_id WHERE q.status = 'open'
                                      AND a.entity_id = ? AND substr(q.occurred_at, 1, 10) <= ?""", (entity, through)).fetchone()[0]
                if open_:
                    raise AccountingError(f"{open_} open question(s) of {entity} are dated in the period; answer them first")
                plan.append({"owner": entity, "from": closed.get(entity), "to": through})
            if dry_run:
                return {"status": "preview", "periods": plan}
            with db:
                ledger = Ledger(db, actor)
                for p in plan:
                    db.execute("INSERT INTO periods (entity_id, closed_through, note) VALUES (?,?,?) ON CONFLICT(entity_id) DO UPDATE "
                               "SET closed_through = excluded.closed_through, note = excluded.note",
                               (p["owner"], through, f"Closed by {actor}"))
                    ledger.log("period_close", p["owner"], {"from": p["from"], "to": through})
            return {"status": "closed", "periods": plan}
        finally:
            db.close()

    # ---- history -----------------------------------------------------------------------------
    def changes(self, books, since=None, actor=None, limit=100):
        """The audit log's records about the caller's books (entries and accounts), newest first."""
        limit = max(1, min(int(limit), 500))
        db = self._read()
        try:
            entities = sorted(self._entities(db, books))
            if not entities:
                return []
            marks = ",".join("?" * len(entities))
            where, args = [f"""(g.subject IN ({marks}) OR g.subject IN (SELECT id FROM accounts WHERE entity_id IN ({marks}))
                               OR g.subject IN (SELECT l.entry_id FROM lines l JOIN accounts a ON a.id = l.account_id
                                                WHERE a.entity_id IN ({marks})))"""], entities * 3
            if since:
                where.append("g.at >= ?")
                args.append(_day(since, "since date"))
            if actor:
                where.append("g.actor = ?")
                args.append(actor)
            return [{"at": r["at"], "actor": r["actor"], "action": r["action"], "subject": r["subject"], "detail": _detail(r["detail"])}
                    for r in db.execute(f"SELECT g.* FROM audit_log g WHERE {' AND '.join(where)} ORDER BY g.id DESC LIMIT ?",
                                        args + [limit])]
        finally:
            db.close()
