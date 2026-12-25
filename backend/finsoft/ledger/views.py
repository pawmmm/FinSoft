"""Registers: an account's entries from the ledger of record (read-only)."""

from decimal import Decimal


def register(ledger, account_id, page=1, search=None, page_size=100, entry=None):
    """Entries that touch an account, newest first: the account's lines, and for each line what it was
    posted against (a category, another account, or the account a transfer went to). ``entry``: the page that holds
    this entry instead of ``page`` (``focus`` names it when it is there)."""
    db = ledger.connect()
    try:
        account = db.execute("""SELECT a.id, a.name, a.subtype AS kind, a.entity_id AS owner_id, a.custody, a.type, a.retirement,
                                         a.is_financial
                                FROM accounts a WHERE a.id = ? AND a.is_financial = 1""", (account_id,)).fetchone()
        if account is None:
            raise KeyError(account_id)
        like = f"%{search}%" if search else None
        where = """FROM entries e WHERE e.status = 'posted' AND e.id IN (SELECT entry_id FROM lines WHERE account_id = ?
                   AND NOT (role IN ('value', 'cost') AND quantity = '0'))
                   AND (? IS NULL OR e.payee LIKE ? OR e.memo LIKE ? OR e.note LIKE ? OR e.description LIKE ? OR e.id IN (
                        SELECT l.entry_id FROM lines l JOIN accounts c ON c.id = l.account_id
                        WHERE c.is_financial = 0 AND c.name LIKE ?))"""
        args = (account_id, like, like, like, like, like, like)
        total = db.execute(f"SELECT count(*) {where}", args).fetchone()[0]
        focus = None
        if entry is not None:
            row = db.execute(f"SELECT e.occurred_on, coalesce(e.occurred_at, '') AS at, e.rowid AS r {where} AND e.id = ?",
                             args + (entry,)).fetchone()
            if row is not None:
                before = db.execute(f"""SELECT count(*) {where} AND (e.occurred_on > ? OR (e.occurred_on = ? AND
                    (coalesce(e.occurred_at, '') > ? OR (coalesce(e.occurred_at, '') = ? AND e.rowid > ?))))""",
                                    args + (row[0], row[0], row[1], row[1], row[2])).fetchone()[0]
                page, focus = before // page_size + 1, entry
        entries = [dict(r) for r in db.execute(
            f"SELECT e.* {where} ORDER BY e.occurred_on DESC, coalesce(e.occurred_at, '') DESC, e.rowid DESC LIMIT ? OFFSET ?",
            args + (page_size, (page - 1) * page_size))]
        if not entries:
            return {"account": dict(account), "total": total, "page": page, "page_size": page_size, "focus": focus,
                    "transactions": [], "addresses": []}
        marks = ",".join("?" * len(entries))
        lines = [dict(r) for r in db.execute(f"""
            SELECT l.*, CASE WHEN p.name IS NULL OR a.is_financial = 1 THEN a.name ELSE p.name || ': ' || a.name END AS account_name,
                   a.is_financial, a.subtype, s.symbol, s.name AS asset_name
            FROM lines l JOIN accounts a ON a.id = l.account_id LEFT JOIN accounts p ON p.id = a.parent_id
            LEFT JOIN assets s ON s.id = l.asset_id
            WHERE l.entry_id IN ({marks}) ORDER BY l.entry_id, l.position""", [e["id"] for e in entries])]
        links = {e["link_id"] for e in entries if e["link_id"]}
        linked = {}
        if links:
            for link, entry_id, name in db.execute(f"""SELECT e.link_id, e.id, a.name FROM entries e JOIN lines l ON l.entry_id = e.id
                    JOIN accounts a ON a.id = l.account_id WHERE e.link_id IN ({','.join('?' * len(links))}) AND a.is_financial = 1
                    AND a.id != ? AND e.status = 'posted'""", list(links) + [account_id]):
                linked.setdefault(link, {}).setdefault(entry_id, set()).add(name)
        reliefs = dict(db.execute(f"SELECT entry_id, count(*) FROM reliefs WHERE account_id = ? AND entry_id IN ({marks}) "
                                  "GROUP BY entry_id", [account_id] + [e["id"] for e in entries]))
        closed = (db.execute("SELECT closed_through FROM periods WHERE entity_id = ?", (account["owner_id"],)).fetchone() or [None])[0]
        by_entry = {}
        for line in lines:
            by_entry.setdefault(line["entry_id"], []).append(line)

        def part(l, e):
            """What a counter line is: a category, or a transfer (another account, or — through Transfers in transit —
            the account on the linked entry)."""
            amount = str(-Decimal(l["amount"]))                # as this account sees it
            if l["is_financial"]:
                return {"line_id": l["id"], "category": None, "transfer_account": l["account_name"], "amount": amount}
            if l["subtype"] == "in_transit":
                names = sorted(set().union(*linked.get(e["link_id"], {}).values())) if e["link_id"] else []
                return {"line_id": l["id"], "category": None, "transfer_account": ", ".join(names) or "Transfers in transit",
                        "amount": amount}
            return {"line_id": l["id"], "category": l["account_name"], "transfer_account": None, "amount": amount}

        for e in entries:
            mine = [l for l in by_entry[e["id"]] if l["account_id"] == account_id
                    and not (l["role"] in ("value", "cost") and l["quantity"] == "0")]
            others = [l for l in by_entry[e["id"]] if l["account_id"] != account_id]
            e["lots"] = reliefs.get(e["id"], 0)
            usd = all(l["asset_id"] in (None, "USD") for l in by_entry[e["id"]])
            e["editable"] = bool(usd and not e["lots"])           # filed years too
            e["filed"] = bool(closed and e["occurred_on"] <= closed)
            # pair each of the account's lines with what it was posted against: one line takes every counter line (a
            # split); several lines (a split recorded line by line) each take the counter line of the opposite amount
            parts = {}
            if len(mine) == 1:
                parts[mine[0]["id"]] = [part(l, e) for l in others]
            else:
                free = list(others)
                for m in mine:
                    match = next((o for o in free if usd and Decimal(o["amount"]) == -Decimal(m["amount"])), None)
                    if match is not None:
                        free.remove(match)
                        parts[m["id"]] = [part(match, e)]
                    else:
                        parts[m["id"]] = []
                if free:                                  # what could not be paired is shown on the first line
                    parts[mine[0]["id"]] += [part(o, e) for o in free]
            e["legs"] = []
            for l in mine:
                ps = parts.get(l["id"], [])
                cats = [p["category"] for p in ps if p["category"]]
                transfers = [p["transfer_account"] for p in ps if p["transfer_account"]]
                e["legs"].append({
                    "id": l["id"], "asset_id": l["asset_id"], "symbol": l["symbol"], "asset_name": l["asset_name"],
                    "decimals": None, "quantity": l["quantity"], "amount_usd": None if l["asset_id"] not in (None, "USD") and
                    Decimal(l["amount"]) == 0 else l["amount"], "role": l["role"],
                    "category": ", ".join(cats) if cats and not transfers else None,
                    "transfer_account": ", ".join(transfers) if transfers else None,
                    "parts": ps if e["editable"] else [],
                    "investment_action": l["action"], "memo": l["memo"], "cleared": l["cleared"], "network": l["network"]})
        addresses = {}
        for network, address in db.execute("SELECT network, address FROM account_addresses WHERE account_id = ? ORDER BY rowid", (account_id,)):
            addresses.setdefault(address, set()).add(network)
        return {"account": {**dict(account), "role": "primary"}, "total": total, "page": page, "page_size": page_size, "focus": focus,
                "transactions": entries, "addresses": [{"address": a, "networks": sorted(n)} for a, n in addresses.items()]}
    finally:
        db.close()
