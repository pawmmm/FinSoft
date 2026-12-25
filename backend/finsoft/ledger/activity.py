"""Read model for statements: income and expense lines with their transaction's payee, and every account's balance on a
day. Read-only, like the rest of the read side; amounts stay exact decimals."""

from decimal import Decimal


def category_lines(ledger, account_ids, start, end, payee=None, blank_payee=False):
    """Posted lines on the given income and expense accounts dated ``start``..``end`` (inclusive), each with its
    transaction's date, payee and memo, the financial accounts the transaction moved (a card, a bank, a wallet; the
    first one's id as ``account_id``) and what it disposed of (``assets``: the assets whose lots it relieved, else the
    assets that left a financial account). ``payee`` (or ``blank_payee``: transactions without one) keeps one payee's
    transactions."""
    if not account_ids:
        return []
    db = ledger.connect()
    try:
        marks = ",".join("?" * len(account_ids))
        where = ""
        args = list(account_ids) + [start, end]
        if blank_payee:
            where = "AND coalesce(trim(e.payee), '') = ''"
        elif payee is not None:
            where = "AND trim(e.payee) = ?"
            args.append(payee)
        rows = db.execute(f"""
            SELECT e.id AS entry_id, l.id AS line_id, e.occurred_on, e.payee, coalesce(l.memo, e.memo) AS memo,
                   l.account_id AS category_id, l.amount,
                   (SELECT group_concat(name, ', ') FROM (SELECT DISTINCT a.name FROM lines f JOIN accounts a ON a.id = f.account_id
                     WHERE f.entry_id = e.id AND a.is_financial = 1 ORDER BY a.name)) AS accounts,
                   (SELECT f.account_id FROM lines f JOIN accounts a ON a.id = f.account_id
                     WHERE f.entry_id = e.id AND a.is_financial = 1 ORDER BY f.position, f.rowid LIMIT 1) AS account_id,
                   coalesce(
                     (SELECT group_concat(label, ', ') FROM (SELECT DISTINCT coalesce(s.symbol, s.name, r.asset_id) AS label
                       FROM reliefs r LEFT JOIN assets s ON s.id = r.asset_id WHERE r.entry_id = e.id ORDER BY label)),
                     (SELECT group_concat(label, ', ') FROM (SELECT DISTINCT coalesce(s.symbol, s.name, f.asset_id) AS label
                       FROM lines f JOIN accounts a ON a.id = f.account_id LEFT JOIN assets s ON s.id = f.asset_id
                       WHERE f.entry_id = e.id AND a.is_financial = 1 AND f.asset_id IS NOT NULL AND f.asset_id != 'USD'
                       AND f.quantity LIKE '-%' ORDER BY label))) AS assets
            FROM lines l JOIN entries e ON e.id = l.entry_id
            WHERE l.account_id IN ({marks}) AND e.status = 'posted' AND e.occurred_on BETWEEN ? AND ? {where}
            ORDER BY e.occurred_on, coalesce(e.occurred_at, ''), e.rowid, l.position""", args)
        return [{**dict(r), "payee": (r["payee"] or "").strip() or None, "amount": Decimal(r["amount"])} for r in rows]
    finally:
        db.close()


def balances(ledger, entities, day, fiscal_start):
    """Every account of the entities with what was posted to it through ``day``, as exact decimals. Income and expense
    accounts are split at ``fiscal_start`` (the first day of the fiscal year ``day`` falls in): ``before`` (earlier
    years, carried in retained earnings) and ``year`` (this fiscal year to ``day``)."""
    db = ledger.connect()
    try:
        marks = ",".join("?" * len(entities))
        accounts = {r["id"]: {**dict(r), "total": Decimal(0), "before": Decimal(0), "year": Decimal(0)} for r in db.execute(f"""
            SELECT id, name, type, subtype, parent_id, entity_id, is_financial, report_line,
                   closed_on IS NOT NULL OR is_hidden AS inactive
            FROM accounts WHERE entity_id IN ({marks})""", entities)}
        for account_id, occurred_on, amount in db.execute(f"""
                SELECT l.account_id, e.occurred_on, l.amount FROM lines l JOIN entries e ON e.id = l.entry_id
                JOIN accounts a ON a.id = l.account_id
                WHERE a.entity_id IN ({marks}) AND e.status = 'posted' AND e.occurred_on <= ?""", list(entities) + [day]):
            a = accounts[account_id]
            value = Decimal(amount)
            a["total"] += value
            a["year" if occurred_on >= fiscal_start else "before"] += value
        return accounts
    finally:
        db.close()


