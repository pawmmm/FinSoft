"""Payees as the books' users and agents see them (docs/payees.md): the list with how often each was used in the
caller's books and its aliases; renaming, merging and aliases (written through ``ledger.store.Payees``, each change in
the audit log); and the bank wording no payee is known for yet, grouped, for naming.

The registry is shared by every book, so a caller sees and changes only payees used in its books (or not used yet)."""

import json
from collections import defaultdict
from pathlib import Path

from ..ledger import store
from ..ledger.store import LedgerError
from . import Registry, clean, no_payee


class PayeeError(ValueError):
    pass


class PayeesService:
    def __init__(self, path):
        self.path = Path(path)

    # ---- scope ---------------------------------------------------------------------------------
    @staticmethod
    def _entities(db, books):
        if not books:
            return set()
        return {r[0] for r in db.execute(f"SELECT entity_id FROM book_entities WHERE book_id IN ({','.join('?' * len(books))})", list(books))}

    @staticmethod
    def _uses(db, entities):
        """{payee id: entries in these owners' books}."""
        if not entities:
            return {}
        marks = ",".join("?" * len(entities))
        return dict(db.execute(f"""SELECT e.payee_id, count(DISTINCT e.id) FROM entries e JOIN lines l ON l.entry_id = e.id
                                   JOIN accounts a ON a.id = l.account_id
                                   WHERE e.payee_id IS NOT NULL AND e.status = 'posted' AND a.entity_id IN ({marks})
                                   GROUP BY e.payee_id""", list(entities)))

    def _visible(self, db, entities, payee_id):
        """The payee, when the caller may see it: used in its books, or not used in any."""
        row = db.execute("SELECT id, name, merged_into FROM payees WHERE id = ?", (payee_id,)).fetchone()
        if row is None or row["merged_into"]:
            raise PayeeError(f"No payee {payee_id!r} (see payees_list)")
        if payee_id in self._uses(db, entities):
            return row
        if db.execute("SELECT 1 FROM entries WHERE payee_id = ? AND status = 'posted'", (payee_id,)).fetchone():
            raise PayeeError(f"No payee {payee_id!r} in the books this connection may use")
        return row

    # ---- reading -------------------------------------------------------------------------------
    def list(self, books, query=None, limit=200):
        """The payees of the caller's books (and those not used yet), most used first, with their aliases."""
        db = store.connect(self.path, readonly=True)
        try:
            entities = self._entities(db, books)
            uses = self._uses(db, entities)
            used = {r[0] for r in db.execute("SELECT DISTINCT payee_id FROM entries WHERE payee_id IS NOT NULL AND status = 'posted'")}
            aliases = defaultdict(list)
            for a in db.execute("SELECT id, payee_id, kind, pattern, memo, origin FROM payee_aliases ORDER BY kind, pattern"):
                aliases[a["payee_id"]].append({"id": a["id"], "kind": a["kind"], "pattern": a["pattern"], "memo": a["memo"],
                                               "origin": a["origin"]})
            words = (query or "").lower().split()
            out = []
            for p in db.execute("SELECT id, name, created_at FROM payees WHERE merged_into IS NULL"):
                if p["id"] not in uses and p["id"] in used:
                    continue                                   # another book's payee
                if words and not all(w in p["name"].lower() or any(w in a["pattern"] for a in aliases[p["id"]]) for w in words):
                    continue
                out.append({"id": p["id"], "name": p["name"], "entries": uses.get(p["id"], 0), "aliases": aliases[p["id"]],
                            "created_at": p["created_at"]})
            out.sort(key=lambda p: (-p["entries"], p["name"].lower()))
            return {"payees": out[:max(1, min(int(limit), 1000))], "total": len(out)}
        finally:
            db.close()

    def unresolved(self, books, limit=100):
        """Bank wording no payee is known for: transactions of the caller's books still asked about, or posted without a
        payee, grouped by their cleaned wording, most frequent first — with Plaid's merchant name, the account's
        institution, and the payee FinSoft would suggest."""
        db = store.connect(self.path, readonly=True)
        try:
            entities = self._entities(db, books)
            if not entities:
                return {"groups": [], "total": 0}
            marks = ",".join("?" * len(entities))
            registry = Registry(db)
            groups = {}
            for t in db.execute(f"""SELECT t.id, t.date, t.amount, t.name, t.merchant_name, t.merchant_entity_id, t.status, t.payload,
                                           i.institution, a.entity_id
                                    FROM bank_transactions t JOIN bank_accounts b ON b.id = t.bank_account_id
                                    JOIN bank_items i ON i.id = b.item_id JOIN accounts a ON a.id = b.account_id
                                    LEFT JOIN entries e ON e.id = t.entry_id
                                    WHERE a.entity_id IN ({marks}) AND b.ignored = 0
                                      AND (t.status = 'question' OR (t.status = 'posted' AND e.status = 'posted' AND e.payee_id IS NULL
                                           AND e.kind != 'transfer'))
                                      AND NOT EXISTS (SELECT 1 FROM questions q WHERE q.id = t.question_id AND q.status = 'open'
                                                      AND q.kind = 'bank_transfer')   -- between the owner's accounts: no payee
                                    ORDER BY t.date DESC""", list(entities)):
                wording = json.loads(t["payload"]).get("original_description") or t["name"]
                if no_payee(wording):
                    continue                                   # an ATM withdrawal, a deposit, a transfer: no company to name
                res = registry.resolve(wording, t["merchant_name"], t["merchant_entity_id"], t["institution"])
                if res.how != "unresolved":
                    continue                                   # known now: a payee was named since
                key = clean(wording) or (t["name"] or "").lower()
                g = groups.setdefault(key, {"pattern": res.alias[1] if res.alias else None, "wording": wording,
                                            "merchant_name": t["merchant_name"], "institution": t["institution"],
                                            "suggested_name": res.name, "processor": res.processor, "count": 0, "asked": 0,
                                            "last_date": t["date"], "transaction_ids": []})
                g["count"] += 1
                g["asked"] += t["status"] == "question"
                if len(g["transaction_ids"]) < 5:
                    g["transaction_ids"].append(t["id"])
            out = sorted(groups.values(), key=lambda g: (-g["count"], g["pattern"] or ""))
            return {"groups": out[:max(1, min(int(limit), 500))], "total": len(out)}
        finally:
            db.close()

    # ---- changes -------------------------------------------------------------------------------
    def _change(self, books, actor, work):
        db = store.connect(self.path)
        try:
            entities = self._entities(db, books)
            with db:
                result = work(db, entities, store.Payees(db, actor))
            return result
        except LedgerError as error:
            raise PayeeError(str(error)) from None
        finally:
            db.close()

    def _one(self, db, payee_id):
        p = db.execute("SELECT id, name FROM payees WHERE id = ?", (payee_id,)).fetchone()
        aliases = [dict(a) for a in db.execute("SELECT id, kind, pattern, memo, origin FROM payee_aliases WHERE payee_id = ? "
                                               "ORDER BY kind, pattern", (payee_id,))]
        return {"id": p["id"], "name": p["name"], "aliases": aliases}

    def create(self, books, name, actor):
        def work(db, entities, payees):
            return self._one(db, payees.ensure(name, actor))
        return self._change(books, actor, work)

    def rename(self, books, payee_id, name, actor):
        def work(db, entities, payees):
            self._visible(db, entities, payee_id)
            payees.rename(payee_id, name)
            return self._one(db, payee_id)
        return self._change(books, actor, work)

    def merge(self, books, payee_id, into_id, actor):
        def work(db, entities, payees):
            self._visible(db, entities, payee_id)
            self._visible(db, entities, into_id)
            payees.merge(payee_id, into_id)
            return self._one(db, into_id)
        return self._change(books, actor, work)

    def add_alias(self, books, payee_id, pattern, actor, kind="text", memo=None):
        def work(db, entities, payees):
            self._visible(db, entities, payee_id)
            payees.add_alias(payee_id, kind, pattern, actor, memo=memo)
            return self._one(db, payee_id)
        return self._change(books, actor, work)

    def remove_alias(self, books, alias_id, actor):
        def work(db, entities, payees):
            row = db.execute("SELECT payee_id FROM payee_aliases WHERE id = ?", (alias_id,)).fetchone()
            if row is None:
                raise PayeeError(f"No alias {alias_id!r}")
            self._visible(db, entities, row["payee_id"])
            payees.remove_alias(alias_id)
            return self._one(db, row["payee_id"])
        return self._change(books, actor, work)
