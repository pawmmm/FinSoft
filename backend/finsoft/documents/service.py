"""Invoices and bills: what an owner billed someone (an invoice: money it is owed) and what it was billed (a bill: money it
owes), kept as documents next to the ledger.

For a cash-basis owner a document posts nothing: no balance, statement or tax figure changes until it is paid. Its payment
is a ledger entry on the day the money moves — the bank (or other money account) on one side and the document's lines on
the other, split in proportion when it is paid in parts — posted here through the accounting service's own rules, or an
entry already in the books (a bank deposit, a feed's record) linked to it. A document is paid when its payments' posted
entries add up to its total; voiding a payment's entry reopens it. Accrual-basis owners are not supported yet (their
documents would be posted as receivables and payables when issued).

Every call names the books its caller may use; every change is in the audit log under the caller."""

import json
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal

from ..accounting.service import AccountingError, AccountingService, _amount, _day
from ..ledger import store
from ..ledger.store import Ledger, new_id, text

ZERO = Decimal(0)
CENT = Decimal("0.01")
KINDS = ("invoice", "bill")
MAX_LINES = 49                    # the payment entry adds the money account's line (entries have at most 50)
# Where a line may go when the document is paid: an invoice's income (or a deposit held, a receivable it settles), a
# bill's expense (or an asset bought, a liability it settles). Never a self-custody wallet (coins move through the feed).
LINE_TYPES = {"invoice": ("income", "liability", "asset"), "bill": ("expense", "liability", "asset")}
MONEY_SUBTYPES = ("clearing", "in_transit")    # non-financial accounts money may also come through


class DocumentError(AccountingError):
    """A request that cannot be done; the message says why and what to do instead."""


def _text(value, what, size, required=False):
    value = " ".join((value or "").split()) or None
    if required and not value:
        raise DocumentError(f"The {what} is required")
    if value and len(value) > size:
        raise DocumentError(f"The {what} has at most {size} characters")
    return value


def _positive(value, what):
    try:
        amount = _amount(value, what)
    except AccountingError as error:
        raise DocumentError(str(error)) from None
    if amount <= 0:
        raise DocumentError(f"The {what} must be more than zero")
    return amount


def _when(value, what):
    try:
        return _day(value, what)
    except AccountingError as error:
        raise DocumentError(str(error)) from None


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def split(amount, remaining):
    """``amount`` spread over lines in proportion to what each still owes (``remaining``: [(line id, Decimal)]), to the
    cent, the last line taking what rounding leaves; paying the whole balance pays each line exactly what it owes."""
    owed = sum((r for _, r in remaining), ZERO)
    if amount == owed:
        return [(i, r) for i, r in remaining if r != 0]
    live = [(i, r) for i, r in remaining if r > 0]
    out, given = [], ZERO
    for n, (line_id, r) in enumerate(live):
        part = amount - given if n == len(live) - 1 else (amount * r / owed).quantize(CENT, ROUND_HALF_UP)
        given += part
        if part != 0:
            out.append((line_id, part))
    return out


