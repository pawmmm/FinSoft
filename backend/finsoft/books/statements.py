"""Statements for a period or a day: income vs. expenses with its drill-down (payees, or assets for capital gains, then
transactions), the profit and loss statement, and the balance sheet.

Income vs. expenses and the P&L follow the Categories page: every income and expense account (the owner's categories
and the accounts FinSoft posts to itself), transfers left out, income with its sign, expenses as positive spending
(refunds reduce them). The P&L and the balance sheet are laid out like an accountant's: each account sits on a
statement line (``taxonomy.REPORT_LINES``: income, cost of goods sold, expenses, other income and expenses; bank
accounts, receivables, … equity). The balance sheet is the ledger's book value: what was posted to each asset,
liability and equity account, with earlier fiscal years' income and expenses as retained earnings and this fiscal
year's as net income, so assets equal liabilities plus equity. Nothing that amounts to $0.00 is listed."""

import calendar
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from ..ledger import activity
from .categories import CAPITAL_GAINS, categories, category_path
from .context import money
from .taxonomy import BALANCE_SHEET, LINE_NAMES, PROFIT_AND_LOSS, report_line

ZERO = Decimal(0)
NONE = "0.00"


def check_period(start, end):
    if date.fromisoformat(start) > date.fromisoformat(end):
        raise ValueError("The period starts after it ends")


def income_and_expense_accounts(ctx):
    return {**ctx.data.category_accounts, **ctx.data.other_accounts}


def category_name(accounts, account_id):
    if accounts[account_id].get("subtype") == "realized_gain":
        return f"{CAPITAL_GAINS}:{accounts[account_id]['name']}"
    return ":".join(category_path(accounts, account_id))


def period_totals(ctx, start, end):
    """Each income and expense account's amount in the period: income received and spending as positive."""
    accounts = income_and_expense_accounts(ctx)
    totals = {}
    for day, account_id, amount in ctx.data.categories + ctx.data.other_lines:
        if start <= day <= end:
            sign = -1 if accounts[account_id]["type"] == "income" else 1
            totals[account_id] = totals.get(account_id, ZERO) + sign * amount
    return accounts, totals


# ---- income vs. expenses ---------------------------------------------------------------------
def income_expense(ctx, start, end, skip=frozenset()):
    """Income and expenses by category for the days ``start``..``end``; categories and sub-categories that amount to
    nothing are left out, and accounts of a subtype in ``skip``."""
    check_period(start, end)
    out = categories(ctx, start=start, end=end, skip=skip)
    for key in ("year", "years"):
        out.pop(key)
    for side in ("income", "expenses"):
        rows = []
        for r in out[side]["rows"]:
            subs = [s for s in r["subcategories"] if s["amount"] != NONE]
            if r["amount"] != NONE or subs:
                rows.append({**r, "subcategories": subs, "own": r["own"] if r["own"] not in (None, NONE) else None})
        out[side]["rows"] = rows
    return out


def months_in(start, end):
    """The period's length in months: each calendar month it touches counts the share of its days in the period
    (January 1 – December 4 is 11 months and 4/31 of December)."""
    day, last = date.fromisoformat(start), date.fromisoformat(end)
    months = ZERO
    while day <= last:
        length = calendar.monthrange(day.year, day.month)[1]
        month_end = day.replace(day=length)
        months += Decimal(((min(month_end, last) - day).days + 1)) / Decimal(length)
        day = month_end + timedelta(days=1)
    return months


def per_month(amount, months):
    return money((Decimal(amount) / months).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)) if months > 0 else None


def per_year(amount, months):
    """An amount over ``months`` as twelve months of it (not a rounded month times twelve)."""
    return money((Decimal(amount) * 12 / months).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)) if months > 0 else None


OWN = ":own"                     # in a saved report's ``exclude``: what was posted to a category itself


