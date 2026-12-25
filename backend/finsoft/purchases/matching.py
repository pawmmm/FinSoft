"""Matching a purchase's payments to the bank feed's transactions, and filing a matched charge by its items.

A payment matches a transaction when the transaction's payee or description contains one of the merchant's payee
patterns, the amount is the same to the cent (a charge left the account, a refund came in), the card's last digits
fit (when given: see ``card_fits``), the transaction is dated from ``BEFORE`` days before to ``AFTER`` days after the payment (``EXPECTED_AFTER`` for the
charge expected of an order sent without payments), the
account belongs to one of the books the submitting connection may use, and the pair is the only one: with several
candidates, the closest date wins only when no other is as close.

Either side can come first. The bank feed asks ``plan`` for every transaction it classifies (before its rules); a
purchase submitted later looks for its charges in ``charge_first``: one still waiting or asked is left to the feed
(which now finds the purchase), one the feed filed by a rule is re-filed, one the owner filed is asked about."""

import json
import re
from datetime import date, timedelta
from decimal import Decimal, ROUND_DOWN

from ..ledger.store import Entry, Ledger, Line, new_id, now, text

BEFORE, AFTER = 2, 10
EXPECTED = "expected:total"         # the payment FinSoft expects for an order sent without any: one card charge of its total
EXPECTED_AFTER = 30                 # charged when it ships or is billed, up to a month after the order day
CENTS = Decimal("0.01")
OPEN = ("unmatched", "asked")
ORIGIN = "purchases"
FEED_ORIGIN = "feed:plaid"


def norm(text):
    words = re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).split()
    return " ".join(w for w in words if not any(c.isdigit() for c in w))


def pattern_of(text):
    return norm(text)


def tx_text(t):
    payload = json.loads(t["payload"]) if isinstance(t["payload"], str) else (t["payload"] or {})
    return " " + " ".join(norm(x) for x in (t["merchant_name"], t["name"], payload.get("original_description")) if x) + " "


def patterns_of(db, payee_id):
    """A merchant's (payee's) text aliases: the words its charges carry."""
    return [r[0] for r in db.execute("SELECT pattern FROM payee_aliases WHERE payee_id = ? AND kind = 'text'", (payee_id,))]


def merchants_of(db, t):
    """Ids of the merchants (payees) whose text aliases appear in the transaction's payee or description."""
    text = tx_text(t)
    return {r["payee_id"] for r in db.execute("SELECT payee_id, pattern FROM payee_aliases WHERE kind = 'text'")
            if r["pattern"] and f" {r['pattern']} " in text}


def books_of(db, entity):
    return {r[0] for r in db.execute("SELECT book_id FROM book_entities WHERE entity_id = ?", (entity,))}


def card_numbers(db, bank_account_id):
    """The last digits a connected account is used under: the bank's own, and the other numbers the owner added
    (a virtual card, a reissued card)."""
    row = db.execute("SELECT mask FROM bank_accounts WHERE id = ?", (bank_account_id,)).fetchone()
    own = {row[0]} if row and row[0] else set()
    return own | {r[0] for r in db.execute("SELECT last4 FROM bank_card_numbers WHERE bank_account_id = ?", (bank_account_id,))}


def card_fits(db, last4, bank_account_id):
    """Whether a payment's card digits allow this account: no digits, or one of its numbers, or digits FinSoft knows
    for none of the connected accounts in use (an unknown card number does not rule a charge out; the amount, merchant
    and day still have to single it out). Digits of another connected account rule it out."""
    if not last4 or last4 in card_numbers(db, bank_account_id):
        return True
    known = {r[0] for r in db.execute(
        "SELECT b.mask FROM bank_accounts b WHERE b.account_id IS NOT NULL AND b.ignored = 0 AND b.mask IS NOT NULL AND b.id != coalesce(?, '') "
        "UNION SELECT c.last4 FROM bank_card_numbers c JOIN bank_accounts b ON b.id = c.bank_account_id "
        "WHERE b.account_id IS NOT NULL AND b.ignored = 0 AND b.id != coalesce(?, '')", (bank_account_id, bank_account_id))}
    return last4 not in known


def after(p):
    return EXPECTED_AFTER if p["payment_ref"] == EXPECTED else AFTER


def expect_totals(db):
    """Orders stored without payments: expect one card charge of the order total from the order day (the agent sends
    what the merchant shows; FinSoft matches). Returns how many it added."""
    added = 0
    for pu in db.execute("SELECT id, ordered_on, total FROM purchases pu WHERE CAST(total AS REAL) > 0 "
                         "AND NOT EXISTS (SELECT 1 FROM purchase_payments pp WHERE pp.purchase_id = pu.id)").fetchall():
        db.execute("INSERT INTO purchase_payments (id, purchase_id, payment_ref, kind, paid_on, amount, method, status) "
                   "VALUES (?,?,?,?,?,?,?,?)", (new_id("pay"), pu["id"], EXPECTED, "charge", pu["ordered_on"], pu["total"], "card", "unmatched"))
        refresh(db, db.execute("SELECT id FROM purchase_payments WHERE purchase_id = ?", (pu["id"],)).fetchone()[0])
        added += 1
    return added


