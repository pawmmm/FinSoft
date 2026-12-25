"""The account tree: groups → sub-groups → accounts, with balances on the as-of day."""

from .context import money
from .taxonomy import GROUPS


def account_entry(ctx, account):
    value, unpriced = ctx.balance([account["id"]])
    return {"id": account["id"], "name": account["name"], "kind": account["kind"], "owner": account["owner"],
            "closed": bool(account["is_closed"]), "balance": money(value), "unpriced": list(unpriced),
            "_value": value}


def account_list(ctx):
    """Every financial account of the book (active or not) for the Accounts page: name, owner, kind, where it sits,
    balance, and its marks (active, retirement)."""
    out = []
    for account in ctx.primary:
        placement = ctx.placements[account["id"]]
        value, unpriced = ctx.balance([account["id"]])
        out.append({"id": account["id"], "name": account["name"], "kind": account["kind"], "owner": account["owner"],
                    "group": placement.group, "subgroup": placement.subgroup, "balance": money(value), "unpriced": list(unpriced),
                    "active": not (account.get("is_hidden") or account.get("is_closed")), "retirement": bool(account.get("retirement"))})
    order = {(g.id, sub.id): (i, j) for i, g in enumerate(GROUPS) for j, sub in enumerate(g.subgroups)}
    out.sort(key=lambda a: (not a["active"], order.get((a["group"], a["subgroup"]), (9, 9)), a["name"].lower()))
    return {"accounts": out, "groups": [{"id": g.id, "name": g.name, "subgroups": [{"id": sub.id, "name": sub.name} for sub in g.subgroups]}
                                        for g in GROUPS]}


def account_tree(ctx):
    """Every active account (an account marked inactive on the Accounts page is left out — its balance still counts);
    roll-ups (Crypto Wallets) are one entry whose members are listed as hidden children, and an account whose parent
    sits in the same place (accumulated depreciation under the equipment it belongs to) is listed under its parent,
    whose balance then includes it."""
    by_subgroup, inactive = {}, {}
    for account in ctx.primary:
        if account.get("is_hidden") or account.get("is_closed"):
            path = ctx.placements[account["id"]].path  # inactive (closed): not listed, its balance still counts
            inactive[path] = inactive.get(path, 0) + ctx.balance([account["id"]])[0]
            continue
        placement = ctx.placements[account["id"]]
        entry = account_entry(ctx, account)
        bucket = by_subgroup.setdefault(placement.path, {"accounts": [], "rollups": {}})
        if placement.rollup:
            bucket["rollups"].setdefault(placement.rollup, []).append(entry)
        else:
            bucket["accounts"].append(entry)
    groups, net = [], 0
    for group in GROUPS:
        subs, group_total = [], 0
        for sub in group.subgroups:
            bucket = by_subgroup.get(f"{group.id}/{sub.id}", {"accounts": [], "rollups": {}})
            accounts = nest(ctx, bucket["accounts"])
            for rollup_id, members in bucket["rollups"].items():
                value = sum(m["_value"] for m in members)
                accounts.append({"id": rollup_id, "name": ctx.ROLLUP_NAMES[rollup_id], "kind": "rollup",
                                 "owner": None, "closed": False, "balance": money(value),
                                 "unpriced": sorted({u for m in members for u in m["unpriced"]}), "_value": value,
                                 "children": sorted((m for m in members if m["_value"] != 0 or m["unpriced"]),
                                                    key=lambda m: -abs(m["_value"]))})
            accounts.sort(key=lambda a: (a["kind"] == "rollup", a["name"].lower()))
            total = sum(a["_value"] for a in accounts) + inactive.get(f"{group.id}/{sub.id}", 0)
            group_total += total
            subs.append({"id": sub.id, "name": sub.name, "balance": money(total), "accounts": accounts})
        net += group_total
        groups.append({"id": group.id, "name": group.name, "balance": money(group_total), "subgroups": subs})
    strip(groups)
    return {"book": ctx.book.id, "as_of": ctx.as_of, "net_worth": money(net), "groups": groups}


def nest(ctx, entries):
    """Entries with their parent among them move under it (one level); the parent's balance includes them."""
    by_id = {e["id"]: e for e in entries}
    parent_of = lambda e: (ctx.accounts.get(e["id"]) or {}).get("parent_id")
    top = []
    for e in entries:
        parent = by_id.get(parent_of(e))
        if parent is not None and parent is not e and parent_of(parent) not in by_id:
            parent.setdefault("children", []).append(e)
        else:
            top.append(e)
    for e in top:
        if e.get("children"):
            e["own_balance"] = e["balance"]                   # the parent account alone (the equipment's cost)
            e["_value"] += sum(c["_value"] for c in e["children"])
            e["balance"] = money(e["_value"])
            e["unpriced"] = sorted(set(e["unpriced"]) | {u for c in e["children"] for u in c["unpriced"]})
            e["children"].sort(key=lambda c: c["name"].lower())
    return top


def strip(node):
    """Drop internal fields before the tree leaves the service."""
    if isinstance(node, list):
        for item in node:
            strip(item)
    elif isinstance(node, dict):
        node.pop("_value", None)
        for value in node.values():
            if isinstance(value, (list, dict)):
                strip(value)
