"""Property accounts (real estate, vehicles, gold coins and bars, equipment) and their values.

A property's value lives in the ledger: recording a value posts a **revaluation** entry on that day — the property
account against the owner's *Property revaluation* equity account — for the difference between the new value and the
account's balance that day, so the register shows every change and the balance is the value. The reading itself
(source, method, range, link, evidence; table ``account_valuations``) is kept as the entry's provenance. Revaluation
entries are derived from the active readings: recording, replacing, accepting or back-dating one reposts the
account's revaluations from that day on, so each reading holds exactly from its day.

``list`` gives each property account: its cost (what the books record without revaluations), its value (the
balance), the latest readings and the loans secured by it. ``set_value`` checks and records a reading; one more than
``REVIEW_CHANGE`` away from the value that day waits for the owner as a question. ``answer`` takes the owner's
choice."""

import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation

from ..ledger import store, valuations
from ..ledger.store import Entry, LedgerError, Line
from ..ledger.valuations import METHODS, PROPERTY, in_force

REVIEW_CHANGE = Decimal("0.20")
ORIGIN = "property"
CENTS = Decimal("0.01")
KIND = {"property": "real_estate", "vehicle": "vehicle", "gold": "gold"}
ENTRY_KIND, ENTRY_ORIGIN = "revaluation", "valuation"
METHOD_LABEL = {"estimate": "Estimate", "appraisal": "Appraisal", "sale": "Sale price", "judgement": "Owner's value"}


class PropertyError(ValueError):
    """A value or request that cannot be accepted; the message says why."""


def _money(value):
    return None if value is None else str(Decimal(value).quantize(CENTS))


def _amount(value, what):
    if value is None:
        return None
    try:
        amount = Decimal(str(value).replace(",", "").replace("$", "").strip())
    except InvalidOperation:
        raise PropertyError(f"{what} must be a number of US dollars") from None
    if not amount.is_finite() or amount <= 0 or amount >= Decimal("1e12"):
        raise PropertyError(f"{what} must be more than 0")
    if amount != amount.quantize(CENTS):
        raise PropertyError(f"{what} has more than two decimals")
    return amount.quantize(CENTS)


def _day(value, what):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise PropertyError(f"{what} must be a day (YYYY-MM-DD)")
    try:
        date.fromisoformat(value)
    except ValueError:
        raise PropertyError(f"{what} is not a real day") from None
    return value


