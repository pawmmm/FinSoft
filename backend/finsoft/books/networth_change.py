"""Net worth change for a period, organized like Home's "Net worth change": income, expenses, the market change of
each asset class, and transfers and other — the same parts, which add up to the change in net worth. Each part opens
further: income and expenses to their categories (then sub-categories, payees and transactions, as in income vs. expenses), an asset
class to the assets (stocks, crypto, gold) or accounts (everything else) whose value moved, and transfers and other to
the accounts on the other side of the transactions (opening balances, owner contributions, transfers in transit, …)
and what is left: differences between a day's price and the amount posted, and value that appears when something gets
a price."""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, localcontext

from ..ledger import activity
from .context import money
from .reports.changes import DRIVER_NAMES, MARKET_GAINS, class_flows, class_values, income_and_expenses
from .statements import NONE, check_period, income_expense
from .taxonomy import ASSET_CLASSES
from .valuation import PRECISION

ZERO = Decimal(0)
BY_ASSET = {"stocks", "crypto", "gold"}         # classes whose market change is shown by asset; the rest by account
LEFTOVER = "Price differences"


def day_before(day):
    return (date.fromisoformat(day) - timedelta(days=1)).isoformat()


def by_holding(ctx, account, holding, cls):
    return cls, account["id"], holding.asset_id


def ledger_accounts(ctx):
    """The book's financial accounts that are in the ledger (not a company the owners own, valued from its books)."""
    return [a["id"] for a in ctx.primary if not a.get("company_book")]


def net_worth_change(ctx, ledger, start, end):
    """The change in net worth from the end of the day before ``start`` to the end of ``end``, in parts (largest first)
    that add up to it."""
    check_period(start, end)
    after = day_before(start)
    with localcontext() as c:
        c.prec = PRECISION
        before, now = class_values(ctx, after, by_holding), class_values(ctx, end, by_holding)
        flows = class_flows(ctx, after, end, by_holding)
        income, expenses = income_and_expenses(ctx, after, end)
        start_worth, end_worth = sum(before.values(), ZERO), sum(now.values(), ZERO)
        change = end_worth - start_worth

        items = defaultdict(lambda: {"start": ZERO, "end": ZERO, "moved": ZERO, "accounts": set()})
        for key in set(before) | set(now) | set(flows):
            cls, account_id, asset_id = key
            item = items[(cls, "asset", asset_id) if cls in BY_ASSET else (cls, "account", account_id)]
            item["start"] += before.get(key, ZERO)
            item["end"] += now.get(key, ZERO)
            item["moved"] += flows.get(key, ZERO)
            if before.get(key) or now.get(key) or flows.get(key):
                item["accounts"].add(account_id)
        market = defaultdict(list)
        for (cls, kind, id_), x in items.items():
            amount = x["end"] - x["start"] - x["moved"]
            if money(amount) == NONE:
                continue
            asset = ctx.data.assets.get(id_) if kind == "asset" else None
            name = (asset.symbol or asset.name or id_) if asset else ctx.accounts[id_]["name"] if id_ in ctx.accounts else id_
            market[cls].append({"id": f"{kind}:{id_}", "name": name, "kind": kind, "amount": amount,
                                "start_value": money(x["start"]), "end_value": money(x["end"]), "moved": money(x["moved"]),
                                "accounts": sorted(({"id": a, "name": ctx.accounts[a]["name"]} for a in x["accounts"]
                                                    if a in ctx.accounts), key=lambda a: a["name"].lower())})

        parts = []
        categories = income_expense(ctx, start, end, skip=MARKET_GAINS)
        parts.append({"id": "income", "name": DRIVER_NAMES["income"], "kind": "categories", "side": "income", "amount": income,
                      "rows": categories["income"]["rows"]})
        parts.append({"id": "expenses", "name": DRIVER_NAMES["expenses"], "kind": "categories", "side": "expenses",
                      "amount": -expenses, "rows": categories["expenses"]["rows"]})
        market_total = ZERO
        for cls, name in ASSET_CLASSES:
            rows = sorted(market.get(cls, []), key=lambda r: -abs(r["amount"]))
            amount = sum((r["amount"] for r in rows), ZERO)
            market_total += amount
            if rows:
                parts.append({"id": cls, "name": f"{name} market change", "kind": "market", "amount": amount,
                              "rows": [{**r, "amount": money(r["amount"])} for r in rows]})
        # transfers and other: what the rest of the change is made of
        other = change - income + expenses - market_total
        counters = defaultdict(lambda: {"amount": ZERO, "count": 0})
        found = activity.counter_lines(ledger, ledger_accounts(ctx), after, end)
        names = defaultdict(set)
        for l in found:
            names[l["counter"]].add(l["counter_id"])
        for l in found:                                      # the same name on two owners' books: say whose
            name = l["counter"] if len(names[l["counter"]]) == 1 else f"{l['counter']} ({l['entity']})"
            c = counters[(l["counter_id"], name)]
            c["amount"] -= l["amount"]                       # the other side's credit is value coming into the book
            c["count"] += 1
        rows = [{"id": cid, "name": name, "amount": c["amount"], "count": c["count"]} for (cid, name), c in counters.items()
                if money(c["amount"]) != NONE]
        leftover = other - sum((r["amount"] for r in rows), ZERO)
        if money(leftover) != NONE:
            rows.append({"id": None, "name": LEFTOVER, "amount": leftover, "count": None})
        rows.sort(key=lambda r: -abs(r["amount"]))
        parts.append({"id": "other", "name": DRIVER_NAMES["other"], "kind": "transfers", "amount": other,
                      "rows": [{**r, "amount": money(r["amount"])} for r in rows]})

    parts = [{**p, "amount": money(p["amount"])} for p in parts if money(p["amount"]) != NONE or p.get("rows")]
    parts.sort(key=lambda p: -abs(Decimal(p["amount"])))
    return {"book": ctx.book.id, "start": start, "end": end, "start_net_worth": money(start_worth),
            "end_net_worth": money(end_worth), "change": money(change), "parts": parts}


def transfers(ctx, ledger, counter, start, end):
    """The transactions behind one account of transfers and other (value into the book is positive), oldest first."""
    check_period(start, end)
    lines = [l for l in activity.counter_lines(ledger, ledger_accounts(ctx), day_before(start), end, counter)
             if money(l["amount"]) != NONE]
    return {"start": start, "end": end, "total": money(-sum((l["amount"] for l in lines), ZERO)),
            "transactions": [{"entry_id": l["entry_id"], "line_id": l["line_id"], "date": l["occurred_on"], "payee": l["payee"],
                              "memo": l["memo"], "account_id": l["account_id"],
                              "account": ctx.accounts[l["account_id"]]["name"] if l["account_id"] in ctx.accounts else None,
                              "amount": money(-l["amount"])} for l in lines]}
