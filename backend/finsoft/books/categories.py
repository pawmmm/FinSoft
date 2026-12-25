"""A book's income and expenses by category for one year (or all years)."""

from collections import defaultdict
from decimal import Decimal

from .context import money

ZERO = Decimal(0)
CAPITAL_GAINS = "Capital gains"


def category_path(accounts, account_id):
    """Names from the top-level category down to this one."""
    names = []
    while account_id is not None and account_id in accounts:
        names.append(accounts[account_id]["name"])
        account_id = accounts[account_id]["parent_id"]
    return names[::-1]


def categories(ctx, year=None, start=None, end=None, skip=frozenset()):
    """Amounts posted to the book's income and expense accounts, grouped by top-level category with their
    sub-categories. Besides the owner's categories this includes the accounts FinSoft names and posts to itself
    (``system``; renamed like any category — the feeds find them by a key, ``store.system_account``): realized gains by
    term under *Capital gains* (a heading, ``fixed``: not an account), derivatives
    and retirement account gains, crypto income, network and exchange fees, crypto payments. Income keeps its sign;
    expenses are shown as positive spending (refunds reduce them). Transfers post to no category and are left out.
    One ``year``, or the days ``start``..``end`` (inclusive), or everything; accounts of a subtype in ``skip`` are left out. Each row lists the ``accounts`` behind it
    (the category and its sub-categories with lines), which the payee and transaction views take."""
    accounts = {**ctx.data.category_accounts, **ctx.data.other_accounts}
    fixed = set(ctx.data.other_accounts)
    lines = [l for l in ctx.data.categories + ctx.data.other_lines if accounts[l[1]].get("subtype") not in skip]
    years = sorted({day[:4] for day, _, _ in lines}, reverse=True)
    totals = defaultdict(lambda: ZERO)
    for day, account_id, amount in lines:
        if (year is None or day.startswith(year)) and (start is None or day >= start) and (end is None or day <= end):
            totals[account_id] += amount

    def path(account_id):
        if accounts[account_id].get("subtype") == "realized_gain":
            return [CAPITAL_GAINS, accounts[account_id]["name"]]
        return category_path(accounts, account_id)

    sides = {"income": defaultdict(lambda: defaultdict(lambda: ZERO)),
             "expenses": defaultdict(lambda: defaultdict(lambda: ZERO))}
    ids = {}
    for account_id, amount in totals.items():
        p = path(account_id)
        income = accounts[account_id]["type"] == "income"
        name = ":".join(p)
        ids[name] = account_id
        sides["income" if income else "expenses"][p[0]][name] += -amount if income else amount
    out = {}
    for side, groups in sides.items():
        total = sum((sum(g.values(), ZERO) for g in groups.values()), ZERO)
        rows = []
        for top, names in groups.items():
            amount = sum(names.values(), ZERO)
            subs = [{"category": n, "id": ids[n], "name": n.split(":", 1)[1], "amount": money(v), "fixed": False, "system": ids[n] in fixed,
                     "catch_all": bool(accounts[ids[n]].get("catch_all"))}
                    for n, v in sorted(names.items(), key=lambda kv: -kv[1]) if n != top]
            top_id = ids.get(top) or next((a for a, x in accounts.items() if x["name"] == top and x["parent_id"] is None
                                           and a not in fixed), None)
            rows.append({"category": top, "id": top_id, "amount": money(amount), "accounts": sorted(ids[n] for n in names),
                         "share": f"{amount / total * 100:.2f}" if total > 0 and amount > 0 else None,
                         "own": money(names[top]) if top in names and subs else None,
                         "fixed": top_id is None, "system": top_id in fixed,
                         "catch_all": bool(top_id and accounts.get(top_id, {}).get("catch_all")),
                         "subcategories": subs})
        rows.sort(key=lambda r: -Decimal(r["amount"]))
        out[side] = {"total": money(total), "rows": rows}
    return {"book": ctx.book.id, "year": year, "start": start, "end": end, "years": years, **out,
            "net": money(Decimal(out["income"]["total"]) - Decimal(out["expenses"]["total"]))}