def saved_report(ctx, report, start, end, exclude=()):
    """A saved report (``store.save_report``) for the days ``start``..``end``: income vs. expenses kept to the report's
    categories — a chosen top-level category with all of its sub-categories, a chosen sub-category alone under its
    top-level category. ``exclude`` turns parts off for this view without changing the report: a category id (a
    top-level category with everything under it, or one sub-category) or ``<category id>:own`` (what was posted to a
    category itself, not to a sub-category). Every part is still listed, with ``included``; a row's ``amount`` is what
    is counted of it (all of it when it is turned off, as ``full`` always is), and totals and shares count only what is
    included; ``per_month`` and ``per_year`` (of each side, row and sub-category) are the amount over ``months``, the period's length in months (``months_in``).
    ``categories`` lists the chosen ones by name (one no longer in the books is left out)."""
    full = income_expense(ctx, start, end)
    months = months_in(start, end)
    chosen = set(report["categories"])
    off = set(exclude)
    accounts = income_and_expense_accounts(ctx)
    out = {"book": ctx.book.id, "id": report["id"], "title": report["title"], "start": start, "end": end,
           "exclude": sorted(off), "months": f"{months:.2f}", "months_exact": f"{months:.12f}",
           "categories": [{"id": c, "category": category_name(accounts, c)} for c in report["categories"] if c in accounts]}
    for side in ("income", "expenses"):
        rows = []
        for r in full[side]["rows"]:
            if r["id"] in chosen:
                row = {**r, "subcategories": [dict(s) for s in r["subcategories"]]}
            else:
                subs = [dict(s) for s in r["subcategories"] if s["id"] in chosen]
                if not subs:
                    continue
                row = {**r, "accounts": sorted(s["id"] for s in subs), "own": None, "subcategories": subs,
                       "amount": money(sum((Decimal(s["amount"]) for s in subs), ZERO))}
            for sub in row["subcategories"]:
                sub["included"] = sub["id"] not in off
            row["own_included"] = f"{row['id']}{OWN}" not in off
            row["included"] = row["id"] is None or row["id"] not in off
            row["full"] = row["amount"]
            if row["included"] and row["subcategories"]:
                counted = sum((Decimal(sub["amount"]) for sub in row["subcategories"] if sub["included"]), ZERO)
                if row["own"] and row["own_included"]:
                    counted += Decimal(row["own"])
                row["amount"] = money(counted)
            rows.append(row)
        counted = [r for r in rows if r["included"]]
        total = sum((Decimal(r["amount"]) for r in counted), ZERO)
        for r in rows:
            amount = Decimal(r["amount"])
            r["share"] = f"{amount / total * 100:.2f}" if r["included"] and total > 0 and amount > 0 else None
        for r in rows:                                  # each part over the period's months, as its amount is
            r["per_month"], r["per_year"] = per_month(r["amount"], months), per_year(r["amount"], months)
            r["own_per_month"] = per_month(r["own"], months) if r.get("own") else None
            r["own_per_year"] = per_year(r["own"], months) if r.get("own") else None
            for sub in r["subcategories"]:
                sub["per_month"], sub["per_year"] = per_month(sub["amount"], months), per_year(sub["amount"], months)
        rows.sort(key=lambda r: -Decimal(r["full"]))
        out[side] = {"total": money(total), "per_month": per_month(total, months), "per_year": per_year(total, months),
                     "rows": rows}
    out["net"] = money(Decimal(out["income"]["total"]) - Decimal(out["expenses"]["total"]))
    out["net_per_month"], out["net_per_year"] = per_month(out["net"], months), per_year(out["net"], months)
    return out


def grouping(accounts, account_ids):
    """Capital gains open to the assets sold; everything else to payees."""
    return "asset" if all(accounts[a].get("subtype") == "realized_gain" for a in account_ids) else "payee"


def _lines(ctx, ledger, account_ids, start, end, **kw):
    check_period(start, end)
    accounts = income_and_expense_accounts(ctx)
    unknown = [a for a in account_ids if a not in accounts]
    if unknown or not account_ids:
        raise KeyError(unknown)
    sign = lambda a: -1 if accounts[a]["type"] == "income" else 1
    return accounts, [{**l, "amount": l["amount"] * sign(l["category_id"])}
                      for l in activity.category_lines(ledger, sorted(set(account_ids)), start, end, **kw)]