class DocumentsService:
    def __init__(self, path, accounting=None, today=None):
        self.accounting = accounting or AccountingService(path, today)
        self.path = self.accounting.path
        self.today = self.accounting.today

    def _read(self):
        return store.connect(self.path, readonly=True)

    def _write(self):
        return store.connect(self.path)

    # ---- reading -----------------------------------------------------------------------------
    def _views(self, db, rows):
        if not rows:
            return []
        ids = [r["id"] for r in rows]
        marks = ",".join("?" * len(ids))
        lines, payments = {}, {}
        for l in db.execute(f"""SELECT d.*, a.name AS account FROM document_lines d JOIN accounts a ON a.id = d.account_id
                                WHERE d.document_id IN ({marks}) ORDER BY d.document_id, d.position""", ids):
            lines.setdefault(l["document_id"], []).append(l)
        for p in db.execute(f"""SELECT p.*, e.status AS entry_status FROM document_payments p JOIN entries e ON e.id = p.entry_id
                                WHERE p.document_id IN ({marks}) ORDER BY p.paid_on, p.created_at""", ids):
            payments.setdefault(p["document_id"], []).append(p)
        book_of = AccountingService._book_of(db)
        names = dict(db.execute("SELECT id, name FROM entities"))
        today = self.today()
        out = []
        for d in rows:
            posted = [p for p in payments.get(d["id"], []) if p["entry_status"] == "posted"]
            paid_lines = {}
            for p in posted:
                for line_id, part in json.loads(p["allocations"]).items():
                    paid_lines[line_id] = paid_lines.get(line_id, ZERO) + Decimal(part)
            total = Decimal(d["total"])
            paid = sum((Decimal(p["amount"]) for p in posted), ZERO)
            balance = total - paid
            if d["status"] == "void":
                status = "void"
            elif balance <= 0:
                status = "paid"
            else:
                status = "partly_paid" if paid > 0 else "open"
            out.append({
                "id": d["id"], "book": book_of.get(d["entity_id"]), "entity_id": d["entity_id"], "owner": names.get(d["entity_id"]),
                "kind": d["kind"], "number": d["number"], "counterparty": d["counterparty"], "issued_on": d["issued_on"],
                "due_on": d["due_on"], "memo": d["memo"], "note": d["note"], "total": d["total"], "paid": text(paid),
                "balance": text(balance if d["status"] != "void" else ZERO), "status": status,
                "overdue": bool(status in ("open", "partly_paid") and d["due_on"] and d["due_on"] < today),
                "void_reason": d["void_reason"], "origin": d["origin"], "created_at": d["created_at"],
                "lines": [{"id": l["id"], "description": l["description"], "amount": l["amount"], "account_id": l["account_id"],
                           "account": l["account"], "paid": text(paid_lines.get(l["id"], ZERO))} for l in lines.get(d["id"], [])],
                "payments": [{"entry_id": p["entry_id"], "paid_on": p["paid_on"], "amount": p["amount"], "how": p["how"],
                              "entry_status": p["entry_status"]} for p in payments.get(d["id"], [])],
            })
        return out

    def list(self, books, book=None, kind=None, status=None):
        """The documents of the caller's books (or one book), newest first; ``status``: open (open or partly paid), paid,
        void, or all (default)."""
        if kind is not None and kind not in KINDS:
            raise DocumentError(f"Unknown kind {kind!r}; invoice or bill")
        if status not in (None, "all", "open", "paid", "void"):
            raise DocumentError("status is open, paid, void or all")
        db = self._read()
        try:
            entities = AccountingService._entities(db, books, book)
            if not entities:
                return []
            marks = ",".join("?" * len(entities))
            sql = f"SELECT * FROM documents WHERE entity_id IN ({marks})"
            args = sorted(entities)
            if kind:
                sql += " AND kind = ?"
                args.append(kind)
            rows = db.execute(sql + " ORDER BY issued_on DESC, created_at DESC", args).fetchall()
            out = self._views(db, rows)
        finally:
            db.close()
        if status == "open":
            out = [d for d in out if d["status"] in ("open", "partly_paid")]
        elif status in ("paid", "void"):
            out = [d for d in out if d["status"] == status]
        return out

    def get(self, books, document_id):
        db = self._read()
        try:
            return self._views(db, [self._document(db, books, document_id)])[0]
        finally:
            db.close()

    @staticmethod
    def _document(db, books, document_id):
        row = db.execute("SELECT * FROM documents WHERE id = ?", (document_id,)).fetchone()
        if row is None or row["entity_id"] not in AccountingService._entities(db, books):
            raise DocumentError(f"No invoice or bill {document_id!r} in the books this connection may use (see documents_list)")
        return row

    # ---- issuing -----------------------------------------------------------------------------
    def create(self, books, book, spec, actor, dry_run=False, entity_id=None):
        """Record an invoice the owner issued or a bill it received (``dry_run``: check it only). It posts nothing. The
        same number with the same content again is ``unchanged``; a number in use with other content is refused (void the
        old document first)."""
        kind = spec.get("kind")
        if kind not in KINDS:
            raise DocumentError("kind is invoice (the owner billed someone) or bill (the owner was billed)")
        number = _text(spec.get("number"), "number", 40, required=True)
        counterparty = _text(spec.get("counterparty"), "counterparty", 120, required=True)
        issued_on = _when(spec.get("issued_on"), "issue date")
        if issued_on > self.today():
            raise DocumentError(f"{issued_on} is in the future; record the document on or after the day it is issued")
        due_on = spec.get("due_on")
        if due_on is not None:
            due_on = _when(due_on, "due date")
            if due_on < issued_on:
                raise DocumentError("The due date is before the issue date")
        memo, note = _text(spec.get("memo"), "memo", 500), _text(spec.get("note"), "note", 1000)
        raw = spec.get("lines") or []
        if not 1 <= len(raw) <= MAX_LINES:
            raise DocumentError(f"A document has 1 to {MAX_LINES} lines")
        db = self._write()
        try:
            try:
                owner = self.accounting._entity_for(db, books, book, entity_id)
            except AccountingError as error:
                raise DocumentError(str(error)) from None
            entity = db.execute("SELECT * FROM entities WHERE id = ?", (owner,)).fetchone()
            if entity["basis"] != "cash":
                raise DocumentError(f"{entity['name']} keeps its books on the accrual basis; documents are for cash-basis books "
                                    "for now (post the receivable or payable as a journal entry)")
            lines, total = [], ZERO
            for n, item in enumerate(raw, 1):
                try:
                    account = AccountingService._account(db, item.get("account_id"), {owner})
                except AccountingError:
                    raise DocumentError(f"Line {n}: no account {item.get('account_id')!r} of {entity['name']} (see accounts_list)") from None
                if account["type"] not in LINE_TYPES[kind] or account["subtype"] == "crypto_wallet":
                    allowed = " or ".join(LINE_TYPES[kind])
                    raise DocumentError(f"Line {n}: {account['name']} cannot take {'an invoice' if kind == 'invoice' else 'a bill'}'s "
                                        f"line; use an {allowed} account (what the line is, recorded when it is paid)")
                if account["closed_on"] and issued_on > account["closed_on"]:
                    raise DocumentError(f"Line {n}: {account['name']} was closed on {account['closed_on']}")
                amount = _positive(item.get("amount"), f"amount of line {n}")
                description = _text(item.get("description"), f"description of line {n}", 300, required=True)
                lines.append({"description": description, "amount": text(amount), "account_id": account["id"], "account": account["name"]})
                total += amount
            view = {"id": None, "book": book, "entity_id": owner, "kind": kind, "number": number, "counterparty": counterparty,
                    "issued_on": issued_on, "due_on": due_on, "memo": memo, "note": note, "total": text(total), "lines": lines}
            same = db.execute("SELECT * FROM documents WHERE entity_id = ? AND kind = ? AND number = ? AND status != 'void'",
                              (owner, kind, number)).fetchone()
            if same:
                old = self._views(db, [same])[0]
                keep = ("counterparty", "issued_on", "due_on", "total")
                if all(old[k] == view[k] for k in keep) and \
                        [(l["description"], l["amount"], l["account_id"]) for l in old["lines"]] == \
                        [(l["description"], l["amount"], l["account_id"]) for l in lines]:
                    return {"status": "unchanged", "document": old}
                raise DocumentError(f"{kind.capitalize()} {number} is already recorded ({same['id']}) with other content; void it "
                                    "first (document_void) or use another number")
            if dry_run:
                return {"status": "preview", "document": view,
                        "effect": "Nothing is posted: the books change when it is paid (document_pay)"}
            now = _now()
            document_id = new_id("doc")
            with db:
                db.execute("""INSERT INTO documents (id, entity_id, kind, number, counterparty, issued_on, due_on, memo, note, total,
                              origin, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                           (document_id, owner, kind, number, counterparty, issued_on, due_on, memo, note, text(total), actor, now, now))
                for n, l in enumerate(lines):
                    db.execute("INSERT INTO document_lines (id, document_id, position, description, amount, account_id) VALUES (?,?,?,?,?,?)",
                               (new_id("dln"), document_id, n, l["description"], l["amount"], l["account_id"]))
                Ledger(db, actor).log("document_issue", document_id, {"kind": kind, "number": number, "counterparty": counterparty,
                                                                       "issued_on": issued_on, "total": text(total), "lines": lines})
            return {"status": "recorded", "document": self._views(db, [db.execute("SELECT * FROM documents WHERE id = ?",
                                                                                    (document_id,)).fetchone()])[0]}
        finally:
            db.close()

    def void(self, books, document_id, reason, actor, dry_run=False):
        """Void a document issued by mistake (kept, marked void). One with a payment in the books is not voided: void the
        payment's entry first."""
        reason = _text(reason, "reason", 500, required=True)
        db = self._write()
        try:
            row = self._document(db, books, document_id)
            view = self._views(db, [row])[0]
            if row["status"] == "void":
                raise DocumentError("This document is already void")
            if any(p["entry_status"] == "posted" for p in view["payments"]):
                raise DocumentError("This document has a payment in the books; void that entry first (entry_void) if it was wrong")
            if dry_run:
                return {"status": "preview", "document": view}
            with db:
                db.execute("UPDATE documents SET status = 'void', void_reason = ?, updated_at = ? WHERE id = ?", (reason, _now(), document_id))
                Ledger(db, actor).log("document_void", document_id, {"reason": reason, "number": row["number"]})
            return {"status": "voided", "document": self._views(db, [db.execute("SELECT * FROM documents WHERE id = ?",
                                                                                  (document_id,)).fetchone()])[0]}
        finally:
            db.close()

    # ---- payments ----------------------------------------------------------------------------
    def _remaining(self, db, row):
        view = self._views(db, [row])[0]
        if view["status"] == "void":
            raise DocumentError("This document is void")
        remaining = [(l["id"], Decimal(l["amount"]) - Decimal(l["paid"])) for l in view["lines"]]
        return view, remaining, Decimal(view["balance"])

    def _record(self, document_id, entry_id, paid_on, amount, parts, how, actor):
        def after(db, ledger, entry=None):
            db.execute("""INSERT INTO document_payments (id, document_id, entry_id, paid_on, amount, allocations, how, created_at)
                          VALUES (?,?,?,?,?,?,?,?)""",
                       (new_id("dpy"), document_id, entry_id or entry.id, paid_on, text(amount),
                        json.dumps({i: text(p) for i, p in parts}), how, _now()))
            db.execute("UPDATE documents SET updated_at = ? WHERE id = ?", (_now(), document_id))
            ledger.log("document_payment", document_id, {"entry_id": entry_id or entry.id, "paid_on": paid_on,
                                                         "amount": text(amount), "how": how})
        return after

    def pay(self, books, document_id, paid_on, account_id, actor, amount=None, memo=None, dry_run=False):
        """Record a document's payment: an entry on ``paid_on`` with the money account (``account_id``: a bank, card, cash
        or clearing account of the document's owner) on one side and the document's lines on the other (an invoice's
        income in, a bill's expense out), for ``amount`` (default: what is still owed; less pays each line in proportion)."""
        paid_on = _when(paid_on, "payment date")
        db = self._read()
        try:
            row = self._document(db, books, document_id)
            view, remaining, balance = self._remaining(db, row)
            if balance <= 0:
                raise DocumentError(f"{row['kind'].capitalize()} {row['number']} is already paid")
            amount = balance if amount is None else _positive(amount, "amount")
            if amount > balance:
                raise DocumentError(f"The amount {text(amount)} is more than the {text(balance)} still owed")
            try:
                money_account = AccountingService._account(db, account_id, {row["entity_id"]})
            except AccountingError:
                raise DocumentError(f"No account {account_id!r} of this document's owner to pay through (see accounts_list)") from None
            if not (money_account["is_financial"] or money_account["subtype"] in MONEY_SUBTYPES) or \
                    money_account["type"] not in ("asset", "liability") or money_account["id"] in {l["account_id"] for l in view["lines"]}:
                raise DocumentError(f"{money_account['name']} is not an account money moves through (a bank, card, cash or "
                                    "clearing account); an entry already in the books can be linked instead (document_link_payment)")
            parts = split(amount, remaining)
            accounts = {l["id"]: l for l in view["lines"]}
            sign = -1 if row["kind"] == "invoice" else 1
            n = len(view["payments"]) + 1
            spec = {"date": paid_on, "kind": "deposit" if row["kind"] == "invoice" else "payment", "payee": row["counterparty"],
                    "number": row["number"], "memo": memo or f"{'Invoice' if row['kind'] == 'invoice' else 'Bill'} {row['number']} paid"
                                                         + ("" if amount == balance and not view["payments"] else f" ({text(amount)} of {view['total']})"),
                    "note": f"Payment of {row['kind']} {row['number']} ({document_id})",
                    "reference": f"document:{document_id}:{n}",
                    "lines": [{"account_id": money_account["id"], "amount": text(-sign * amount), "memo": f"{row['kind'].capitalize()} {row['number']}"}] +
                             [{"account_id": accounts[i]["account_id"], "amount": text(sign * p), "memo": accounts[i]["description"]} for i, p in parts]}
        finally:
            db.close()
        result = self.accounting.post_entry(books, spec, actor, dry_run,
                                            after=self._record(document_id, None, paid_on, amount, parts, "posted", actor))
        if result["status"] == "unchanged":
            raise DocumentError(f"That payment is already recorded (entry {result['entry']['id']})")
        return {**result, "document": self.get(books, document_id) if not dry_run else
                {**view, "paid": text(Decimal(view["paid"]) + amount), "balance": text(balance - amount),
                 "status": "paid" if amount == balance else "partly_paid"}}

    def link_payment(self, books, document_id, entry_id, actor, amount=None, dry_run=False):
        """Mark an entry already in the books (a deposit or payment the bank feed or a question filed) as this document's
        payment, for ``amount`` (default: what is still owed). The entry is not changed; it should already record the
        income or expense the document's lines name."""
        db = self._write()
        try:
            row = self._document(db, books, document_id)
            view, remaining, balance = self._remaining(db, row)
            if balance <= 0:
                raise DocumentError(f"{row['kind'].capitalize()} {row['number']} is already paid")
            entry = db.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
            owners = {r[0] for r in db.execute("SELECT DISTINCT a.entity_id FROM lines l JOIN accounts a ON a.id = l.account_id "
                                               "WHERE l.entry_id = ?", (entry_id,))}
            if entry is None or row["entity_id"] not in owners:
                raise DocumentError(f"No entry {entry_id!r} in {view['owner']}'s books")
            if entry["status"] != "posted":
                raise DocumentError("That entry is void")
            if any(p["entry_id"] == entry_id for p in view["payments"]):
                raise DocumentError("That entry is already linked to this document")
            amount = balance if amount is None else _positive(amount, "amount")
            if amount > balance:
                raise DocumentError(f"The amount {text(amount)} is more than the {text(balance)} still owed")
            parts = split(amount, remaining)
            if dry_run:
                return {"status": "preview", "document": {**view, "paid": text(Decimal(view["paid"]) + amount),
                                                          "balance": text(balance - amount),
                                                          "status": "paid" if amount == balance else "partly_paid"}}
            with db:
                self._record(document_id, entry_id, entry["occurred_on"], amount, parts, "linked", actor)(db, Ledger(db, actor))
        finally:
            db.close()
        return {"status": "linked", "document": self.get(books, document_id)}
