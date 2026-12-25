"""Read model of the ledger of record: what the books, registers and connections show. The only SQL
on the read side; every query opens the ledger read-only."""

import json
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from . import store

STABLE = {"USDC", "USDT", "DAI", "BUSD", "GUSD", "FDUSD", "USD"}   # valued at face
# how many days old a price may be, by grade: a market close up to 9 days before the day (10 closes), a
# valuation-only price up to 179, a recorded price (the owner's own trades, an earlier program's quotes) up to 45
MAX_AGE = {"market": 9, "valuation": 179, "recorded": 45}


class LedgerUnavailable(RuntimeError):
    pass


class LedgerFile:
    """The ledger database file; opens read-only connections and tells when it changed."""

    def __init__(self, path):
        self.path = Path(path)

    def connect(self):
        if not self.path.exists():
            raise LedgerUnavailable("The ledger has not been created yet")
        return store.connect(self.path, readonly=True)

    def revision(self):
        """Changes whenever anything is posted or edited (every write is in the audit log)."""
        db = self.connect()
        try:
            return db.execute("SELECT coalesce(max(id), 0) FROM audit_log").fetchone()[0]
        finally:
            db.close()


@dataclass(frozen=True)
class Asset:
    id: str
    kind: str
    symbol: str | None
    name: str | None


@dataclass(frozen=True)
class Movement:
    day: str
    asset_id: str
    quantity: Decimal
    network: str | None


class Prices:
    """Prices by asset: securities at their latest price; coins at the market close, else a valuation-only
    price, else a recorded price, each within its MAX_AGE; stablecoins at face value."""

    def __init__(self, rows):
        series = defaultdict(lambda: defaultdict(list))
        for asset, at, price, source, grade in rows:
            series[asset][grade].append((at[:10], price, source))
        self.series = {a: {g: (tuple(d for d, _, _ in sorted(v)), tuple(sorted(v))) for g, v in grades.items()}
                       for a, grades in series.items()}

    def _latest(self, asset, grade, day, max_age=None):
        days, rows = self.series.get(asset, {}).get(grade, ((), ()))
        i = bisect_right(days, day)
        if not i:
            return None
        d, price, source = rows[i - 1]
        if max_age is not None and d < (date.fromisoformat(day) - timedelta(days=max_age)).isoformat():
            return None
        return Decimal(price), d, source

    def price(self, asset, day):
        """(price, price day, source) or (None, None, None)."""
        if asset.kind == "currency":
            return Decimal(1), day, "USD"
        if asset.kind == "security":
            best = None
            for grade in self.series.get(asset.id, {}):
                found = self._latest(asset.id, grade, day)
                if found and (best is None or found[1] > best[1]):
                    best = found
            return best if best else (None, None, None)
        if (asset.symbol or asset.id) in STABLE:
            return Decimal(1), day, "stablecoin face value"
        for grade in ("market", "valuation", "recorded"):
            found = self._latest(asset.id, grade, day, MAX_AGE[grade])
            if found:
                return found[0], found[1], found[2] if grade == "recorded" else f"{found[2]} daily close"
        return None, None, None


@dataclass
class BookData:
    accounts: list                       # financial accounts of the book's entities (dicts)
    movements: dict                      # account id -> [Movement] by day
    assets: dict                         # asset id -> Asset
    lots: dict                           # (account id, asset id) -> [(quantity, cost or None)]
    prices: Prices
    categories: list                     # (day, category account id, amount) — category lines
    category_accounts: dict              # id -> {id, name, type, parent_id, entity_id}
    addresses: dict = field(default_factory=dict)
    last_day: dict = field(default_factory=dict)      # account id -> last entry day
    private: dict = field(default_factory=dict)       # account id -> [private.Position]: accounts valued by their positions
    private_cash: frozenset = frozenset()             # of those, accounts whose ledger cash is real cash held (setting private_ledger_cash)
    other_lines: list = field(default_factory=list)      # (day, account id, amount) — lines on other_accounts
    other_accounts: dict = field(default_factory=dict)   # id -> {id, name, type, subtype, parent_id, entity_id}: income and
                                                         # expense accounts FinSoft names (realized gains, crypto income, fees, …)


def books(ledger):
    db = ledger.connect()
    try:
        out = []
        for b in db.execute("SELECT * FROM books ORDER BY position, name"):
            entities = [r[0] for r in db.execute("SELECT entity_id FROM book_entities WHERE book_id = ? ORDER BY rowid", (b["id"],))]
            present = db.execute(f"SELECT count(*) FROM accounts WHERE is_financial = 1 AND entity_id IN ({','.join('?' * len(entities))})",
                                 entities).fetchone()[0] if entities else 0
            out.append({"id": b["id"], "name": b["name"], "kind": b["kind"], "owners": entities, "has_accounts": bool(present)})
        return out
    finally:
        db.close()


