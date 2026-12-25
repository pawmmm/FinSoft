"""A bank or card transaction that pays an open invoice or bill (docs/mcp.md, "Invoices and bills"): found by the bank
feed before its rules, and recorded split by the document's lines — the same split ``DocumentsService.pay`` makes.

A transaction matches a document of its account's owner when money left for a bill or came in for an invoice, the amount
is exactly what the document still owes, and the day is from a week before the document was issued to a year after.
The match is **sure** — the feed records the payment without asking — when it is the only such document and the bank's
wording names it: its number, or its counterparty (every word of the counterparty's name, legal endings aside, or the
payee the wording resolved to). Otherwise the question about the transaction offers the document."""

import json
import re
from datetime import date, timedelta
from decimal import Decimal

from ..ledger.store import new_id, now, text
from ..payees import norm
from .service import ZERO, split

BEFORE, AFTER = 7, 365
LEGAL = {"llc", "inc", "corp", "co", "ltd", "lp", "llp", "pc", "pllc", "the", "and", "company", "corporation", "incorporated"}


def _key(value):
    return re.sub(r"[^A-Z0-9]", "", (value or "").upper())


def _open(db, entity_id, kind):
    """Open documents of the owner, with what each still owes and each line's remaining amount."""
    out = []
    for d in db.execute("SELECT * FROM documents WHERE entity_id = ? AND kind = ? AND status = 'open' ORDER BY issued_on",
                        (entity_id, kind)).fetchall():
        lines = db.execute("SELECT id, account_id, description, amount FROM document_lines WHERE document_id = ? ORDER BY position",
                           (d["id"],)).fetchall()
        paid_lines, paid = {}, ZERO
        for p in db.execute("SELECT p.amount, p.allocations FROM document_payments p JOIN entries e ON e.id = p.entry_id "
                            "WHERE p.document_id = ? AND e.status = 'posted'", (d["id"],)):
            paid += Decimal(p["amount"])
            for line_id, part in json.loads(p["allocations"]).items():
                paid_lines[line_id] = paid_lines.get(line_id, ZERO) + Decimal(part)
        balance = Decimal(d["total"]) - paid
        if balance > 0:
            out.append({"row": d, "balance": balance, "lines": lines,
                        "remaining": [(l["id"], Decimal(l["amount"]) - paid_lines.get(l["id"], ZERO)) for l in lines]})
    return out


def names_it(doc, wording, payee=None):
    """Whether the bank's wording (or the payee it resolved to) names the document: its number or its counterparty."""
    number = _key(doc["number"])
    if len(number) >= 4 and number in _key(wording):
        return True
    words = [w for w in norm(doc["counterparty"]).split() if w not in LEGAL]
    if not words:
        return False
    said = f" {norm(wording)} "
    if all(f" {w} " in said for w in words):
        return True
    return bool(payee) and norm(payee) == norm(doc["counterparty"])


def find(db, entity_id, amount, day, wording, payee=None):
    """The open document this transaction (``amount``: signed, as on the money account) may pay: {document, sure} or None."""
    kind = "bill" if amount < 0 else "invoice"
    when = date.fromisoformat(day)
    found = [d for d in _open(db, entity_id, kind)
             if d["balance"] == abs(amount)
             and date.fromisoformat(d["row"]["issued_on"]) - timedelta(days=BEFORE) <= when <= date.fromisoformat(d["row"]["issued_on"]) + timedelta(days=AFTER)]
    if not found:
        return None
    named = [d for d in found if names_it(d["row"], wording, payee)]
    if len(named) == 1:                                   # named: sure, even beside others of the same amount
        return {"document": named[0], "sure": True}
    if len(found) == 1:
        return {"document": found[0], "sure": False}
    return None                                           # several the same amount, none named: asked as usual


def view(match):
    d = match["document"]["row"]
    return {"id": d["id"], "kind": d["kind"], "number": d["number"], "counterparty": d["counterparty"], "issued_on": d["issued_on"],
            "balance": text(match["document"]["balance"]), "sure": match["sure"]}


def lines_for(doc, amount):
    """[(account id, signed amount, memo)] for a payment of ``amount`` (positive): the document's lines split as it owes."""
    sign = -1 if doc["row"]["kind"] == "invoice" else 1
    accounts = {l["id"]: l for l in doc["lines"]}
    parts = split(amount, doc["remaining"])
    return parts, [(accounts[i]["account_id"], sign * p, accounts[i]["description"]) for i, p in parts]


def record(db, ledger, doc, entry_id, paid_on, amount, parts, how="posted"):
    d = doc["row"]
    db.execute("INSERT INTO document_payments (id, document_id, entry_id, paid_on, amount, allocations, how, created_at) "
               "VALUES (?,?,?,?,?,?,?,?)",
               (new_id("dpy"), d["id"], entry_id, paid_on, text(amount), json.dumps({i: text(p) for i, p in parts}), how, now()))
    db.execute("UPDATE documents SET updated_at = ? WHERE id = ?", (now(), d["id"]))
    ledger.log("document_payment", d["id"], {"entry_id": entry_id, "paid_on": paid_on, "amount": text(amount), "how": how,
                                             "via": "bank feed"})