def groups(ctx, ledger, account_ids, start, end):
    """The categories' amounts by payee (``by``: "payee"; transactions without one are one row, ``key`` null) or, for
    capital gains, by the asset sold (``by``: "asset"), largest first. Groups that amount to nothing are left out."""
    accounts, lines = _lines(ctx, ledger, account_ids, start, end)
    by = grouping(accounts, account_ids)
    found = {}
    for l in lines:
        key = l["payee"] if by == "payee" else l["assets"]
        g = found.setdefault(key, {"key": key, "amount": ZERO, "count": 0, "first": l["occurred_on"], "last": l["occurred_on"]})
        g["amount"] += l["amount"]
        g["count"] += 1
        g["last"] = l["occurred_on"]
    rows = [g for g in found.values() if money(g["amount"]) != NONE]
    rows.sort(key=lambda g: (-g["amount"], (g["key"] or "").lower()))
    total = sum((g["amount"] for g in found.values()), ZERO)
    return {"start": start, "end": end, "by": by, "total": money(total),
            "groups": [{**g, "amount": money(g["amount"])} for g in rows]}


def transactions(ctx, ledger, account_ids, start, end, key=None, blank=False):
    """One group's transactions, oldest first: the payee ``key`` (``blank``: transactions without a payee) or, for
    capital gains, the asset sold (``blank``: no known asset). Each names the book's account it moved (``account_id``:
    the register to open). Transactions that amount to nothing are left out."""
    accounts = income_and_expense_accounts(ctx)
    by = grouping(accounts, account_ids) if account_ids and all(a in accounts for a in account_ids) else "payee"
    if by == "asset":
        accounts, lines = _lines(ctx, ledger, account_ids, start, end)
        lines = [l for l in lines if l["assets"] == (None if blank else key)]
    else:
        accounts, lines = _lines(ctx, ledger, account_ids, start, end, payee=None if blank else key, blank_payee=blank)
    lines = [l for l in lines if money(l["amount"]) != NONE]
    total = sum((l["amount"] for l in lines), ZERO)
    return {"start": start, "end": end, "by": by, "key": None if blank else key, "total": money(total),
            "transactions": [{"entry_id": l["entry_id"], "line_id": l["line_id"], "date": l["occurred_on"], "payee": l["payee"],
                              "memo": l["memo"], "accounts": l["accounts"],
                              "account_id": l["account_id"] if l["account_id"] in ctx.accounts else None,
                              "assets": l["assets"], "category_id": l["category_id"],
                              "category": category_name(accounts, l["category_id"]), "amount": money(l["amount"])}
                             for l in lines]}


# ---- shared: accounts as a tree ----------------------------------------------------------------
def top_of(accounts, account_id):
    """The top-most account above ``account_id`` of the same type."""
    seen = set()
    while True:
        parent = accounts[account_id].get("parent_id")
        if parent not in accounts or accounts[parent]["type"] != accounts[account_id]["type"] or parent in seen:
            return account_id
        seen.add(account_id)
        account_id = parent


def account_tree(accounts, ids, value, extra=lambda a: {}):
    """(rows, exact total): rows for the accounts ``ids`` (top-level ones; their children below them), alphabetical:
    ``amount`` is the account with everything under it, ``own`` the account alone when it has children. Accounts that
    amount to nothing (under half a cent) with nothing under them are left out of the rows but not out of the amounts
    above them or the exact total. ``value(id)``: an account's own amount."""
    children = {}
    for a, x in accounts.items():
        children.setdefault(x.get("parent_id"), []).append(a)

    def row(a):
        """(the row, or None when it is left out; the exact amount of the account and everything under it)."""
        found = [row(c) for c in sorted(children.get(a, []), key=lambda c: accounts[c]["name"].lower())
                 if accounts[c]["type"] == accounts[a]["type"]]
        kids = [r for r, _ in found if r]
        own = value(a)
        total = own + sum((v for _, v in found), ZERO)     # hidden sub-cent children still count
        if not kids and money(own) == NONE:
            return None, total
        out = {"id": a, "name": accounts[a]["name"], "amount": money(total), "_value": total,
               "accounts": [a] + [x for k in kids for x in k["accounts"]], **extra(accounts[a])}
        if kids:
            out["own"] = money(own) if money(own) != NONE else None
            out["children"] = kids
        return out, total

    found = [row(a) for a in sorted(ids, key=lambda a: accounts[a]["name"].lower())]
    return [r for r, _ in found if r], sum((v for _, v in found), ZERO)


def strip(node):
    if isinstance(node, list):
        for item in node:
            strip(item)
    elif isinstance(node, dict):
        node.pop("_value", None)
        for value in node.values():
            if isinstance(value, (list, dict)):
                strip(value)