def card_elsewhere(db, last4, books):
    """The connected account of another book whose number these card digits are (and no account of these books has
    them): {"account", "mask"}, or None."""
    if not last4:
        return None
    found = db.execute(
        "SELECT a.name AS account, b.mask, a.entity_id FROM bank_accounts b JOIN accounts a ON a.id = b.account_id "
        "LEFT JOIN bank_card_numbers c ON c.bank_account_id = b.id AND c.last4 = ? "
        "WHERE b.ignored = 0 AND (b.mask = ? OR c.last4 IS NOT NULL)", (last4, last4)).fetchall()
    mine = [f for f in found if books_of(db, f["entity_id"]) & set(books)]
    other = [f for f in found if not books_of(db, f["entity_id"]) & set(books)]
    return None if mine or not other else {"account": other[0]["account"], "mask": other[0]["mask"]}


def _days(a, b):
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def _pick(pairs):
    """[(distance, thing)] → the one closest thing, unless another is as close; (thing or None, ambiguous)."""
    if not pairs:
        return None, False
    pairs.sort(key=lambda p: p[0])
    if len(pairs) > 1 and pairs[1][0] == pairs[0][0]:
        return None, True
    return pairs[0][1], False


def payment_for(db, t, entity):
    """The open payment this transaction pays (or refunds); None when none or several fit."""
    amount = Decimal(t["amount"])
    if amount == 0 or not db.execute("SELECT 1 FROM purchase_payments LIMIT 1").fetchone():
        return None
    merchants = merchants_of(db, t)
    if not merchants:
        return None
    books = books_of(db, entity)
    kind = "charge" if amount > 0 else "refund"
    marks = ",".join("?" * len(merchants))
    pairs = []
    for p in db.execute(f"SELECT pp.*, pu.books, pu.merchant_id FROM purchase_payments pp JOIN purchases pu ON pu.id = pp.purchase_id "
                        f"WHERE pp.status IN ('unmatched', 'asked') AND pp.kind = ? AND pp.method IN ('card', 'other') "
                        f"AND pu.merchant_id IN ({marks}) AND (pp.bank_transaction_id IS NULL OR pp.bank_transaction_id = ?)",
                        (kind, *merchants, t["id"])):
        if Decimal(p["amount"]) != abs(amount) or not card_fits(db, p["card_last4"], t["bank_account_id"]):
            continue
        if not set(json.loads(p["books"])) & books:
            continue
        gap = _days(p["paid_on"], t["date"])
        if -BEFORE <= gap <= after(p):
            pairs.append((abs(gap), dict(p)))
    return _pick(pairs)[0]


def transaction_for(db, p, merchant_id, books):
    """(the bank transaction a payment was paid with, ambiguous): mapped accounts of the allowed books only."""
    kind_sign = 1 if p["kind"] == "charge" else -1
    start = (date.fromisoformat(p["paid_on"]) - timedelta(days=BEFORE)).isoformat()
    end = (date.fromisoformat(p["paid_on"]) + timedelta(days=after(p))).isoformat()
    taken = {r[0] for r in db.execute("SELECT bank_transaction_id FROM purchase_payments WHERE bank_transaction_id IS NOT NULL AND id != ?",
                                      (p["id"],))}
    pairs = []
    for t in db.execute("SELECT t.*, b.mask, b.account_id, a.entity_id FROM bank_transactions t JOIN bank_accounts b ON b.id = t.bank_account_id "
                        "JOIN accounts a ON a.id = b.account_id WHERE t.date BETWEEN ? AND ? AND t.pending = 0 AND t.status NOT IN ('removed') "
                        "AND b.ignored = 0", (start, end)):
        if t["id"] in taken or Decimal(t["amount"]) * kind_sign != Decimal(p["amount"]):
            continue
        if not card_fits(db, p["card_last4"], t["bank_account_id"]):
            continue
        if not books_of(db, t["entity_id"]) & set(books) or merchant_id not in merchants_of(db, t):
            continue
        pairs.append((abs(_days(p["paid_on"], t["date"])), dict(t)))
    return _pick(pairs)


