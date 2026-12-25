"""Purchases submitted by agents: checked, stored without duplicates, and matched to the bank feed (``matching.py``).

``submit`` takes orders as the merchant shows them. An order is keyed by merchant and order number, its items by
the merchant's item id (else their position), its payments by their id (else kind, day and amount): sending the
same order again changes nothing; a changed order is updated and its filed charges re-filed. Then the charges
already in the feed are matched (``matching.charge_first``) and the bank feed classifies what is waiting."""

import hashlib
import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation

from ..ledger import store
from ..ledger.store import Ledger
from . import matching

CENTS = Decimal("0.01")
METHODS = ("card", "gift_card", "points", "other")
# An item that is really an order-level fee (a state retail delivery fee, a bag fee…): moved to the order's fees.
FEE_ITEM = re.compile(r"\b(retail delivery|delivery|regulatory|bag|environmental|recycling|disposal|bottle deposit)\s+(fees?|charges?|deposits?)\b"
                      r"|\bbottle deposits?\b", re.I)


class PurchaseError(ValueError):
    pass


def _money(value, what, allow_zero=True, negative=False):
    if value is None or value == "":
        return Decimal(0) if allow_zero else None
    try:
        amount = Decimal(str(value).replace(",", "").replace("$", "").strip())
    except InvalidOperation:
        raise PurchaseError(f"{what} must be an amount in US dollars") from None
    if not amount.is_finite() or (amount < 0 and not negative) or (amount == 0 and not allow_zero) or abs(amount) >= Decimal("1e10"):
        raise PurchaseError(f"{what} must be {'more than 0' if not allow_zero else 'zero or more'}")
    if amount != amount.quantize(CENTS):
        raise PurchaseError(f"{what} has more than two decimals")
    return amount.quantize(CENTS)


def _day(value, what):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise PurchaseError(f"{what} must be a day (YYYY-MM-DD)")
    try:
        date.fromisoformat(value)
    except ValueError:
        raise PurchaseError(f"{what} is not a real day") from None
    return value


def _text(value, what, limit, required=True):
    value = (value or "").strip() if isinstance(value, str) or value is None else str(value).strip()
    if required and not value:
        raise PurchaseError(f"{what} is required")
    if len(value) > limit:
        raise PurchaseError(f"{what} is longer than {limit} characters")
    return value or None