# ---- profit and loss ---------------------------------------------------------------------------
def profit_and_loss(ctx, start, end):
    """Income, cost of goods sold, gross profit, expenses, net operating income, other income and other expenses, net
    other income, net income — each section with its accounts (sub-accounts under their parent) and total; sections
    with nothing in them are left out, and the subtotals that would only repeat a figure."""
    check_period(start, end)
    accounts, totals = period_totals(ctx, start, end)
    tops = {}
    for a in totals:
        top = top_of(accounts, a)
        tops.setdefault(report_line(accounts[top]), set()).add(top)
    sections, exacts = {}, {}
    for line in PROFIT_AND_LOSS:
        rows, exact = account_tree(accounts, tops.get(line, ()), lambda a: totals.get(a, ZERO),
                                   lambda x: {"system": x.get("subtype") not in (None, "category")})
        exacts[line] = exact
        if rows:
            sections[line] = (exact, rows)
    value = lambda line: exacts[line]
    blocks = []

    def section(line):
        if line in sections:
            blocks.append({"kind": "section", "id": line, "name": LINE_NAMES[line], "total": money(sections[line][0]),
                           "rows": sections[line][1]})

    def subtotal(id_, name, amount):
        blocks.append({"kind": "subtotal", "id": id_, "name": name, "amount": money(amount)})

    gross = value("income") - value("cogs")
    operating = gross - value("expense")
    other = value("other_income") - value("other_expense")
    section("income")
    if "cogs" in sections:
        section("cogs")
        subtotal("gross_profit", "Gross Profit", gross)
    section("expense")
    others = "other_income" in sections or "other_expense" in sections
    if others:
        subtotal("net_operating_income", "Net Operating Income", operating)
        section("other_income")
        section("other_expense")
        subtotal("net_other_income", "Net Other Income", other)
    subtotal("net_income", "Net Income", operating + other)
    strip(blocks)
    return {"book": ctx.book.id, "start": start, "end": end, "blocks": blocks,
            "income": money(value("income") + value("other_income")),
            "expenses": money(value("cogs") + value("expense") + value("other_expense")),
            "net_income": money(operating + other)}


# ---- balance sheet -----------------------------------------------------------------------------
def fiscal_year_start(day, month_day):
    """The first day of the fiscal year (starting each year on ``month_day``, 'MM-DD') that ``day`` falls in."""
    candidate = f"{day[:4]}-{month_day}"
    return candidate if candidate <= day else f"{int(day[:4]) - 1:04d}-{month_day}"