# ---- filing a charge by its items ------------------------------------------------------------------------
def allocate(total, weights):
    """Split ``total`` (cents exact) in proportion to ``weights``; the rounding remainder goes to the largest."""
    whole = sum(weights, Decimal(0))
    if whole <= 0:
        return None
    shares = [(total * w / whole).quantize(CENTS, rounding=ROUND_DOWN) for w in weights]
    rest = total - sum(shares, Decimal(0))
    if rest:
        largest = max(range(len(weights)), key=lambda i: weights[i])
        shares[largest] += rest
    return shares


def categories_of(accounts, entity):
    """The owner's income and expense categories: id → (name, path)."""
    cats = {a["id"]: a for a in accounts.values() if a["entity_id"] == entity and a["type"] in ("income", "expense")}
    return {i: (a["name"], f"{cats[a['parent_id']]['name']}:{a['name']}" if a.get("parent_id") in cats else a["name"]) for i, a in cats.items()}


def resolve(category, categories):
    """A category id given or named (its name, or Parent:Child) among the owner's categories; None if unknown or
    ambiguous."""
    if not category:
        return None
    if category in categories:
        return category
    wanted = category.strip().lower().replace(" : ", ":")
    found = [i for i, (name, path) in categories.items() if path.lower() == wanted]
    if len(found) != 1:
        found = [i for i, (name, path) in categories.items() if name.lower() == wanted]
    return found[0] if len(found) == 1 else None


def items_of(db, p):
    refs = json.loads(p["items"]) if p["items"] else None
    rows = [dict(r) for r in db.execute("SELECT * FROM purchase_items WHERE purchase_id = ? ORDER BY position", (p["purchase_id"],))]
    return [r for r in rows if refs is None or r["item_ref"] in refs]


def split_of(items, shares, categories):
    """The payment's share of each item, grouped by category: [{category_id (None if unknown), amount, memo}], largest first."""
    groups = {}
    for item, share in zip(items, shares):
        key = resolve(item["category"], categories)
        group = groups.setdefault(key if key else f"?{item['category'] or ''}", {"category_id": key, "amount": Decimal(0), "names": []})
        group["amount"] += share
        group["names"].append(item["name"] if Decimal(item["quantity"]) == 1 else f"{item['name']} ×{item['quantity'].rstrip('0').rstrip('.')}")
    return [{"category_id": g["category_id"], "amount": str(g["amount"]), "memo": "; ".join(g["names"])[:200]}
            for g in sorted(groups.values(), key=lambda g: -g["amount"]) if g["amount"] != 0]


def _owner_categories(db, entity):
    rows = {r["id"]: dict(r) for r in db.execute(
        "SELECT id, name, type, parent_id, entity_id FROM accounts WHERE entity_id = ? AND type IN ('income', 'expense')", (entity,))}
    return categories_of(rows, entity)


def proposal(db, p, entity):
    """How the payment would be filed by its items in the paying owner's books: [{category_id, category, amount, memo}]
    (category None when the item's category is unknown there); None when its items cannot be told apart."""
    items = items_of(db, p)
    shares = allocate(Decimal(p["amount"]), [Decimal(i["amount"]) for i in items]) if items else None
    if shares is None:
        return None
    categories = _owner_categories(db, entity)
    return [{**s, "category": categories[s["category_id"]][1] if s["category_id"] else None} for s in split_of(items, shares, categories)]


def current_filing(db, entry_id):
    """An entry's categories: {account_id: amount} (income and expense lines)."""
    out = {}
    for account, amount in db.execute("SELECT l.account_id, l.amount FROM lines l JOIN accounts a ON a.id = l.account_id "
                                      "WHERE l.entry_id = ? AND a.type IN ('income', 'expense')", (entry_id,)):
        out[account] = out.get(account, Decimal(0)) + Decimal(amount)
    return out


def entry_entity(db, entry_id):
    """The owner of the account an entry's money moved on (its financial line)."""
    row = db.execute("SELECT a.entity_id FROM lines l JOIN accounts a ON a.id = l.account_id WHERE l.entry_id = ? AND a.is_financial = 1 "
                     "LIMIT 1", (entry_id,)).fetchone()
    return row[0] if row else None


def same_filing(db, p, t, entry_id):
    """Whether the entry already files the payment as its items would (the same categories and amounts)."""
    entity = entry_entity(db, entry_id)
    split = proposal(db, p, entity) if entity else None
    if not split or not all(s["category_id"] for s in split):
        return False
    sign = 1 if p["kind"] == "charge" else -1
    wanted = {}
    for s in split:
        wanted[s["category_id"]] = wanted.get(s["category_id"], Decimal(0)) + sign * Decimal(s["amount"])
    have = {k: v for k, v in current_filing(db, entry_id).items() if v != 0}
    return have == wanted


