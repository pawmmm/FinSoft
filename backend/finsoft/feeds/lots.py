"""Lot identification for disposals and transfers (IRS rules, wallet by wallet).

Methods: ``lowest_gain`` (highest cost per unit first — the standing rule for self-custody wallets),
``fifo`` (first in, first out — required at a broker unless an identification was given to the broker),
``hifo``, ``lifo``, and ``specific`` (lots and quantities named by the owner).
"""

from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_EVEN

from ..ledger.store import exact, new_id, now, text

METHODS = ("lowest_gain", "fifo", "hifo", "lifo", "specific")
LABELS = {"lowest_gain": "lowest gain (standing rule, self-custody)", "fifo": "first in, first out",
          "hifo": "highest cost first", "lifo": "last in, first out", "specific": "specific lots chosen by the owner"}
Q = Decimal("0.000000000001")


def money(value):
    return value.quantize(Q, rounding=ROUND_HALF_EVEN)


def term(acquired_on, disposed_on):
    """Long term when held more than one year."""
    a, d = date.fromisoformat(acquired_on[:10]), date.fromisoformat(disposed_on[:10])
    try:
        anniversary = a.replace(year=a.year + 1)
    except ValueError:                       # 29 February
        anniversary = a + timedelta(days=365)
    return "long" if d > anniversary else "short"


def standing_method(db, account_id):
    """The account's standing method: FIFO at a broker, else the lot-method rule (default lowest gain)."""
    custody = db.execute("SELECT custody FROM accounts WHERE id = ?", (account_id,)).fetchone()[0]
    import json
    row = db.execute("SELECT params FROM rules WHERE kind = 'lot_method' ORDER BY effective_from DESC LIMIT 1").fetchone()
    params = json.loads(row[0]) if row else {}
    if custody == "broker":
        return params.get("broker", "fifo")
    return params.get("self_custody", "lowest_gain")


def open_lots(db, account_id, asset_id, day):
    rows = db.execute("""SELECT id, acquired_on, quantity, cost, created_at FROM lots
                         WHERE account_id = ? AND asset_id = ? AND CAST(quantity AS REAL) > 0 AND acquired_on <= ?""",
                      (account_id, asset_id, day[:10] + "T99")).fetchall()
    return [dict(r, quantity=Decimal(r["quantity"]), cost=None if r["cost"] is None else Decimal(r["cost"])) for r in rows]


def order(lots, method):
    unit = lambda l: (l["cost"] / l["quantity"]) if l["cost"] is not None else None
    if method == "fifo":
        return sorted(lots, key=lambda l: (l["acquired_on"], l["created_at"], l["id"]))
    if method == "lifo":
        return sorted(lots, key=lambda l: (l["acquired_on"], l["created_at"], l["id"]), reverse=True)
    # lowest gain / highest cost: known costs from highest unit cost; unknown basis last; ties oldest first
    return sorted(lots, key=lambda l: (unit(l) is None, -(unit(l) or 0), l["acquired_on"], l["id"]))


@exact
def relieve(db, account_id, asset_id, quantity, day, method, specific=None):
    """Take ``quantity`` out of the account's lots. Returns the picks: dicts with lot_id (None for a shortfall
    no lot covers), quantity, cost (None = unknown), acquired_on. Lots are reduced in place."""
    quantity = Decimal(quantity)
    lots = open_lots(db, account_id, asset_id, day)
    if method == "specific":
        by_id = {l["id"]: l for l in lots}
        chosen = []
        for lot_id, take in specific or []:
            if lot_id not in by_id or Decimal(take) <= 0 or Decimal(take) > by_id[lot_id]["quantity"]:
                raise ValueError("A chosen lot is not open in this account or has less than the quantity named")
            chosen.append((by_id[lot_id], Decimal(take)))
        if sum((t for _, t in chosen), Decimal(0)) != quantity:
            raise ValueError("The chosen lots must add up to the quantity disposed")
    else:
        chosen, left = [], quantity
        for lot in order(lots, method):
            if left <= 0:
                break
            take = min(left, lot["quantity"])
            chosen.append((lot, take))
            left -= take
        if left > 0:
            chosen.append((None, left))
    picks = []
    for lot, take in chosen:
        if lot is None:
            picks.append({"lot_id": None, "quantity": take, "cost": None, "acquired_on": day[:10]})
            continue
        cost = None if lot["cost"] is None else (lot["cost"] if take == lot["quantity"] else money(lot["cost"] * take / lot["quantity"]))
        rest_q = lot["quantity"] - take
        rest_c = None if lot["cost"] is None else lot["cost"] - cost
        db.execute("UPDATE lots SET quantity = ?, cost = ? WHERE id = ?",
                   (text(rest_q), None if rest_c is None else text(rest_c), lot["id"]))
        picks.append({"lot_id": lot["id"], "quantity": take, "cost": cost, "acquired_on": lot["acquired_on"][:10]})
    return picks


@exact
def record(db, entry_id, account_id, asset_id, picks, day, kind, method, proceeds=None):
    """Store the reliefs of an entry; ``proceeds`` (USD, or None) is shared by quantity."""
    total = sum((p["quantity"] for p in picks), Decimal(0))
    rows = []
    for p in picks:
        share = None if proceeds is None or not total else money(proceeds * p["quantity"] / total)
        row = (new_id("r"), entry_id, None, p["lot_id"], account_id, asset_id, text(p["quantity"]), p["acquired_on"],
               None if p["cost"] is None else text(p["cost"]), None if share is None else text(share),
               term(p["acquired_on"], day), kind, LABELS.get(method, method), now())
        db.execute("INSERT INTO reliefs (id, entry_id, line_id, lot_id, account_id, asset_id, quantity, acquired_on, cost, proceeds, "
                   "term, kind, method, identified_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row)
        rows.append(row)
    return rows


RETIREMENT_GAINS = "Retirement account gains and losses"
REALIZED = {"long": "Realized gain/loss — long term", "short": "Realized gain/loss — short term",
            None: "Realized gain/loss — basis unknown"}


def retirement(db, account_id):
    """Whether an account is a retirement account (activity inside is not taxed as it happens)."""
    row = db.execute("SELECT retirement FROM accounts WHERE id = ?", (account_id,)).fetchone()
    return bool(row and row[0])


def gain_account(term_, retired):
    """(subtype, name) of the income account a disposal's gain or loss goes to: realized gains by term (capital
    gains), or — inside a retirement account — retirement account gains and losses (never capital gains)."""
    return ("retirement_gain", RETIREMENT_GAINS) if retired else ("realized_gain", REALIZED[term_])


RETIREMENT_CATEGORIES = {"income": "Retirement accounts income", "expense": "Retirement account expense"}


def category(type_, subtype, name, retired):
    """(subtype, name) of the category an income or expense goes to: inside a retirement account all income (dividends,
    interest, rewards) goes to one category and all expenses (fees) to another, apart from the taxable ones."""
    return ("category", RETIREMENT_CATEGORIES[type_]) if retired else (subtype, name)


def add_lot(db, account_id, asset_id, acquired_on, quantity, cost, origin, line_id=None, parent=None):
    lot_id = new_id("lot")
    db.execute("INSERT INTO lots (id, account_id, asset_id, acquired_on, quantity, cost, original_quantity, original_cost, line_id, "
               "origin, parent_lot_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
               (lot_id, account_id, asset_id, acquired_on[:10], text(quantity), None if cost is None else text(cost), text(quantity),
                None if cost is None else text(cost), line_id, origin, parent, now()))
    return lot_id
