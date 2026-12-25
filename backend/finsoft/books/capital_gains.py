"""Capital gains for a period: what was sold (or otherwise disposed of), lot by lot, by term — short-term, long-term,
and basis unknown — then by asset, then by sale (date), each sale opening to the lots it used (acquired, quantity,
cost, proceeds, gain). Retirement accounts' disposals are left out unless asked for (their gains are not capital gains).

Lots are FinSoft's records of each disposal (``reliefs``); the ledger's realized gain accounts are the record of the
gains. Whatever a gain account holds that its lots do not explain (gains before FinSoft kept lots, posted as yearly
totals; a gain posted on its own transaction) is listed as *Not itemized by lot*, so each term's total is the ledger's."""

from collections import defaultdict
from decimal import Decimal

from ..feeds.lots import REALIZED
from ..ledger import activity
from .context import money, plain
from .statements import NONE, check_period

ZERO = Decimal(0)
SECTIONS = (("short", "Short-term"), ("long", "Long-term"), ("unknown", "Basis unknown"))
TERM_OF_KEY = {f"realized_gain:{name}": ("unknown" if term is None else term) for term, name in REALIZED.items()}
TERM_OF_NAME = {name: ("unknown" if term is None else term) for term, name in REALIZED.items()}


def gain_accounts(ctx, retirement):
    """The book's gain accounts this report covers: id → section ("short", "long", "unknown", or "retirement")."""
    out = {}
    for a in ctx.data.other_accounts.values():
        if a.get("subtype") == "realized_gain":
            out[a["id"]] = TERM_OF_KEY.get(a.get("system_key")) or TERM_OF_NAME.get(a["name"], "unknown")
        elif retirement and a.get("subtype") == "retirement_gain":
            out[a["id"]] = "retirement"
    return out


def section_of(lot):
    return "unknown" if lot["cost"] is None else lot["term"]


def gain_of(lot):
    return None if lot["cost"] is None or lot["proceeds"] is None else lot["proceeds"] - lot["cost"]


def total(values):
    """Sum, or None when any is unknown."""
    values = list(values)
    return None if any(v is None for v in values) else sum(values, ZERO)