def fiscal_year_starts(ledger, entities):
    """Each entity's fiscal year start, 'MM-DD'."""
    db = ledger.connect()
    try:
        marks = ",".join("?" * len(entities))
        return dict(db.execute(f"SELECT id, fiscal_year_start FROM entities WHERE id IN ({marks})", entities).fetchall())
    finally:
        db.close()


def counter_lines(ledger, financial_ids, after, end, counter=None):
    """What moved value into or out of the given financial accounts without a category, in the days after ``after``
    through ``end``: the lines of their transactions on accounts that are neither financial nor income or expense
    (opening balances, owner contributions and draws, transfers in transit, clearing accounts, …), each with its
    transaction's date, payee and memo, and the first of the given accounts it touched (``account_id``). ``counter``
    keeps one such account's lines."""
    if not financial_ids:
        return []
    db = ledger.connect()
    try:
        marks = ",".join("?" * len(financial_ids))
        args = list(financial_ids) * 2 + [after, end]          # the SELECT's sub-query, the WHERE's, the days
        where = ""
        if counter is not None:
            where = "AND c.id = ?"
            args.append(counter)
        rows = db.execute(f"""
            SELECT e.id AS entry_id, l.id AS line_id, e.occurred_on, e.payee, coalesce(l.memo, e.memo) AS memo, l.amount,
                   c.id AS counter_id, CASE WHEN p.name IS NULL THEN c.name ELSE p.name || ': ' || c.name END AS counter,
                   (SELECT name FROM entities WHERE id = c.entity_id) AS entity,
                   (SELECT f.account_id FROM lines f WHERE f.entry_id = e.id AND f.account_id IN ({marks})
                     ORDER BY f.position, f.rowid LIMIT 1) AS account_id
            FROM lines l JOIN entries e ON e.id = l.entry_id JOIN accounts c ON c.id = l.account_id
            LEFT JOIN accounts p ON p.id = c.parent_id
            WHERE e.id IN (SELECT entry_id FROM lines WHERE account_id IN ({marks})) AND e.status = 'posted'
              AND e.occurred_on > ? AND e.occurred_on <= ? AND c.is_financial = 0 AND c.type NOT IN ('income', 'expense')
              {where}
            ORDER BY e.occurred_on, coalesce(e.occurred_at, ''), e.rowid, l.position""", args)
        return [{**dict(r), "payee": (r["payee"] or "").strip() or None, "amount": Decimal(r["amount"])} for r in rows]
    finally:
        db.close()


def disposals(ledger, entities, start, end):
    """The lots relieved by the entities' transactions dated ``start``..``end``: what was sold (or otherwise disposed
    of) from which account, when the lot was acquired, its quantity, cost and proceeds (exact; None when unknown), term
    and kind, with the transaction's date, payee and memo and whether the account is a retirement account."""
    db = ledger.connect()
    try:
        marks = ",".join("?" * len(entities))
        rows = db.execute(f"""
            SELECT r.id, r.entry_id, e.occurred_on, e.payee, e.memo, r.account_id, a.name AS account, a.retirement,
                   r.asset_id, s.symbol, s.name AS asset_name, r.quantity, r.acquired_on, r.cost, r.proceeds, r.term, r.kind
            FROM reliefs r JOIN entries e ON e.id = r.entry_id JOIN accounts a ON a.id = r.account_id
            LEFT JOIN assets s ON s.id = r.asset_id
            WHERE a.entity_id IN ({marks}) AND e.status = 'posted' AND e.occurred_on BETWEEN ? AND ?
            ORDER BY e.occurred_on, coalesce(e.occurred_at, ''), e.rowid, r.acquired_on, r.rowid""", list(entities) + [start, end])
        dec = lambda v: None if v is None else Decimal(v)
        return [{**dict(r), "retirement": bool(r["retirement"]), "quantity": Decimal(r["quantity"]), "cost": dec(r["cost"]),
                 "proceeds": dec(r["proceeds"])} for r in rows]
    finally:
        db.close()


def gain_lines(ledger, account_ids, start, end):
    """Posted lines on the given gain accounts dated ``start``..``end``, with their transaction's date, payee and memo."""
    if not account_ids:
        return []
    db = ledger.connect()
    try:
        marks = ",".join("?" * len(account_ids))
        rows = db.execute(f"""
            SELECT e.id AS entry_id, e.occurred_on, e.payee, coalesce(l.memo, e.memo) AS memo, l.account_id, l.amount
            FROM lines l JOIN entries e ON e.id = l.entry_id
            WHERE l.account_id IN ({marks}) AND e.status = 'posted' AND e.occurred_on BETWEEN ? AND ?
            ORDER BY e.occurred_on, e.rowid""", list(account_ids) + [start, end])
        return [{**dict(r), "amount": Decimal(r["amount"])} for r in rows]
    finally:
        db.close()