def refile_view(db, payment_id):
    """What the owner sees on a purchase_refile question: the order's tax, shipping, fees and discount, its items with their
    categories by name, and how filing by its items would come out."""
    p = db.execute("SELECT pp.*, pu.tax, pu.shipping, pu.fees, pu.discount, pu.total FROM purchase_payments pp JOIN purchases pu ON pu.id = pp.purchase_id "
                   "WHERE pp.id = ?", (payment_id,)).fetchone()
    if p is None or not (p["bank_transaction_id"] or p["entry_id"]):
        return None
    entity = [entry_entity(db, p["entry_id"])] if p["entry_id"] else db.execute(
        "SELECT a.entity_id FROM bank_transactions t JOIN bank_accounts b ON b.id = t.bank_account_id "
        "JOIN accounts a ON a.id = b.account_id WHERE t.id = ?", (p["bank_transaction_id"],)).fetchone()
    if entity is None or entity[0] is None:
        return None
    categories = _owner_categories(db, entity[0])
    items = [{"name": i["name"], "amount": i["amount"], "quantity": i["quantity"],
              "category": categories[c][1] if (c := resolve(i["category"], categories)) else None, "category_given": i["category"]}
             for i in items_of(db, p)]
    split = proposal(db, p, entity[0])
    return {"tax": p["tax"], "shipping": p["shipping"], "fees": p["fees"], "discount": p["discount"], "total": p["total"], "items": items,
            "proposed": [{"category": s["category"], "amount": s["amount"]} for s in split] if split else None}


def plan(db, ctx, t):
    """A posting plan for a transaction that pays a submitted purchase: one line per item category (item names as the
    memo), sure when every item's category is known. None when no purchase fits."""
    bank = ctx["bank"][t["bank_account_id"]]
    account = ctx["accounts"][bank["account_id"]]
    p = payment_for(db, t, account["entity_id"])
    if p is None:
        return None
    purchase = db.execute("SELECT pu.order_ref, pu.url, m.name AS merchant FROM purchases pu JOIN payees m ON m.id = pu.merchant_id "
                          "WHERE pu.id = ?", (p["purchase_id"],)).fetchone()
    items = items_of(db, p)
    shares = allocate(Decimal(p["amount"]), [Decimal(i["amount"]) for i in items]) if items else None
    label = f"{purchase['merchant']} order {purchase['order_ref']}"
    base = {"action": "payment" if p["kind"] == "charge" else "refund", "payee": purchase["merchant"], "memo": label,
            "why": f"{label} ({len(items)} item{'s' if len(items) != 1 else ''})", "purchase_payment": p["id"], "refile": bool(p["refile"])}
    if shares is None:
        return {**base, "sure": False, "why": f"{label}: its items cannot be told apart for this payment"}
    splits = split_of(items, shares, categories_of(ctx["accounts"], account["entity_id"]))
    sure = all(s["category_id"] for s in splits)
    if len(splits) == 1 and not sure:            # one unknown category: the question asks for it (no split to fill in)
        return {**base, "category_id": None, "sure": False}
    return {**base, "splits": splits, "sure": sure}


def link(db, plan_, t, entry_id=None, asked=False):
    """Record what became of a payment the feed matched: posted (its entry) or asked."""
    db.execute("UPDATE purchase_payments SET status = ?, bank_transaction_id = ?, entry_id = ?, matched_at = ?, reason = ? WHERE id = ?",
               ("asked" if asked else "matched", t["id"], entry_id, now(),
                "waiting for your answer on Questions" if asked else None, plan_["purchase_payment"]))
    refresh(db, plan_["purchase_payment"])


def refresh(db, payment_id):
    """A purchase's status from its payments."""
    row = db.execute("SELECT purchase_id FROM purchase_payments WHERE id = ?", (payment_id,)).fetchone()
    if row is None:
        return
    banked = [r[0] for r in db.execute("SELECT status FROM purchase_payments WHERE purchase_id = ? AND method IN ('card', 'other')", (row[0],))]
    done = [s for s in banked if s in ("matched", "kept", "elsewhere")]
    status = "matched" if banked and len(done) == len(banked) else "partly_matched" if done else "open"
    db.execute("UPDATE purchases SET status = ? WHERE id = ?", (status, row[0]))


