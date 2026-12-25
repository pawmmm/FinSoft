"""What moved net worth, and where the spending went, over the last day, 7 days, and 1, 3, 6 and 12 months."""

from bisect import bisect_right
from calendar import monthrange
from collections import defaultdict
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal, localcontext

from ..context import money
from ..taxonomy import ASSET_CLASSES
from ..valuation import KIND, PRECISION, Holding
from .allocation import asset_class
from .base import report

ZERO = Decimal(0)
# Each period ends on the as-of day and starts after the same day this long before it: (id, days, months).
PERIODS = (("1d", 1, 0), ("7d", 7, 0), ("1m", 0, 1), ("3m", 0, 3), ("6m", 0, 6), ("12m", 0, 12))
# FinSoft's own income accounts that record a gain on something already held: the market change of the asset class
# carries it, so it is not income here.
MARKET_GAINS = {"realized_gain", "retirement_gain"}
DRIVER_NAMES = {"income": "Income", "expenses": "Expenses", "other": "Transfers and other", **dict(ASSET_CLASSES)}


def months_before(day, n):
    """The same day ``n`` months earlier (the month's last day when it is shorter)."""
    y, m, d = int(day[:4]), int(day[5:7]) - n, int(day[8:10])
    while m < 1:
        y, m = y - 1, m + 12
    return date(y, m, min(d, monthrange(y, m)[1])).isoformat()


def days_before(day, n):
    return (date.fromisoformat(day) - timedelta(days=n)).isoformat()


def periods(ctx):
    """Each period's id, its start (the day before its first day) and end."""
    return [(id, days_before(ctx.as_of, days) if days else months_before(ctx.as_of, months), ctx.as_of)
            for id, days, months in PERIODS]


def in_window(day, start, end):
    return start < day <= end


def class_of(ctx, account, holding):
    """An account valued by its private positions counts wholly in its own class (its cash waits to be invested)."""
    if account["id"] in ctx.data.private:
        holding = replace(holding, kind="security")
    return asset_class(ctx, account, ctx.placements[account["id"]], holding)


def by_class(ctx, account, holding, cls):
    return cls


def class_values(ctx, day, key=by_class):
    """Value held on ``day`` by asset class (or by ``key(ctx, account, holding, class)``)."""
    out = defaultdict(lambda: ZERO)
    for account in ctx.primary:
        for h in ctx.holdings(account["id"], day):
            if h.value is not None:
                out[key(ctx, account, h, class_of(ctx, account, h))] += h.value
    return out


def class_flows(ctx, start, end, key=by_class):
    """Value moved into (or out of) each asset class in the window, so that it is not counted as market change: the
    ledger's lines at each day's price (a trade moves value between classes; income, spending and transfers move it in
    or out of the book), and value that comes into view only because a price appears — units without a price on
    their day, or held without one at the start, are valued at the end's price."""
    out = defaultdict(lambda: ZERO)
    prices = ctx.data.prices
    for account in ctx.primary:
        for h in ctx.holdings(account["id"], start):
            if h.price is None and h.asset_id in ctx.data.assets:
                price = prices.price(ctx.data.assets[h.asset_id], end)[0]
                if price is not None:
                    out[key(ctx, account, h, class_of(ctx, account, h))] += h.units * price
        valuer = ctx.valuers[account["id"]]
        days, moves = getattr(valuer, "days", None), getattr(valuer, "moves", None)
        if not moves:
            continue                                   # a company the owners own: valued from its own books
        for m in moves[bisect_right(days, start):bisect_right(days, end)]:
            asset = ctx.data.assets.get(m.asset_id)
            if asset is None:
                continue
            price = prices.price(asset, m.day)[0]
            if price is None:
                price = prices.price(asset, end)[0]
            if price is None:
                continue                               # unpriced throughout: not in any value either
            held = Holding(m.asset_id, asset.symbol, asset.name, KIND[asset.kind], m.quantity, price, m.day, None)
            out[key(ctx, account, held, class_of(ctx, account, held))] += m.quantity * price
    return out