def capital_gains(ctx, ledger, start, end, retirement=False):
    check_period(start, end)
    found = activity.disposals(ledger, list(ctx.book.owners), start, end)
    lots = [l for l in found if retirement or not l["retirement"]]
    has_retirement = any(l["retirement"] for l in found)
    accounts = gain_accounts(ctx, retirement)
    by_section = {s: [] for s, _ in SECTIONS}
    for l in lots:
        by_section[section_of(l)].append(l)

    # where each lot's gain is in the ledger: its term's account, or the retirement account's
    account_for = {}
    for a, sec in accounts.items():
        account_for.setdefault(sec, a)
    itemized = defaultdict(lambda: ZERO)                  # (entry, gain account) -> the lots' gain
    for l in lots:
        g = gain_of(l)
        if g is not None:
            itemized[(l["entry_id"], account_for.get("retirement" if l["retirement"] else section_of(l)))] += g
    posted = defaultdict(lambda: ZERO)
    info = {}
    for g in activity.gain_lines(ledger, list(accounts), start, end):
        posted[(g["entry_id"], g["account_id"])] -= g["amount"]          # a credit to a gain account is a gain
        info[g["entry_id"]] = g
    # what the ledger holds that the lots do not explain, by gain account (exact; listed when it is not $0.00), with the
    # transactions where the two differ
    ledger_total = defaultdict(lambda: ZERO)
    for (entry, account), amount in posted.items():
        ledger_total[account] += amount
    lots_total = defaultdict(lambda: ZERO)
    for (entry, account), amount in itemized.items():
        lots_total[account] += amount
    not_itemized = []
    for account, sec in accounts.items():
        amount = ledger_total[account] - lots_total[account]
        if money(amount) == NONE:
            continue
        items = []
        for key in sorted({k for k in set(posted) | set(itemized) if k[1] == account}):
            diff = posted.get(key, ZERO) - itemized.get(key, ZERO)
            if money(diff) != NONE:
                e = info.get(key[0]) or next(l for l in lots if l["entry_id"] == key[0])
                items.append({"entry_id": key[0], "date": e["occurred_on"], "payee": e["payee"], "memo": e["memo"],
                              "amount": money(diff)})
        items.sort(key=lambda i: i["date"])
        not_itemized.append({"account_id": account, "name": ctx.data.other_accounts[account]["name"], "section": sec,
                             "amount": amount, "items": items})

    sections = []
    summary = {}
    for sec, name in SECTIONS:
        assets = defaultdict(lambda: defaultdict(list))
        for l in by_section[sec]:
            assets[l["asset_id"]][l["entry_id"]].append(l)
        rows = []
        for asset_id, sales in assets.items():
            sale_rows = []
            for entry_id, used in sales.items():
                first = used[0]
                gains = [gain_of(l) for l in used]
                sale = {"entry_id": entry_id, "date": first["occurred_on"], "account_id": first["account_id"],
                        "account": first["account"], "retirement": first["retirement"], "kind": first["kind"],
                        "payee": first["payee"], "memo": first["memo"],
                        "quantity": plain(sum((l["quantity"] for l in used), ZERO)),
                        "_proceeds": total(l["proceeds"] for l in used), "_cost": total(l["cost"] for l in used),
                        "_gain": total(gains),
                        "lots": [{"acquired_on": l["acquired_on"], "quantity": plain(l["quantity"]), "cost": money(l["cost"]),
                                  "proceeds": money(l["proceeds"]), "gain": money(gain_of(l))} for l in used]}
                if all(money(v) in (NONE, None) for v in (sale["_proceeds"], sale["_cost"], sale["_gain"])):
                    continue                                    # dust: nothing to show
                sale_rows.append(sale)
            if not sale_rows:
                continue
            first = next(iter(sales.values()))[0]
            known = [s for s in sale_rows if s["_gain"] is not None]
            gain = sum((s["_gain"] for s in known), ZERO)
            rows.append({"id": asset_id, "name": first["symbol"] or first["asset_name"] or asset_id,
                         "quantity": plain(sum((Decimal(s["quantity"]) for s in sale_rows), ZERO)),
                         "proceeds": money(sum((s["_proceeds"] for s in sale_rows if s["_proceeds"] is not None), ZERO)),
                         "cost": money(sum((s["_cost"] for s in sale_rows if s["_cost"] is not None), ZERO)),
                         "gain": money(gain), "_gain": gain, "unknown": len(sale_rows) - len(known),
                         "sales": [{**{k: v for k, v in s.items() if not k.startswith("_")}, "proceeds": money(s["_proceeds"]),
                                    "cost": money(s["_cost"]), "gain": money(s["_gain"])} for s in sale_rows]})
        rows.sort(key=lambda r: (-abs(r["_gain"]), r["name"].lower()))
        itemized_total = sum((r["_gain"] for r in rows), ZERO)
        rest_total = sum((n["amount"] for n in not_itemized if n["section"] == sec), ZERO)
        retired = sum((gain_of(l) or ZERO for l in by_section[sec] if l["retirement"]), ZERO)
        # the term's gain account, and (when they are included) retirement accounts' disposals of this term
        summary[sec] = sum((ledger_total[a] for a, x in accounts.items() if x == sec), ZERO) + retired
        for r in rows:
            r.pop("_gain")
        if rows or money(rest_total) != NONE:
            sections.append({"id": sec, "name": name, "total": money(summary[sec]), "itemized": money(itemized_total),
                             "not_itemized": money(rest_total), "assets": rows})
    other = ledger_total[account_for["retirement"]] - lots_total[account_for["retirement"]] if "retirement" in account_for else ZERO
    return {"book": ctx.book.id, "start": start, "end": end, "retirement": retirement, "has_retirement": has_retirement,
            "summary": {"short": money(summary["short"]), "long": money(summary["long"]), "unknown": money(summary["unknown"]),
                        "total": money(sum(summary.values(), ZERO) + other)},
            "sections": sections,
            "not_itemized": [{**n, "amount": money(n["amount"])} for n in sorted(not_itemized, key=lambda n: n["name"].lower())]}