def settle(db):
    """Payments asked about on a bank question: matched once the owner answered (its entry), kept if ignored. A refile
    question whose charge is already filed as the order's items is closed (nothing to change)."""
    for q in db.execute("SELECT q.id AS question_id, pp.* FROM questions q JOIN purchase_payments pp ON pp.id = q.external_id "
                        "JOIN bank_transactions t ON t.id = pp.bank_transaction_id JOIN entries e ON e.id = pp.entry_id "
                        "WHERE q.origin = 'purchases' AND q.kind = 'purchase_refile' AND q.status = 'open' AND e.status = 'posted'").fetchall():
        t = db.execute("SELECT * FROM bank_transactions WHERE id = ?", (q["bank_transaction_id"],)).fetchone()
        if same_filing(db, q, t, q["entry_id"]):
            db.execute("UPDATE questions SET status = 'dismissed', answer = ?, answered_at = ? WHERE id = ?",
                       (json.dumps({"action": "withdrawn", "why": "already filed as the order's items"}), now(), q["question_id"]))
            _link_kept_filing(db, q["id"], t, q["entry_id"])
    for p in db.execute("SELECT pp.id, t.status, t.entry_id FROM purchase_payments pp JOIN bank_transactions t ON t.id = pp.bank_transaction_id "
                        "WHERE pp.status = 'asked' AND t.status IN ('posted', 'covered', 'ignored') AND NOT EXISTS (SELECT 1 FROM questions q "
                        "WHERE q.origin = 'purchases' AND q.external_id = pp.id AND q.status = 'open')").fetchall():
        if p["status"] == "ignored":
            db.execute("UPDATE purchase_payments SET status = 'kept', reason = 'the charge was ignored', entry_id = NULL WHERE id = ?", (p["id"],))
        else:
            db.execute("UPDATE purchase_payments SET status = 'matched', reason = NULL, entry_id = ?, matched_at = coalesce(matched_at, ?) "
                       "WHERE id = ?", (p["entry_id"], now(), p["id"]))
        refresh(db, p["id"])


def _touched(db, entry_id):
    """Whether the owner edited an entry in the register (its category or text)."""
    return db.execute("SELECT 1 FROM audit_log WHERE subject = ? AND action IN ('change_counter', 'edit_text') LIMIT 1", (entry_id,)).fetchone()


def charge_first(db, actor):
    """Open payments whose charge is already in the feed: re-file what a rule filed, ask about what the owner filed,
    leave waiting or asked transactions to the feed. Returns {re_filed, asked, ambiguous, kept}."""
    expect_totals(db)
    db.execute("UPDATE purchase_payments SET status = 'unmatched', reason = NULL, bank_transaction_id = NULL, entry_id = NULL "
               "WHERE refile = 1 AND status = 'kept' AND bank_transaction_id IN (SELECT id FROM bank_transactions "
               "WHERE entry_id IS NULL AND status IN ('new', 'before_start'))")      # released charges never left unposted
    _resolve_catch_all(db, actor)
    out = {"re_filed": 0, "asked": 0, "ambiguous": 0, "kept": 0}
    rows = db.execute("SELECT pp.*, pu.books, pu.merchant_id, pu.order_ref, m.name AS merchant FROM purchase_payments pp "
                      "JOIN purchases pu ON pu.id = pp.purchase_id JOIN payees m ON m.id = pu.merchant_id "
                      "WHERE pp.status IN ('unmatched', 'ambiguous', 'elsewhere') AND pp.method IN ('card', 'other')").fetchall()
    log = Ledger(db, actor)
    for p in rows:
        elsewhere = card_elsewhere(db, p["card_last4"], json.loads(p["books"]))
        if elsewhere:                            # paid with another book's card: that book's charge, not matched here
            if p["status"] != "elsewhere":
                db.execute("UPDATE purchase_payments SET status = 'elsewhere', reason = ? WHERE id = ?",
                           (f"paid with {elsewhere['account']} ••{elsewhere['mask']}, a card of another book", p["id"]))
                refresh(db, p["id"])
            continue
        if p["status"] == "elsewhere":           # the card is in its books now (or no longer known): match again
            db.execute("UPDATE purchase_payments SET status = 'unmatched', reason = NULL WHERE id = ?", (p["id"],))
            refresh(db, p["id"])
        t, ambiguous = transaction_for(db, dict(p), p["merchant_id"], json.loads(p["books"]))
        if ambiguous:
            db.execute("UPDATE purchase_payments SET status = 'ambiguous', reason = ? WHERE id = ?",
                       ("several card transactions fit; answer them on Questions or add the card's last digits", p["id"]))
            out["ambiguous"] += 1
            continue
        if p["status"] == "ambiguous":           # one transaction fits now (or none): the feed may take it again
            db.execute("UPDATE purchase_payments SET status = 'unmatched', reason = NULL WHERE id = ?", (p["id"],))
        if t is None:
            e, several = entry_for(db, dict(p), p["merchant_id"], json.loads(p["books"]))
            if several:
                db.execute("UPDATE purchase_payments SET status = 'ambiguous', reason = ? WHERE id = ?",
                           ("several entries in the books fit; file them in the register", p["id"]))
                out["ambiguous"] += 1
            elif e is not None:
                _books_entry(db, p, e, actor, out)
            continue
        entry = db.execute("SELECT id, origin, status FROM entries WHERE id = ?", (t["entry_id"],)).fetchone() if t["entry_id"] else None
        if t["status"] == "posted" and entry and entry["status"] == "posted" and entry["origin"] == FEED_ORIGIN \
                and not t["matched_id"] and not _touched(db, entry["id"]):
            db.execute("UPDATE entries SET status = 'void' WHERE id = ?", (entry["id"],))
            log.log("void", entry["id"], {"why": f"re-filed by {p['merchant']} order {p['order_ref']}", "bank_transaction": t["id"]})
            db.execute("UPDATE bank_transactions SET status = 'new', entry_id = NULL, reason = ?, updated_at = ? WHERE id = ?",
                       (f"re-filed by {p['merchant']} order {p['order_ref']}", now(), t["id"]))
            out["re_filed"] += 1
        elif t["status"] in ("posted", "covered") and entry and entry["status"] == "posted" and not t["matched_id"]:
            if same_filing(db, p, t, entry["id"]):          # filing by its items changes nothing: link it, nothing to ask
                _link_kept_filing(db, p["id"], t, entry["id"])
                out["kept"] += 1
                continue
            _ask_refile(db, dict(p), t, entry)
            if catch_all_filing(db, entry["id"]) and not _in_filed_year(db, entry["id"]):   # nobody chose it: re-file
                qid = db.execute("SELECT id FROM questions WHERE origin = ? AND external_id = ? AND status = 'open'",
                                 (ORIGIN, p["id"])).fetchone()
                if qid:
                    answer_refile(db, qid[0], "accept", actor, why="filed only to a catch-all category")
                    out["re_filed"] += 1
                    continue
            out["asked"] += 1
        elif p["refile"] and not entry and t["status"] in ("new", "before_start"):
            pass                                  # released to be filed again by this order: the feed posts it
        elif t["status"] in ("before_start", "ignored") or (t["status"] in ("posted", "covered") and not entry):
            why = {"before_start": "the charge is before the account's feed start or in a filed year: not changed",
                   "ignored": "the charge is ignored in the books"}.get(t["status"], "the charge is a transfer or has no entry: not changed")
            db.execute("UPDATE purchase_payments SET status = 'kept', reason = ?, bank_transaction_id = ?, entry_id = ? WHERE id = ?",
                       (why, t["id"], t["entry_id"], p["id"]))
            refresh(db, p["id"])
            out["kept"] += 1
        # new, waiting, pending, question, unmapped: the feed files it when it classifies (it finds this purchase)
    return out