def income_and_expenses(ctx, start, end):
    """Income and spending posted in the window: the book's categories and FinSoft's own income and expense accounts
    (crypto income, derivatives, fees, crypto payments), but not realized gains. Spending is positive."""
    income = expenses = ZERO
    kinds = {**{a: (x["type"], None) for a, x in ctx.data.category_accounts.items()},
             **{a: (x["type"], x.get("subtype")) for a, x in ctx.data.other_accounts.items()}}
    for day, account_id, amount in ctx.data.categories + ctx.data.other_lines:
        kind, subtype = kinds[account_id]
        if not in_window(day, start, end) or subtype in MARKET_GAINS:
            continue
        if kind == "income":
            income -= amount
        else:
            expenses += amount
    return income, expenses


@report
class NetWorthDrivers:
    id = "net-worth-drivers"
    title = "What changed net worth"

    def build(self, ctx):
        """Net worth's change over each period, split into income, expenses (as a negative), the market change of each
        asset class (its change in value less the value moved into it by trades and transfers, at each day's price),
        and the rest: transfers in or out of the book, money put into a company the owners own (it shows as that
        company's change), value that appears when something gets a price, and differences between a day's price and
        the amount posted. The parts add up to the
        change. Drivers are ordered by size, largest first."""
        out = []
        values = {}
        with localcontext() as c:
            c.prec = PRECISION
            for id, start, end in periods(ctx):
                for day in (start, end):
                    if day not in values:
                        values[day] = class_values(ctx, day)
                before, after = values[start], values[end]
                flows = class_flows(ctx, start, end)
                income, expenses = income_and_expenses(ctx, start, end)
                change = sum(after.values(), ZERO) - sum(before.values(), ZERO)
                parts = {"income": income, "expenses": -expenses}
                for cls, _ in ASSET_CLASSES:
                    parts[cls] = after[cls] - before[cls] - flows[cls]
                parts["other"] = change - sum(parts.values(), ZERO)
                drivers = [{"id": k, "name": DRIVER_NAMES[k], "amount": money(v)} for k, v in parts.items()
                           if money(v) != "0.00"]
                drivers.sort(key=lambda d: -abs(Decimal(d["amount"])))
                out.append({"id": id, "start": start, "end": end,
                            "start_net_worth": money(sum(before.values(), ZERO)),
                            "end_net_worth": money(sum(after.values(), ZERO)),
                            "change": money(change), "drivers": drivers})
        return {"as_of": ctx.as_of, "periods": out}


def top_account(accounts, account_id):
    while accounts[account_id].get("parent_id") in accounts:
        account_id = accounts[account_id]["parent_id"]
    return account_id


@report
class TopExpenses:
    id = "top-expenses"
    title = "Top expense categories"

    def build(self, ctx):
        """Spending in each period by top-level expense category (sub-categories count in their top level; FinSoft's
        own fee and crypto payment accounts are categories of their own, as on the Categories page). Refunds reduce
        spending. Largest first, with each category's share of all spending in the period."""
        accounts = {**ctx.data.category_accounts, **ctx.data.other_accounts}
        lines = [(day, top_account(accounts, a), amount) for day, a, amount in ctx.data.categories + ctx.data.other_lines
                 if accounts[a]["type"] == "expense"]
        out = []
        for id, start, end in periods(ctx):
            totals = defaultdict(lambda: ZERO)
            for day, top, amount in lines:
                if in_window(day, start, end):
                    totals[top] += amount
            total = sum(totals.values(), ZERO)
            rows = [{"id": a, "category": accounts[a]["name"], "amount": money(v),
                     "share": f"{v / total * 100:.2f}" if total > 0 and v > 0 else None}
                    for a, v in totals.items() if money(v) != "0.00"]
            rows.sort(key=lambda r: -Decimal(r["amount"]))
            out.append({"id": id, "start": start, "end": end, "total": money(total), "categories": rows})
        return {"as_of": ctx.as_of, "periods": out}