class PurchasesService:
    def __init__(self, ledger_path, evidence=None, banks=None, today=None):
        """``banks``: the bank feed (classifies the charges a submission lets through)."""
        self.path, self.evidence, self.banks = ledger_path, evidence, banks
        self.today = today or (lambda: date.today().isoformat())

    def _db(self, readonly=False):
        return store.connect(self.path, readonly=readonly)

    # ---- categories --------------------------------------------------------------------------------
    def categories(self, allowed, book=None):
        if book is not None and book not in allowed:
            raise PurchaseError(f"This connection was not approved for the book {book!r}")
        db = self._db(readonly=True)
        try:
            out = []
            for b in [book] if book else allowed:
                entities = [r[0] for r in db.execute("SELECT entity_id FROM book_entities WHERE book_id = ?", (b,))]
                if not entities:
                    continue
                rows = {r["id"]: dict(r) for r in db.execute(
                    f"SELECT id, name, type, parent_id, entity_id FROM accounts WHERE type IN ('income', 'expense') AND is_hidden = 0 "
                    f"AND entity_id IN ({','.join('?' * len(entities))})", entities)}
                for r in sorted(rows.values(), key=lambda r: (r["type"] != "expense", self._path(rows, r).lower())):
                    out.append({"id": r["id"], "name": r["name"], "path": self._path(rows, r), "type": r["type"], "book": b})
            return out
        finally:
            db.close()

    def cards(self, allowed, book=None):
        """The connected cards and bank accounts of the allowed books a purchase can be paid with: the institution, the
        account, its last digits and the other numbers it is used under (a virtual card, a reissued card). No balances."""
        if book is not None and book not in allowed:
            raise PurchaseError(f"This connection was not approved for the book {book!r}")
        db = self._db(readonly=True)
        try:
            out = []
            for b in [book] if book else allowed:
                for r in db.execute(
                        "SELECT b.id, b.name, b.mask, b.type, i.institution, a.name AS account FROM bank_accounts b "
                        "JOIN bank_items i ON i.id = b.item_id JOIN accounts a ON a.id = b.account_id "
                        "JOIN book_entities be ON be.entity_id = a.entity_id WHERE be.book_id = ? AND i.status != 'removed' "
                        "AND b.ignored = 0 AND b.type IN ('credit', 'depository') ORDER BY i.institution, b.name", (b,)).fetchall():
                    others = [{"last4": c["last4"], "note": c["note"]} for c in db.execute(
                        "SELECT last4, note FROM bank_card_numbers WHERE bank_account_id = ? ORDER BY created_at", (r["id"],))]
                    out.append({"institution": r["institution"], "name": r["name"], "account": r["account"], "type": r["type"],
                                "last4": r["mask"], "other_numbers": others, "book": b})
            return out
        finally:
            db.close()

    @staticmethod
    def _path(rows, r):
        parent = rows.get(r["parent_id"])
        return f"{parent['name']}:{r['name']}" if parent else r["name"]

    # ---- submitting --------------------------------------------------------------------------------
    def _clean(self, raw):
        """A submitted purchase, checked: (header, items, payments)."""
        merchant = _text(raw.get("merchant"), "The merchant", 80)
        order_ref = _text(raw.get("order_ref"), "The order number", 80)
        ordered_on = _day(raw.get("ordered_on"), "The order day")
        if ordered_on > self.today():
            raise PurchaseError("The order day is in the future")
        raw_items = raw.get("items") or []
        if not 1 <= len(raw_items) <= 300:
            raise PurchaseError("A purchase lists 1 to 300 items")
        items, refs = [], set()
        for n, i in enumerate(raw_items, 1):
            ref = _text(i.get("item_ref") or str(n), f"Item {n}'s id", 80)
            if ref in refs:
                raise PurchaseError(f"Item id {ref!r} appears twice")
            refs.add(ref)
            quantity = _money(i.get("quantity") or "1", f"Item {n}'s quantity", allow_zero=False)
            items.append({"item_ref": ref, "position": n, "name": _text(i.get("name"), f"Item {n}'s name", 300),
                          "quantity": str(quantity), "unit_price": None if i.get("unit_price") in (None, "") else str(_money(i.get("unit_price"), f"Item {n}'s unit price")),
                          "amount": _money(i.get("amount"), f"Item {n}'s amount"), "category": _text(i.get("category"), f"Item {n}'s category", 120, False)})
        tax, shipping, fees, discount = (_money(raw.get(k), k.capitalize()) for k in ("tax", "shipping", "fees", "discount"))
        goods = [i for i in items if not FEE_ITEM.search(i["name"])]
        folded = set()
        if goods and len(goods) < len(items):
            folded = {i["item_ref"] for i in items if i not in goods}        # fee lines sent as items are order fees: spread over the goods
            fees += sum((i["amount"] for i in items if i not in goods), Decimal(0))
            items = [{**i, "position": n} for n, i in enumerate(goods, 1)]
            refs = {i["item_ref"] for i in items}
        subtotal = sum((i["amount"] for i in items), Decimal(0))
        total = _money(raw.get("total"), "The total")
        if subtotal + tax + shipping + fees - discount != total:
            raise PurchaseError(f"The items ({subtotal}) + tax ({tax}) + shipping ({shipping}) + fees ({fees}) − discount ({discount}) = "
                                f"{subtotal + tax + shipping + fees - discount}, not the total {total}")
        payments, seen = [], set()
        for n, p in enumerate(raw.get("payments") or [], 1):
            kind = p.get("kind") or "charge"
            if kind not in ("charge", "refund"):
                raise PurchaseError(f"Payment {n}'s kind is charge or refund")
            method = p.get("method") or "card"
            if method not in METHODS:
                raise PurchaseError(f"Payment {n}'s method is one of: {', '.join(METHODS)}")
            amount = _money(p.get("amount"), f"Payment {n}'s amount", allow_zero=False)
            paid_on = _day(p.get("paid_on"), f"Payment {n}'s day")
            last4 = p.get("card_last4")
            if last4 is not None and not re.fullmatch(r"\d{4}", str(last4)):
                raise PurchaseError(f"Payment {n}'s card_last4 must be the card's last 4 digits")
            covers = p.get("items")
            if covers is not None:
                named = [str(c) for c in covers]
                covers = [c for c in named if c not in folded]
                if named and not covers and folded:          # only fee lines: it pays the order's fees, spread over all items
                    covers = None
                else:
                    missing = [c for c in covers if c not in refs]
                    if missing or not covers:
                        raise PurchaseError(f"Payment {n} names items not in the order: {', '.join(missing) or 'none'}")
            ref = _text(p.get("payment_ref") or f"{kind}:{paid_on}:{amount}", f"Payment {n}'s id", 80)
            if ref in seen:
                raise PurchaseError(f"Payment id {ref!r} appears twice (give each payment its own payment_ref)")
            seen.add(ref)
            payments.append({"payment_ref": ref, "kind": kind, "method": method, "amount": amount, "paid_on": paid_on,
                             "card_last4": None if last4 is None else str(last4), "items": covers})
        charged = sum((p["amount"] for p in payments if p["kind"] == "charge"), Decimal(0))
        refunded = sum((p["amount"] for p in payments if p["kind"] == "refund"), Decimal(0))
        if charged > total:
            raise PurchaseError(f"The charges ({charged}) are more than the total ({total})")
        if refunded > charged and charged:
            raise PurchaseError(f"The refunds ({refunded}) are more than the charges ({charged})")
        url = raw.get("url")
        if url is not None and (len(url) > 1000 or not re.match(r"^https?://", url)):
            raise PurchaseError("The link must be an http(s) address, at most 1000 characters")
        aliases = [matching.pattern_of(a) for a in raw.get("payee_aliases") or [] if isinstance(a, str)]
        if any(len(a) < 3 for a in aliases):
            raise PurchaseError("Each payee alias needs at least 3 letters (digits are ignored)")
        header = {"merchant": merchant, "order_ref": order_ref, "ordered_on": ordered_on, "subtotal": subtotal, "tax": tax,
                  "shipping": shipping, "fees": fees, "discount": discount, "total": total, "url": url, "aliases": aliases}
        return header, items, payments

    @staticmethod
    def _fingerprint(header, items, payments):
        body = {"h": {k: str(v) for k, v in header.items() if k != "aliases"}, "i": [{k: str(v) for k, v in i.items()} for i in items],
                "p": [{k: str(v) for k, v in p.items()} for p in payments]}
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()

    def _merchant(self, db, name, aliases, actor):
        """The merchant's payee (created when new) with its name and the given aliases as text aliases; an alias that
        already means another payee stays that payee's."""
        payees = store.Payees(db, actor)
        known = payees.find(name)
        merchant_id = known or payees.ensure(name, "purchases")
        for pattern in sorted({matching.pattern_of(name) if not known else "", *aliases} - {""}):
            try:
                payees.add_alias(merchant_id, "text", pattern, "purchases")
            except store.LedgerError:
                pass
        return merchant_id

    def submit(self, allowed, purchases, actor, evidence=None):
        """Store purchases (each checked on its own: one that fails is reported, the others are kept), then match.
        Returns {"purchases": [result per purchase]}."""
        if not allowed:
            raise PurchaseError("This connection has no books")
        if not 1 <= len(purchases) <= 50:
            raise PurchaseError("Send 1 to 50 purchases at a time")
        results, stored = [], []
        db = self._db()
        try:
            for n, raw in enumerate(purchases, 1):
                try:
                    header, items, payments = self._clean(raw)
                except PurchaseError as error:
                    results.append({"merchant": raw.get("merchant"), "order_ref": raw.get("order_ref"), "outcome": "rejected",
                                    "reason": str(error), "payments": []})
                    continue
                kept = self.evidence.save(raw.get("evidence_text"), raw.get("evidence_screenshot_base64")) if self.evidence else []
                with db:
                    outcome, purchase_id = self._store(db, allowed, header, items, payments, actor, kept)
                results.append({"merchant": header["merchant"], "order_ref": header["order_ref"], "outcome": outcome, "id": purchase_id})
                stored.append(purchase_id)
            with db:
                matched = matching.charge_first(db, actor)
        finally:
            db.close()
        if self.banks is not None and (stored or matched["re_filed"]):
            self.banks.classify()
        status = {p["id"]: p for p in self.status(allowed, ids=[r["id"] for r in results if r.get("id")])}
        for r in results:
            if r.get("id"):
                r.update({"status": status[r["id"]]["status"], "payments": status[r["id"]]["payments"]})
        return {"purchases": results}

    def _store(self, db, allowed, header, items, payments, actor, kept):
        merchant_id = self._merchant(db, header["merchant"], header["aliases"], actor)
        fingerprint = self._fingerprint(header, items, payments)
        row = db.execute("SELECT * FROM purchases WHERE merchant_id = ? AND order_ref = ?", (merchant_id, header["order_ref"])).fetchone()
        moment = store.now()
        log = Ledger(db, actor)
        if row is not None and row["fingerprint"] == fingerprint:
            books = sorted(set(json.loads(row["books"])) | set(allowed))
            if books != sorted(json.loads(row["books"])):     # sent by a connection with more books: it may match there too
                db.execute("UPDATE purchases SET books = ?, updated_at = ? WHERE id = ?", (json.dumps(books), moment, row["id"]))
            return "unchanged", row["id"]
        values = (header["ordered_on"], str(header["subtotal"]), str(header["tax"]), str(header["shipping"]), str(header["fees"]),
                  str(header["discount"]), str(header["total"]), header["url"])
        if row is None:
            purchase_id = store.new_id("pur")
            db.execute("INSERT INTO purchases (id, merchant_id, order_ref, ordered_on, subtotal, tax, shipping, fees, discount, total, url, books, "
                       "evidence, fingerprint, origin, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (purchase_id, merchant_id, header["order_ref"], *values, json.dumps(sorted(allowed)),
                        json.dumps(kept) if kept else None, fingerprint, actor, moment, moment))
            outcome = "stored"
        else:
            purchase_id = row["id"]
            books = sorted(set(json.loads(row["books"])) | set(allowed))
            db.execute("UPDATE purchases SET ordered_on = ?, subtotal = ?, tax = ?, shipping = ?, fees = ?, discount = ?, total = ?, url = ?, books = ?, "
                       "evidence = coalesce(?, evidence), fingerprint = ?, revision = revision + 1, updated_at = ? WHERE id = ?",
                       (*values, json.dumps(books), json.dumps(kept) if kept else None, fingerprint, moment, purchase_id))
            db.execute("DELETE FROM purchase_items WHERE purchase_id = ?", (purchase_id,))
            outcome = "updated"
        for i in items:
            db.execute("INSERT INTO purchase_items (id, purchase_id, position, item_ref, name, quantity, unit_price, amount, category) "
                       "VALUES (?,?,?,?,?,?,?,?,?)", (store.new_id("pit"), purchase_id, i["position"], i["item_ref"], i["name"], i["quantity"],
                                                      i["unit_price"], str(i["amount"]), i["category"]))
        for p in payments:
            old = db.execute("SELECT * FROM purchase_payments WHERE purchase_id = ? AND payment_ref = ?", (purchase_id, p["payment_ref"])).fetchone()
            covers = None if p["items"] is None else json.dumps(p["items"])
            status = "not_banked" if p["method"] in ("gift_card", "points") else "unmatched"
            if old is None:
                db.execute("INSERT INTO purchase_payments (id, purchase_id, payment_ref, kind, paid_on, amount, card_last4, method, items, status) "
                           "VALUES (?,?,?,?,?,?,?,?,?,?)", (store.new_id("pay"), purchase_id, p["payment_ref"], p["kind"], p["paid_on"],
                                                            str(p["amount"]), p["card_last4"], p["method"], covers, status))
                continue
            same_charge = (old["kind"], old["paid_on"], Decimal(old["amount"]), old["card_last4"], old["method"]) == \
                          (p["kind"], p["paid_on"], p["amount"], p["card_last4"], p["method"])
            db.execute("UPDATE purchase_payments SET kind = ?, paid_on = ?, amount = ?, card_last4 = ?, method = ?, items = ? WHERE id = ?",
                       (p["kind"], p["paid_on"], str(p["amount"]), p["card_last4"], p["method"], covers, old["id"]))
            if outcome == "updated" and old["status"] == "matched" and old["entry_id"]:
                self._refile(db, old, log, same_charge)
            elif not same_charge and old["status"] in ("unmatched", "ambiguous"):
                db.execute("UPDATE purchase_payments SET status = ?, reason = NULL WHERE id = ?", (status, old["id"]))
        if payments:                       # the merchant's payments replace the charge expected without them (unless it matched)
            db.execute("DELETE FROM purchase_payments WHERE purchase_id = ? AND payment_ref = ? AND status IN ('unmatched', 'ambiguous')",
                       (purchase_id, matching.EXPECTED))
        else:                              # none sent: one card charge of the total is expected (a changed total updates it)
            db.execute("UPDATE purchase_payments SET amount = ?, paid_on = ? WHERE purchase_id = ? AND payment_ref = ? "
                       "AND status IN ('unmatched', 'ambiguous')", (str(header["total"]), header["ordered_on"], purchase_id, matching.EXPECTED))
            matching.expect_totals(db)
        log.log("purchase", purchase_id, {"merchant": header["merchant"], "order_ref": header["order_ref"], "total": str(header["total"]),
                                          "outcome": outcome})
        first = db.execute("SELECT id FROM purchase_payments WHERE purchase_id = ? LIMIT 1", (purchase_id,)).fetchone()
        if first:
            matching.refresh(db, first[0])
        return outcome, purchase_id

    @staticmethod
    def _refile(db, payment, log, same_charge):
        """A changed order whose charge FinSoft filed from it: void that entry so the feed files the charge again (from the
        new items); the owner's own edits are asked about instead (the payment opens again and is matched anew)."""
        entry = db.execute("SELECT id, origin, status FROM entries WHERE id = ?", (payment["entry_id"],)).fetchone()
        touched = matching._touched(db, payment["entry_id"])
        if entry and entry["status"] == "posted" and entry["origin"] == matching.FEED_ORIGIN and not touched and same_charge:
            db.execute("UPDATE entries SET status = 'void' WHERE id = ?", (entry["id"],))
            log.log("void", entry["id"], {"why": "the order changed", "bank_transaction": payment["bank_transaction_id"]})
            db.execute("UPDATE bank_transactions SET status = 'new', entry_id = NULL, reason = 'the order changed', updated_at = ? WHERE id = ?",
                       (store.now(), payment["bank_transaction_id"]))
            db.execute("UPDATE purchase_payments SET status = 'unmatched', entry_id = NULL, bank_transaction_id = NULL, reason = NULL WHERE id = ?",
                       (payment["id"],))
        else:
            db.execute("UPDATE purchase_payments SET status = 'unmatched', reason = NULL WHERE id = ?", (payment["id"],))

    # ---- reading ---------------------------------------------------------------------------------------
    def status(self, allowed, merchant=None, order_refs=None, since=None, ids=None, limit=200):
        """Submitted purchases visible to these books, newest first, with their items and what became of each payment."""
        db = self._db(readonly=True)
        try:
            where, params = ["1"], []
            if ids is not None:
                if not ids:
                    return []
                where.append(f"pu.id IN ({','.join('?' * len(ids))})")
                params += ids
            if merchant:
                where.append("m.name = ?")
                params.append(merchant)
            if order_refs:
                where.append(f"pu.order_ref IN ({','.join('?' * len(order_refs))})")
                params += list(order_refs)
            if since:
                where.append("pu.ordered_on >= ?")
                params.append(_day(since, "since"))
            out = []
            for pu in db.execute(f"SELECT pu.*, m.name AS merchant FROM purchases pu JOIN payees m ON m.id = pu.merchant_id WHERE {' AND '.join(where)} "
                                 f"ORDER BY pu.ordered_on DESC, pu.created_at DESC LIMIT ?", (*params, limit)):
                if not set(json.loads(pu["books"])) & set(allowed):
                    continue
                payments = []
                for p in db.execute("SELECT pp.*, t.date AS charge_date, t.amount AS charge_amount, b.mask, a.name AS account FROM purchase_payments pp "
                                    "LEFT JOIN bank_transactions t ON t.id = pp.bank_transaction_id LEFT JOIN bank_accounts b ON b.id = t.bank_account_id "
                                    "LEFT JOIN accounts a ON a.id = b.account_id WHERE pp.purchase_id = ? ORDER BY pp.paid_on, pp.rowid", (pu["id"],)):
                    filed = [{"category": r["name"], "amount": r["amount"], "memo": r["memo"]} for r in db.execute(
                        "SELECT a.name, l.amount, l.memo FROM lines l JOIN accounts a ON a.id = l.account_id JOIN entries e ON e.id = l.entry_id "
                        "WHERE l.entry_id = ? AND e.status = 'posted' AND a.type IN ('income', 'expense') ORDER BY l.position", (p["entry_id"],))] \
                        if p["entry_id"] else []
                    charge = None if p["charge_date"] is None else {"date": p["charge_date"], "account": p["account"], "mask": p["mask"]}
                    if charge is None and p["entry_id"] and p["status"] in ("matched", "asked", "kept"):     # an entry in the books only
                        e = db.execute("SELECT e.occurred_on, a.name FROM entries e JOIN lines l ON l.entry_id = e.id JOIN accounts a "
                                       "ON a.id = l.account_id WHERE e.id = ? AND a.is_financial = 1", (p["entry_id"],)).fetchone()
                        charge = e and {"date": e[0], "account": e[1], "mask": None}
                    payments.append({"payment_ref": p["payment_ref"], "kind": p["kind"], "paid_on": p["paid_on"], "amount": p["amount"],
                                     "method": p["method"], "card_last4": p["card_last4"], "status": p["status"], "reason": p["reason"],
                                     "charge": charge,
                                     "filed": filed})
                items = [{"item_ref": i["item_ref"], "name": i["name"], "quantity": i["quantity"], "amount": i["amount"], "category": i["category"]}
                         for i in db.execute("SELECT * FROM purchase_items WHERE purchase_id = ? ORDER BY position", (pu["id"],))]
                out.append({"id": pu["id"], "merchant": pu["merchant"], "order_ref": pu["order_ref"], "ordered_on": pu["ordered_on"],
                            "total": pu["total"], "tax": pu["tax"], "shipping": pu["shipping"], "fees": pu["fees"], "discount": pu["discount"], "url": pu["url"],
                            "status": pu["status"], "revision": pu["revision"], "origin": pu["origin"], "items": items, "payments": payments})
            return out
        finally:
            db.close()

    def unmatched_charges(self, allowed, merchant, since=None, until=None, limit=200):
        """A merchant's card charges and refunds in the allowed books with no submitted payment matched to them."""
        db = self._db(readonly=True)
        try:
            merchant_id = store.Payees(db).find(merchant)
            patterns = (matching.patterns_of(db, merchant_id) if merchant_id else None) or [matching.pattern_of(merchant)]
            entities = {r[0] for b in allowed for r in db.execute("SELECT entity_id FROM book_entities WHERE book_id = ?", (b,))}
            if not entities:
                return []
            taken = {r[0] for r in db.execute("SELECT bank_transaction_id FROM purchase_payments WHERE bank_transaction_id IS NOT NULL")}
            out = []
            sql = ("SELECT t.*, b.mask, a.name AS account, a.entity_id FROM bank_transactions t JOIN bank_accounts b ON b.id = t.bank_account_id "
                   "JOIN accounts a ON a.id = b.account_id WHERE t.status NOT IN ('removed') AND b.ignored = 0 AND t.date >= ? AND t.date <= ? "
                   "ORDER BY t.date DESC")
            for t in db.execute(sql, (_day(since, "since") if since else "0000-00-00", _day(until, "until") if until else "9999-12-31")):
                if t["entity_id"] not in entities or t["id"] in taken or Decimal(t["amount"]) == 0:
                    continue
                text = matching.tx_text(t)
                if not any(p and f" {p} " in text for p in patterns):
                    continue
                amount = Decimal(t["amount"])
                out.append({"date": t["date"], "amount": str(abs(amount).quantize(CENTS)), "kind": "charge" if amount > 0 else "refund",
                            "account": t["account"], "card_last4": t["mask"], "description": t["merchant_name"] or t["name"],
                            "pending": bool(t["pending"]), "status": t["status"]})
                if len(out) >= limit:
                    break
            return out
        finally:
            db.close()

    def answer(self, question_id, answer, actor="owner"):
        db = self._db()
        try:
            with db:
                matching.answer_refile(db, question_id, answer.get("action"), actor)
        finally:
            db.close()
        if self.banks is not None:
            self.banks.classify()
        return {"question": question_id, "action": answer.get("action")}