def balance_sheet(ctx, ledger, day):
    """Assets, and liabilities and equity, on ``day`` at book value, in the headings of ``taxonomy.BALANCE_SHEET``
    (current assets → bank accounts, …). Liabilities and equity are shown as positive amounts. Equity adds retained
    earnings (the retained earnings accounts and every earlier fiscal year's income less expenses) and net income
    (this fiscal year to the day)."""
    date.fromisoformat(day)
    entities = list(ctx.book.owners)
    starts = activity.fiscal_year_starts(ledger, entities)
    fiscal = {e: fiscal_year_start(day, starts.get(e) or "01-01") for e in entities}
    accounts = {}
    for entity in entities:
        accounts.update(activity.balances(ledger, [entity], day, fiscal[entity]))
    earnings_before = -sum((a["before"] for a in accounts.values() if a["type"] in ("income", "expense")), ZERO)
    net_income = -sum((a["year"] for a in accounts.values() if a["type"] in ("income", "expense")), ZERO)
    retained = earnings_before - sum((a["total"] for a in accounts.values() if a["subtype"] == "retained_earnings"), ZERO)

    sheet = {a: x for a, x in accounts.items() if x["type"] in ("asset", "liability", "equity")
             and x["subtype"] != "retained_earnings"}
    sign = lambda a: 1 if sheet[a]["type"] == "asset" else -1
    tops = {}
    for a in sheet:
        top = top_of(sheet, a)
        tops.setdefault(report_line(sheet[top]), set()).add(top)

    def leaf(line):
        rows, exact = account_tree(sheet, tops.get(line, ()), lambda a: sheet[a]["total"] * sign(a),
                                   lambda x: {"financial": bool(x["is_financial"]), "inactive": bool(x["inactive"])})
        if line == "equity":
            for id_, name, amount in (("retained-earnings", "Retained Earnings", retained), ("net-income", "Net Income", net_income)):
                exact += amount
                if money(amount) != NONE:
                    rows.append({"id": id_, "name": name, "amount": money(amount), "_value": amount, "accounts": [],
                                 "computed": True, "financial": False, "inactive": False})
        return rows, exact

    def node(spec):
        """(the heading, or None when nothing in it is shown; its exact total, hidden sub-cent accounts included)."""
        if isinstance(spec, str):
            rows, exact = leaf(spec)
            exacts[spec] = exact
            return ({"id": spec, "name": LINE_NAMES[spec], "total": money(exact), "_value": exact, "accounts": rows}
                    if rows else None), exact
        id_, name, parts = spec
        found = [node(p) for p in parts]
        kids = [n for n, _ in found if n]
        total = exacts[id_] = sum((v for _, v in found), ZERO)
        return ({"id": id_, "name": name, "total": money(total), "_value": total, "children": kids}
                if kids else None), total

    exacts, tree = {}, []
    for spec in BALANCE_SHEET:
        shown, exact = node(spec)
        tree.append(shown or {"id": spec[0], "name": spec[1], "total": money(exact), "_value": exact, "children": []})
    assets = exacts.get(BALANCE_SHEET[0][0], ZERO)
    liabilities, equity = exacts.get("liabilities", ZERO), exacts.get("equity", ZERO)
    strip(tree)
    return {"book": ctx.book.id, "date": day, "fiscal_year_start": min(fiscal.values()) if fiscal else None,
            "tree": tree, "total_assets": money(assets), "total_liabilities": money(liabilities),
            "total_equity": money(equity), "total_liabilities_and_equity": money(liabilities + equity),
            "balanced": money(assets) == money(liabilities + equity)}


def trial_balance(ctx, ledger, day):
    """Every account's balance on ``day`` as debits and credits: asset, liability and equity accounts with everything
    posted through the day; income and expense accounts with this fiscal year to the day; earlier fiscal years' income and
    expenses as one computed line beside retained earnings (as the balance sheet carries them). Exact sums: the debits
    equal the credits. Accounts at $0.00 are left out."""
    date.fromisoformat(day)
    entities = list(ctx.book.owners)
    starts = activity.fiscal_year_starts(ledger, entities)
    fiscal = {e: fiscal_year_start(day, starts.get(e) or "01-01") for e in entities}
    accounts = {}
    for entity in entities:
        accounts.update(activity.balances(ledger, [entity], day, fiscal[entity]))
    names = {a: x["name"] for a, x in accounts.items()}
    rows, debits, credits = [], ZERO, ZERO
    earlier = sum((x["before"] for x in accounts.values() if x["type"] in ("income", "expense")), ZERO)
    order = {"asset": 0, "liability": 1, "equity": 2, "income": 3, "expense": 4}
    for account_id, x in sorted(accounts.items(), key=lambda kv: (order[kv[1]["type"]], kv[1]["name"].lower())):
        value = x["year"] if x["type"] in ("income", "expense") else x["total"]
        if money(value) == NONE and value == 0:
            continue
        parent = names.get(x["parent_id"])
        rows.append({"account_id": account_id, "account": f"{parent}:{x['name']}" if parent and not x["is_financial"] else x["name"],
                     "type": x["type"], "statement_line": report_line(x), "inactive": bool(x["inactive"]),
                     "debit": money(value) if value > 0 else None, "credit": money(-value) if value < 0 else None,
                     "exact": format(value, "f")})
        debits += max(value, ZERO)
        credits += max(-value, ZERO)
    if earlier != 0:
        rows.append({"account_id": None, "account": "Earlier years' net income (in retained earnings)", "type": "equity",
                     "statement_line": "equity", "inactive": False, "debit": money(earlier) if earlier > 0 else None,
                     "credit": money(-earlier) if earlier < 0 else None, "exact": format(earlier, "f")})
        debits += max(earlier, ZERO)
        credits += max(-earlier, ZERO)
    return {"book": ctx.book.id, "date": day, "fiscal_year_start": min(fiscal.values()) if fiscal else None, "rows": rows,
            "total_debits": money(debits), "total_credits": money(credits), "balanced": debits == credits}