def catch_all_filing(db, entry_id):
    """Whether an entry's categories are all catch-alls (e.g. Misc): nobody chose them, an order's items may replace them."""
    flags = [r[0] for r in db.execute("SELECT a.catch_all FROM lines l JOIN accounts a ON a.id = l.account_id "
                                      "WHERE l.entry_id = ? AND a.type IN ('income', 'expense')", (entry_id,))]
    return bool(flags) and all(flags)


def _in_filed_year(db, entry_id):
    row = db.execute("SELECT e.occurred_on, a.entity_id FROM entries e JOIN lines l ON l.entry_id = e.id JOIN accounts a ON a.id = l.account_id "
                     "WHERE e.id = ? LIMIT 1", (entry_id,)).fetchone()
    closed = row and Ledger(db).closed_through(row["entity_id"])
    return bool(closed and row["occurred_on"] <= closed)


def _resolve_catch_all(db, actor):
    """Open refile questions about a charge filed only to catch-all categories: re-filed by the order, nothing to ask."""
    for q in db.execute("SELECT q.id, pp.entry_id FROM questions q JOIN purchase_payments pp ON pp.id = q.external_id "
                        "JOIN entries e ON e.id = pp.entry_id WHERE q.origin = 'purchases' AND q.kind = 'purchase_refile' "
                        "AND q.status = 'open' AND e.status = 'posted'").fetchall():
        if catch_all_filing(db, q["entry_id"]) and not _in_filed_year(db, q["entry_id"]):
            answer_refile(db, q["id"], "accept", actor, why="filed only to a catch-all category")


def _payment(db, payment_id):
    return db.execute("SELECT pp.*, pu.books, pu.merchant_id, pu.order_ref, m.name AS merchant FROM purchase_payments pp "
                      "JOIN purchases pu ON pu.id = pp.purchase_id JOIN payees m ON m.id = pu.merchant_id WHERE pp.id = ?",
                      (payment_id,)).fetchone()