def load_book(ledger, entities):
    db = ledger.connect()
    try:
        marks = ",".join("?" * len(entities))
        accounts = [dict(r) for r in db.execute(f"""
            SELECT a.id, a.name, a.subtype AS kind, a.type, a.entity_id AS owner_id, e.name AS owner, e.kind AS owner_kind,
                   a.custody, a.closed_on IS NOT NULL AS is_closed, a.is_hidden, a.placement, a.asset_class, a.secured_by,
                   a.opened_on, a.retirement, a.parent_id
            FROM accounts a JOIN entities e ON e.id = a.entity_id
            WHERE a.is_financial = 1 AND a.entity_id IN ({marks}) ORDER BY a.name COLLATE NOCASE""", entities)]
        ids = [a["id"] for a in accounts]
        movements, last_day = defaultdict(list), {}
        if ids:
            id_marks = ",".join("?" * len(ids))
            for account, day, asset, qty, network in db.execute(f"""
                    SELECT l.account_id, e.occurred_on, l.asset_id, l.quantity, l.network FROM lines l JOIN entries e ON e.id = l.entry_id
                    WHERE l.account_id IN ({id_marks}) AND l.asset_id IS NOT NULL AND e.status = 'posted'
                    ORDER BY e.occurred_on, e.rowid, l.position""", ids):
                last_day[account] = day
                if qty not in (None, "0"):
                    movements[account].append(Movement(day, asset, Decimal(qty), network))
        assets = {r["id"]: Asset(r["id"], r["kind"], r["symbol"], r["name"]) for r in db.execute(
            "SELECT id, kind, symbol, name FROM assets WHERE excluded IS NULL")}
        lots = defaultdict(list)
        for account, asset, qty, cost in db.execute(f"SELECT account_id, asset_id, quantity, cost FROM lots WHERE account_id IN "
                                                     f"(SELECT id FROM accounts WHERE entity_id IN ({marks}))", entities):
            lots[(account, asset)].append((Decimal(qty), None if cost is None else Decimal(cost)))
        prices = Prices(db.execute("SELECT asset_id, at, price, source, grade FROM prices"))
        category_accounts = {r["id"]: dict(r) for r in db.execute(
            f"SELECT id, name, type, subtype, parent_id, entity_id, catch_all, report_line FROM accounts WHERE subtype = 'category' AND entity_id IN ({marks})",
            entities)}
        categories = []
        if category_accounts:
            cat_marks = ",".join("?" * len(category_accounts))
            categories = [(d, a, Decimal(amt)) for d, a, amt in db.execute(f"""
                SELECT e.occurred_on, l.account_id, l.amount FROM lines l JOIN entries e ON e.id = l.entry_id
                WHERE l.account_id IN ({cat_marks}) AND e.status = 'posted'""", list(category_accounts))]
        other_accounts = {r["id"]: dict(r) for r in db.execute(
            f"SELECT id, name, type, subtype, parent_id, entity_id, report_line, system_key FROM accounts WHERE type IN ('income', 'expense') "
            f"AND coalesce(subtype, '') != 'category' AND entity_id IN ({marks})", entities)}
        other_lines = []
        if other_accounts:
            other_lines = [(d, a, Decimal(amt)) for d, a, amt in db.execute(f"""
                SELECT e.occurred_on, l.account_id, l.amount FROM lines l JOIN entries e ON e.id = l.entry_id
                WHERE l.account_id IN ({','.join('?' * len(other_accounts))}) AND e.status = 'posted'""", list(other_accounts))]
        addresses = defaultdict(dict)
        for account, network, address in db.execute(
                f"SELECT account_id, network, address FROM account_addresses WHERE account_id IN "
                f"(SELECT id FROM accounts WHERE entity_id IN ({marks})) ORDER BY rowid", entities):
            addresses[account].setdefault(address, []).append(network)
        from . import private
        return BookData(accounts, dict(movements), assets, dict(lots), prices, categories, category_accounts,
                        {a: [{"address": k, "networks": sorted(set(v))} for k, v in m.items()] for a, m in addresses.items()},
                        last_day, private.load(db, ids),
                        frozenset(json.loads((db.execute("SELECT value FROM settings WHERE name = 'private_ledger_cash'").fetchone()
                                               or ["[]"])[0])),
                        other_lines, other_accounts)
    finally:
        db.close()


def settings(ledger, name, default=None):
    import json
    db = ledger.connect()
    try:
        row = db.execute("SELECT value FROM settings WHERE name = ?", (name,)).fetchone()
        return json.loads(row[0]) if row else default
    finally:
        db.close()
