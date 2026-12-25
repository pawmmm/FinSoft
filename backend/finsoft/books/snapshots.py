"""Account snapshot: what an account (or a roll-up of accounts) holds on the as-of day, with its
value history by month."""

from collections import defaultdict
from decimal import Decimal, localcontext

from .context import money, plain
from .taxonomy import subgroup_name


def chain_rows(parts, price):
    """Units and value of one holding on each chain, largest first; None when it is not on a chain."""
    if not parts or set(parts) == {None}:
        return None
    ordered = sorted(((c, u) for c, u in parts.items() if u != 0), key=lambda p: -p[1])
    return [{"chain": chain, "units": plain(units), "value": money(None if price is None else units * price)}
            for chain, units in ordered]


def position_rows(ctx, positions):
    """The account's private positions: terms, the value in force on the as-of day with how it was reached, every
    mark, and the value at each year end (what is reported for a year)."""
    if not positions:
        return None
    first_year = int(min(p.invested_on for p in positions)[:4])
    years = list(range(int(ctx.as_of[:4]) - 1, first_year - 1, -1))
    rows = []
    for p in positions:
        mark = p.mark_on(ctx.as_of)
        value = mark.value if mark else None
        back = (value or Decimal(0)) + p.distributions
        rows.append({
            "id": p.id, "name": p.name, "name_at_investment": p.name_at_investment, "vehicle": p.vehicle, "holder": p.holder,
            "kind": p.kind, "status": p.status, "invested_on": p.invested_on, "exited_on": p.exited_on,
            "invested": money(p.invested), "distributions": money(p.distributions), "value": money(value),
            "multiple": None if not p.invested else f"{back / p.invested:.2f}",
            "mark": None if mark is None else {"as_of": mark.as_of, "method": mark.method, "source": mark.source,
                                               "rationale": mark.rationale},
            "marks": [{"as_of": m.as_of, "value": money(m.value), "method": m.method, "source": m.source, "rationale": m.rationale,
                       "inputs": m.inputs} for m in p.marks],
            "year_ends": {str(y): money(p.value_on(f"{y}-12-31")) for y in years},
            "details": p.details or None})
    totals = {"invested": money(sum((p.invested for p in positions), Decimal(0))),
              "distributions": money(sum((p.distributions for p in positions), Decimal(0))),
              "value": money(sum(((p.value_on(ctx.as_of) or Decimal(0)) for p in positions), Decimal(0))),
              "year_ends": {str(y): money(sum(((p.value_on(f"{y}-12-31") or Decimal(0)) for p in positions), Decimal(0))) for y in years}}
    return {"rows": rows, "totals": totals, "years": [str(y) for y in years]}


def snapshot(ctx, account_id):
    members = ctx.members(account_id)            # KeyError for an account not in this book
    ids = [a["id"] for a in members]
    rollup = account_id in ctx.ROLLUP_NAMES
    first = members[0]
    placement = ctx.placements[first["id"]]
    names = {a["id"]: a["name"] for a in members}
    holdings = ctx.merged_holdings(ids)
    by_chain = defaultdict(lambda: defaultdict(Decimal))         # coin → chain → units, across members
    for a in ids:
        for coin, parts in ctx.valuers[a].chains(ctx.as_of).items():
            for chain, units in parts:
                by_chain[coin][chain] += units
    with localcontext() as c:
        c.prec = 60
        total = sum((h.value for h in holdings if h.value is not None), Decimal(0))
        rows = []
        for h in sorted(holdings, key=lambda h: -(abs(h.value) if h.value is not None else Decimal(-1))):
            gain = None if h.basis is None or h.value is None else h.value - h.basis
            rows.append({
                "asset_id": h.asset_id, "symbol": h.symbol, "name": h.name, "kind": h.kind,
                "asset_class": ctx.classifier.holding_class(placement, h),
                "units": plain(h.units), "price": plain(h.price), "price_day": h.price_day,
                "price_source": h.price_source, "value": money(h.value), "basis": money(h.basis),
                "gain": money(gain),
                # gain over cost basis; none without a positive basis (a zero-cost holding has no percentage)
                "gain_pct": None if gain is None or h.basis <= 0 else f"{gain / h.basis * 100:.2f}",
                "share": None if h.value is None or total == 0 else f"{h.value / total * 100:.2f}",
                "chains": chain_rows(by_chain.get(h.asset_id), h.price) if h.kind == "crypto" else None,
                "accounts": sorted({names[a] for a in h.accounts}) if rollup else None})
    history = []
    for i, day in enumerate(ctx.months):
        values = [ctx.monthly[a][i].value for a in ids]
        if all(v is None for v in values):
            continue
        total_then = sum(v for v in values if v is not None)
        if not history and total_then == 0:
            continue                                   # before the account's first entry
        history.append({"day": day, "value": money(total_then)})
    member_rows = [{"id": a["id"], "name": a["name"], "balance": money(ctx.current[a["id"]].value),
                    "addresses": ctx.data.addresses.get(a["id"], [])}
                   for a in members] if rollup else None
    if member_rows:
        member_rows.sort(key=lambda m: -abs(Decimal(m["balance"] or 0)))
    return {
        "book": ctx.book.id, "as_of": ctx.as_of,
        "account": {"id": account_id, "name": ctx.ROLLUP_NAMES.get(account_id, first["name"]),
                    "kind": "rollup" if rollup else first["kind"], "owner": None if rollup else first["owner"],
                    "closed": False if rollup else bool(first["is_closed"]),
                    "group": placement.group, "subgroup": placement.subgroup,
                    "subgroup_name": subgroup_name(placement.group, placement.subgroup),
                    "register": None if rollup or first["kind"] == "company_equity" else f"/b/{ctx.book.id}/accounts/{first['id']}/register",
                    "company_book": first.get("company_book"),
                    # a property account: its value can be set (a revaluation entry; property/service.py)
                    "valuable": not rollup and placement.group == "property" and placement.subgroup == "assets"
                                and first["kind"] != "company_equity" and not first["is_closed"],
                    "addresses": None if rollup else ctx.data.addresses.get(first["id"], [])},
        "value": money(total), "unpriced": sorted({h.symbol or h.asset_id for h in holdings if h.price is None}),
        "holdings": rows, "history": history, "members": member_rows,
        "positions": None if rollup else position_rows(ctx, ctx.data.private.get(first["id"])),
        "data_through": max((ctx.data.last_day[a] for a in ids if a in ctx.data.last_day), default=None),
    }