def entry_for(db, p, merchant_id, books):
    """(the entry in the books a payment was paid with, ambiguous) when the bank feed has no transaction for it — a charge
    from before a card's feed start (imported history) or entered by hand: a posted entry on one of the allowed books' accounts,
    with no bank feed transaction, from the merchant (its payee or memo), the same amount, in the day window, not linked
    to another payment, a plain charge (one account line, the rest categories)."""
    patterns = patterns_of(db, merchant_id)
    want = text(Decimal(p["amount"]) * (-1 if p["kind"] == "charge" else 1))
    start = (date.fromisoformat(p["paid_on"]) - timedelta(days=BEFORE)).isoformat()
    end = (date.fromisoformat(p["paid_on"]) + timedelta(days=after(p))).isoformat()
    pairs = []
    for e in db.execute(
            "SELECT e.id, e.occurred_on, e.payee, e.memo, l.account_id, a.entity_id FROM entries e JOIN lines l ON l.entry_id = e.id "
            "JOIN accounts a ON a.id = l.account_id WHERE e.status = 'posted' AND a.is_financial = 1 AND l.amount = ? "
            "AND e.occurred_on BETWEEN ? AND ? AND NOT EXISTS (SELECT 1 FROM bank_transactions t WHERE t.entry_id = e.id) "
            "AND NOT EXISTS (SELECT 1 FROM purchase_payments pp WHERE pp.entry_id = e.id AND pp.id != ?)",
            (want, start, end, p["id"])).fetchall():
        if not books_of(db, e["entity_id"]) & set(books):
            continue
        said = " " + " ".join(norm(x) for x in (e["payee"], e["memo"]) if x) + " "
        if not any(pt and f" {pt} " in said for pt in patterns):
            continue
        shape = db.execute("SELECT sum(a.is_financial), sum(a.type IN ('income', 'expense')), count(*), "
                           "sum(coalesce(l.asset_id, 'USD') != 'USD') FROM lines l JOIN accounts a ON a.id = l.account_id "
                           "WHERE l.entry_id = ?", (e["id"],)).fetchone()
        if shape[0] != 1 or shape[1] != shape[2] - 1 or shape[3]:
            continue
        bank = db.execute("SELECT id FROM bank_accounts WHERE account_id = ?", (e["account_id"],)).fetchone()
        if not card_fits(db, p["card_last4"], bank[0] if bank else None):
            continue
        pairs.append((abs(_days(p["paid_on"], e["occurred_on"])), dict(e)))
    return _pick(pairs)


def refile_entry(db, p, entry_id, actor, why):
    """Replace an entry in the books (no bank feed transaction behind it) with one filed by the payment's items: the same
    account line, day and amount, the categories split as the order's items."""
    old = db.execute("SELECT * FROM entries WHERE id = ? AND status = 'posted'", (entry_id,)).fetchone()
    if old is None:
        raise ValueError("That entry is no longer in the books")
    money = db.execute("SELECT l.* FROM lines l JOIN accounts a ON a.id = l.account_id WHERE l.entry_id = ? AND a.is_financial = 1",
                       (entry_id,)).fetchone()
    entity = entry_entity(db, entry_id)
    split = proposal(db, p, entity)
    if not split or not all(s["category_id"] for s in split):
        raise ValueError("An item's category is not one of this owner's: change it in the order, or file the charge in the register")
    sign = 1 if p["kind"] == "charge" else -1
    label = f"{p['merchant']} order {p['order_ref']}"
    lines = [Line(money["account_id"], money["amount"], money["asset_id"], money["quantity"], money["role"], money["memo"],
                  cleared=money["cleared"])]
    lines += [Line(s["category_id"], sign * Decimal(s["amount"]), role="counter", memo=s["memo"]) for s in split]
    ledger = Ledger(db, actor)
    db.execute("UPDATE entries SET status = 'void' WHERE id = ?", (entry_id,))
    ledger.log("void", entry_id, {"why": f"re-filed by {label} ({why})", "entry": entry_id})
    new = ledger.post(Entry(old["occurred_on"], old["kind"], ORIGIN, lines, payee=p["merchant"], payee_id=p["merchant_id"], memo=label, note=old["note"], description=old["description"],
                            external_id=f"{p['id']}:{entry_id}"))
    db.execute("UPDATE purchase_payments SET status = 'matched', entry_id = ?, bank_transaction_id = NULL, matched_at = ?, "
               "reason = 'filed by its items in the books (no bank feed transaction)' WHERE id = ?", (new, now(), p["id"]))
    refresh(db, p["id"])
    return new


def _books_entry(db, p, e, actor, out):
    """A payment whose charge is an entry in the books only: kept in a filed year, linked when it is already filed as the
    items, re-filed when only catch-alls were chosen, else asked."""
    if _in_filed_year(db, e["id"]):
        db.execute("UPDATE purchase_payments SET status = 'kept', reason = 'in a filed year: not changed', entry_id = ? WHERE id = ?",
                   (e["id"], p["id"]))
        refresh(db, p["id"])
        out["kept"] += 1
    elif same_filing(db, p, None, e["id"]):
        _link_kept_filing(db, p["id"], None, e["id"])
        out["kept"] += 1
    elif catch_all_filing(db, e["id"]) and all(s["category_id"] for s in (proposal(db, p, e["entity_id"]) or [{"category_id": None}])):
        refile_entry(db, p, e["id"], actor, "filed only to a catch-all category")
        out["re_filed"] += 1
    else:
        _ask_refile(db, dict(p), None, {"id": e["id"]}, day=e["occurred_on"], account=e["account_id"])
        out["asked"] += 1