class PropertyService:
    def __init__(self, ledger_path, evidence=None, today=None):
        self.path, self.evidence = ledger_path, evidence
        self.today = today or (lambda: date.today().isoformat())

    def _db(self, readonly=False):
        return store.connect(self.path, readonly=readonly)

    # ---- reading ---------------------------------------------------------------------------------
    @staticmethod
    def _books_of(db, books):
        """entity id → the first of ``books`` that holds it."""
        out = {}
        for book in books:
            for (entity,) in db.execute("SELECT entity_id FROM book_entities WHERE book_id = ? ORDER BY rowid", (book,)):
                out.setdefault(entity, book)
        return out

    @staticmethod
    def _held(db, account_id, day):
        """The account's units per asset after every posted line on or before the day."""
        held = {}
        for asset, quantity in db.execute("SELECT l.asset_id, l.quantity FROM lines l JOIN entries e ON e.id = l.entry_id WHERE l.account_id = ? "
                                          "AND e.status = 'posted' AND e.occurred_on <= ? AND l.quantity IS NOT NULL", (account_id, day)):
            held[asset] = held.get(asset, Decimal(0)) + Decimal(quantity)
        return {a: q for a, q in held.items() if q != 0}

    @staticmethod
    def _balance(db, account_id, day, cost=False, without=None):
        """The account's balance on the day; ``cost``: without revaluations; ``without``: leaving out the entries
        posted from one reading."""
        sql = ("SELECT l.amount FROM lines l JOIN entries e ON e.id = l.entry_id WHERE l.account_id = ? AND e.status = 'posted' "
               "AND e.occurred_on <= ?")
        params = [account_id, day]
        if cost:
            sql += " AND e.kind != ?"
            params.append(ENTRY_KIND)
        if without:
            sql += " AND NOT (e.origin = ? AND (e.external_id = ? OR e.external_id LIKE ?))"
            params += [ENTRY_ORIGIN, without, without + "#%"]
        return sum((Decimal(r[0]) for r in db.execute(sql, params)), Decimal(0))

    def _value_on(self, db, account_id, vals, day, exclude=None):
        """(value, the reading behind it or None) on the day: the balance (revaluations included)."""
        return self._balance(db, account_id, day, without=exclude), in_force(vals, day, exclude)

    @staticmethod
    def _revaluation_account(db, entity):
        row = db.execute("SELECT id FROM accounts WHERE entity_id = ? AND type = 'equity' AND subtype = 'revaluation' ORDER BY created_at LIMIT 1",
                         (entity,)).fetchone()
        if row:
            return row[0]
        account_id = store.new_id("a")
        db.execute("INSERT INTO accounts (id, entity_id, type, subtype, name, origin, created_at) VALUES (?,?,?,?,?,?,?)",
                   (account_id, entity, "equity", "revaluation", "Property revaluation", "manual", store.now()))
        return account_id

    def _revalue(self, db, account, from_day, actor):
        """Post the account's revaluations from a day on, from its active readings: void those posted, then for each
        reading (by day, then as recorded) the difference between its value and the balance that day."""
        ledger = store.Ledger(db, actor)
        for (entry_id,) in db.execute("SELECT DISTINCT e.id FROM entries e JOIN lines l ON l.entry_id = e.id WHERE l.account_id = ? "
                                      "AND e.kind = ? AND e.status = 'posted' AND e.occurred_on >= ?",
                                      (account["id"], ENTRY_KIND, from_day)).fetchall():
            db.execute("UPDATE entries SET status = 'void' WHERE id = ?", (entry_id,))
            ledger.log("void", entry_id, {"why": "revaluations reposted from their readings"})
        revaluation = None
        readings = [v for v in valuations.load(db, [account["id"]]).get(account["id"], []) if v.status == "active" and v.as_of >= from_day]
        for v in readings:
            if not self._held(db, account["id"], v.as_of):
                continue
            change = v.value - self._balance(db, account["id"], v.as_of)
            if change == 0:
                continue
            revaluation = revaluation or self._revaluation_account(db, account["entity_id"])
            n = db.execute("SELECT count(*) FROM entries WHERE origin = ? AND (external_id = ? OR external_id LIKE ?)",
                           (ENTRY_ORIGIN, v.id, v.id + "#%")).fetchone()[0]
            ranged = f" (range ${v.low:,.2f}–${v.high:,.2f})" if v.low is not None and v.high is not None else ""
            ledger.post(Entry(v.as_of, ENTRY_KIND, ENTRY_ORIGIN,
                              [Line(account["id"], change, "USD", change, "value"), Line(revaluation, -change, role="counter")],
                              payee=v.source, memo=f"{METHOD_LABEL[v.method]}: ${v.value:,.2f}{ranged}"[:500], note=v.url,
                              external_id=v.id if n == 0 else f"{v.id}#{n}"))

    def _accounts(self, db, entities, include_closed):
        marks = ",".join("?" * len(entities))
        sql = (f"SELECT a.id, a.name, a.subtype, a.entity_id, a.closed_on FROM accounts a WHERE {PROPERTY} "
               f"AND a.entity_id IN ({marks})" + ("" if include_closed else " AND a.closed_on IS NULL") + " ORDER BY a.name")
        return [dict(r) for r in db.execute(sql, entities)]

    def list(self, allowed, book=None, include_closed=False):
        """Property accounts in the allowed books (or one of them)."""
        if book is not None and book not in allowed:
            raise PropertyError(f"This connection was not approved for the book {book!r}")
        books = [book] if book else list(allowed)
        today = self.today()
        db = self._db(readonly=True)
        try:
            book_of = self._books_of(db, books)
            if not book_of:
                return []
            rows = self._accounts(db, list(book_of), include_closed)
            vals = valuations.load(db, [r["id"] for r in rows])
            out = []
            for r in rows:
                mine = vals.get(r["id"], [])
                value, found = self._value_on(db, r["id"], mine, today)
                found = found if found and self._held(db, r["id"], today) else None
                loans = [{"id": l["id"], "name": l["name"], "balance": _money(self._balance(db, l["id"], today))}
                         for l in db.execute("SELECT id, name FROM accounts WHERE secured_by = ? AND closed_on IS NULL ORDER BY name", (r["id"],))]
                out.append({
                    "id": r["id"], "name": r["name"], "kind": KIND.get(r["subtype"], "other"), "book": book_of[r["entity_id"]],
                    "closed": r["closed_on"], "cost": _money(self._balance(db, r["id"], today, cost=True)),
                    "value": _money(value), "value_as_of": found.as_of if found else None,
                    "value_source": found.source if found else "the books",
                    "last_valuations": [{"as_of": v.as_of, "value": _money(v.value), "source": v.source, "method": v.method, "status": v.status}
                                        for v in reversed(mine[-5:])],
                    "loans": loans})
            return out
        finally:
            db.close()

    # ---- writing ---------------------------------------------------------------------------------
    def set_value(self, allowed, account_id, value, source, actor, as_of=None, method="estimate", low=None, high=None, url=None,
                  evidence_text=None, evidence_image=None, origin=None, review=True):
        """Record what a property account is worth from a day on. Returns {status: applied | waiting_for_owner |
        unchanged, ...}. ``origin``: who recorded it (default the actor; ``manual`` for the owner in the app);
        ``review``: hold a large change for the owner (an agent's), or not (the owner's own)."""
        origin = origin or actor
        value = _amount(value, "The value")
        low, high = _amount(low, "The low end"), _amount(high, "The high end")
        if low is not None and low > value or high is not None and high < value:
            raise PropertyError("The value must be within its range (low ≤ value ≤ high)")
        as_of = _day(as_of or self.today(), "The day")
        if as_of > self.today():
            raise PropertyError("The day is in the future")
        source = (source or "").strip()
        if not 1 <= len(source) <= 60:
            raise PropertyError("Name the source (e.g. the estimate service), at most 60 characters")
        if method not in METHODS:
            raise PropertyError(f"The method is one of: {', '.join(METHODS)}")
        if url is not None and (len(url) > 500 or not re.match(r"^https?://", url)):
            raise PropertyError("The link must be an http(s) address, at most 500 characters")
        db = self._db()
        try:
            account = db.execute(f"SELECT a.id, a.name, a.entity_id, a.closed_on FROM accounts a WHERE a.id = ? AND {PROPERTY}",
                                 (account_id,)).fetchone()
            if account is None or account["entity_id"] not in self._books_of(db, allowed):
                raise PropertyError("No property account with that id in the books this connection may use (see property_list)")
            if account["closed_on"]:
                raise PropertyError(f"{account['name']} is closed")
            closed = store.Ledger(db).closed_through(account["entity_id"])
            if closed and as_of <= closed:
                raise PropertyError(f"{as_of} is in a filed year (closed through {closed}); values from {closed} on are kept as filed")
            if not self._held(db, account_id, as_of):
                raise PropertyError(f"{account['name']} holds nothing on {as_of} in the books (bought later, or sold)")
            mine = valuations.load(db, [account_id]).get(account_id, [])
            same = next((v for v in mine if v.as_of == as_of and v.source == source), None)
            if same and (same.value, same.low, same.high, same.method, same.url) == (value, low, high, method, url):
                return self._result("unchanged", account, same, None)
            kept = self.evidence.save(evidence_text, evidence_image) if self.evidence else []
            before, previous = self._value_on(db, account_id, mine, as_of, exclude=same.id if same else None)
            change = None if not before else (value - before) / before
            status = "pending" if review and change is not None and abs(change) > REVIEW_CHANGE else "active"
            moment = store.now()
            with db:
                if same:
                    valuation_id = same.id
                    self._withdraw(db, valuation_id, "replaced by a newer reading")
                    db.execute("UPDATE account_valuations SET value = ?, low = ?, high = ?, method = ?, url = ?, evidence = coalesce(?, evidence), "
                               "status = ?, origin = ?, updated_at = ? WHERE id = ?",
                               (str(value), _money(low), _money(high), method, url, json.dumps(kept) if kept else None, status, origin, moment, valuation_id))
                else:
                    valuation_id = store.new_id("val")
                    db.execute("INSERT INTO account_valuations (id, account_id, as_of, value, low, high, source, method, url, evidence, status, origin, "
                               "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                               (valuation_id, account_id, as_of, str(value), _money(low), _money(high), source, method, url,
                                json.dumps(kept) if kept else None, status, origin, moment, moment))
                ledger = store.Ledger(db, actor)
                ledger.log("valuation", account_id, {"valuation": valuation_id, "as_of": as_of, "value": str(value), "source": source,
                                                     "method": method, "status": status})
                if status == "pending":
                    self._ask(db, account, valuation_id, as_of, value, low, high, source, method, url, before, previous, change)
                else:
                    self._revalue(db, account, as_of, actor)
                if same and same.status == "active" and status == "pending":
                    self._revalue(db, account, as_of, actor)      # the replaced reading no longer counts
            saved = valuations.load(db, [account_id])[account_id]
            return self._result("waiting_for_owner" if status == "pending" else "applied", account,
                                next(v for v in saved if v.id == valuation_id), before, change)
        finally:
            db.close()

    def _result(self, outcome, account, valuation, before, change=None):
        return {"status": outcome, "account_id": account["id"], "account": account["name"], "as_of": valuation.as_of,
                "value": _money(valuation.value), "source": valuation.source, "previous_value": _money(before),
                "change_percent": None if change is None else f"{change * 100:.1f}",
                "note": {"applied": "The value is in the books from that day (a revaluation entry on the account).",
                         "waiting_for_owner": f"The change is more than {REVIEW_CHANGE * 100:.0f}% from the value in force; "
                                              "it counts once the owner confirms it in FinSoft.",
                         "unchanged": "This value was already recorded."}[outcome]}

    def _ask(self, db, account, valuation_id, as_of, value, low, high, source, method, url, before, previous, change):
        summary = (f"New value for {account['name']}: ${value:,.2f} from {source} ({change * 100:+.1f}% from ${before:,.2f}) — "
                   "use it?")
        payload = {"tx": {"network": None, "tx_hash": None, "movements": []}, "options": ["accept", "reject"],
                   "valuation": {"id": valuation_id, "as_of": as_of, "value": str(value), "low": _money(low), "high": _money(high),
                                 "source": source, "method": method, "url": url, "change": f"{change * 100:.1f}",
                                 "previous": {"value": _money(before), "as_of": previous.as_of if previous else None,
                                              "source": previous.source if previous else "the books"}}}
        db.execute("INSERT INTO questions (id, kind, status, account_id, occurred_at, summary, payload, origin, external_id, created_at) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (store.new_id("q"), "property_value", "open", account["id"], as_of + "T00:00:00Z", summary, json.dumps(payload), ORIGIN,
                    store.new_id("ask"), store.now()))

    @staticmethod
    def _withdraw(db, valuation_id, why):
        for qid, payload in db.execute("SELECT id, payload FROM questions WHERE origin = ? AND status = 'open'", (ORIGIN,)).fetchall():
            if json.loads(payload)["valuation"]["id"] == valuation_id:
                db.execute("UPDATE questions SET status = 'dismissed', answer = ?, answered_at = ? WHERE id = ?",
                           (json.dumps({"action": "withdrawn", "why": why}), store.now(), qid))

    def answer(self, question_id, answer, actor="owner"):
        """The owner's choice on a value held for review: ``accept`` puts it in force, ``reject`` keeps the one in force."""
        action = answer.get("action")
        if action not in ("accept", "reject"):
            raise LedgerError("Answer with accept (use the new value) or reject (keep the value in force)")
        db = self._db()
        try:
            row = db.execute("SELECT * FROM questions WHERE id = ? AND origin = ?", (question_id, ORIGIN)).fetchone()
            if row is None:
                raise KeyError(question_id)
            if row["status"] != "open":
                raise LedgerError("This question was already answered")
            info = json.loads(row["payload"])["valuation"]
            valuation_id = info["id"]
            with db:
                db.execute("UPDATE account_valuations SET status = ?, updated_at = ? WHERE id = ?",
                           ("active" if action == "accept" else "rejected", store.now(), valuation_id))
                if action == "accept":
                    account = db.execute("SELECT id, name, entity_id FROM accounts WHERE id = ?", (row["account_id"],)).fetchone()
                    self._revalue(db, account, info["as_of"], actor)
                db.execute("UPDATE questions SET status = 'answered', answer = ?, answered_at = ? WHERE id = ?",
                           (json.dumps({"action": action}), store.now(), question_id))
                store.Ledger(db, actor).log("valuation_answer", row["account_id"], {"valuation": valuation_id, "action": action})
            return {"question": question_id, "action": action}
        finally:
            db.close()