def _link_kept_filing(db, payment_id, t, entry_id):
    db.execute("UPDATE purchase_payments SET status = 'matched', bank_transaction_id = ?, entry_id = ?, matched_at = ?, "
               "reason = 'already filed as its items' WHERE id = ?", (t["id"] if t is not None else None, entry_id, now(), payment_id))
    refresh(db, payment_id)


def _ask_refile(db, p, t, entry, day=None, account=None):
    items = items_of(db, p)
    current = [{"account": r["name"], "amount": r["amount"]} for r in db.execute(
        "SELECT a.name, l.amount FROM lines l JOIN accounts a ON a.id = l.account_id WHERE l.entry_id = ? AND a.type IN ('income', 'expense') "
        "ORDER BY l.position", (entry["id"],))]
    if t is not None:
        account = db.execute("SELECT account_id FROM bank_accounts WHERE id = ?", (t["bank_account_id"],)).fetchone()[0]
        day = t["date"]
    payload = {"tx": {"network": None, "tx_hash": None, "movements": []}, "options": ["accept", "reject"],
               "purchase": {"payment": p["id"], "merchant": p["merchant"], "order_ref": p["order_ref"], "amount": p["amount"],
                            "kind": p["kind"], "date": day, "bank_transaction": t["id"] if t is not None else None, "entry_id": entry["id"],
                            "items": [{"name": i["name"], "amount": i["amount"], "category": i["category"]} for i in items],
                            "current": current}}
    db.execute("INSERT OR IGNORE INTO questions (id, kind, status, account_id, occurred_at, summary, payload, origin, external_id, created_at) "
               "VALUES (?,?,?,?,?,?,?,?,?,?)",
               (new_id("q"), "purchase_refile", "open", account, day + "T12:00:00Z",
                f"{p['merchant']} order {p['order_ref']}: file the ${p['amount']} {'charge' if p['kind'] == 'charge' else 'refund'} by its items?",
                json.dumps(payload), ORIGIN, p["id"], now()))
    db.execute("UPDATE purchase_payments SET status = 'asked', bank_transaction_id = ?, entry_id = ?, reason = ? WHERE id = ?",
               (t["id"] if t is not None else None, entry["id"], "you filed this charge yourself: asked whether to use the order's split", p["id"]))


def answer_refile(db, question_id, action, actor, why=None):
    """``accept``: void the owner's entry and let the feed file the charge by the order's items; ``reject``: keep it."""
    row = db.execute("SELECT * FROM questions WHERE id = ? AND origin = ?", (question_id, ORIGIN)).fetchone()
    if row is None:
        raise KeyError(question_id)
    if row["status"] != "open":
        raise ValueError("This question was already answered")
    if action not in ("accept", "reject"):
        raise ValueError("Answer with accept (use the order's split) or reject (keep yours)")
    info = json.loads(row["payload"])["purchase"]
    if action == "accept" and not info.get("bank_transaction"):          # in the books only: re-filed here, at once
        payment = _payment(db, info["payment"])
        refile_entry(db, payment, info["entry_id"], actor, why or "the owner chose it")
    elif action == "accept":
        db.execute("UPDATE entries SET status = 'void' WHERE id = ? AND status = 'posted'", (info["entry_id"],))
        Ledger(db, actor).log("void", info["entry_id"], {"why": f"re-filed by {info['merchant']} order {info['order_ref']} ({why or 'the owner chose it'})",
                                                         "bank_transaction": info["bank_transaction"]})
        db.execute("UPDATE bank_transactions SET status = 'new', entry_id = NULL, reason = ?, updated_at = ? WHERE id = ?",
                   (f"re-filed by {info['merchant']} order {info['order_ref']}", now(), info["bank_transaction"]))
        db.execute("UPDATE purchase_payments SET status = 'unmatched', refile = 1, reason = NULL, entry_id = NULL, bank_transaction_id = NULL "
                   "WHERE id = ?", (info["payment"],))
    else:
        db.execute("UPDATE purchase_payments SET status = 'kept', reason = 'you kept your own filing' WHERE id = ?", (info["payment"],))
        refresh(db, info["payment"])
    db.execute("UPDATE questions SET status = 'answered', answer = ?, answered_at = ? WHERE id = ?",
               (json.dumps({"action": action, **({"why": why} if why else {})}), now(), question_id))
    Ledger(db, actor).log("answer", question_id, {"action": action})
