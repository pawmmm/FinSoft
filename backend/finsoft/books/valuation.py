"""Holdings and values of accounts on any day, from the ledger of record.

An account's position in each asset is the running sum of its lines' quantities; a holding is
valued at the asset's price on the day (see ``ledger.read.Prices``); its cost basis is the cost of
its open lots when they account for the whole position. Holdings without a price are reported,
never counted as zero."""

from bisect import bisect_right
from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext

from ..ledger.assets import display

ZERO = Decimal(0)
PRECISION = 60
DUST_UNITS = Decimal("1E-20")      # residues far below any asset's smallest unit are not holdings
KIND = {"currency": "cash", "security": "security", "crypto": "crypto", "nft": "crypto", "property": "security"}


@dataclass
class Holding:
    asset_id: str
    symbol: str | None
    name: str | None
    kind: str                         # 'cash', 'security' or 'crypto'
    units: Decimal
    price: Decimal | None
    price_day: str | None
    price_source: str | None
    basis: Decimal | None = None      # None when unknown or not tracked on that day
    accounts: tuple[str, ...] = ()

    @property
    def value(self):
        return None if self.price is None else self.units * self.price


@dataclass
class Valuation:
    value: Decimal | None
    unpriced: tuple[str, ...] = ()


def month_ends(first_day, as_of):
    """Month ends from first_day's month through the month before as_of, then as_of itself."""
    y, m = int(first_day[:4]), int(first_day[5:7])
    end = date.fromisoformat(as_of)
    days = []
    while (y, m) < (end.year, end.month):
        days.append(date(y, m, monthrange(y, m)[1]).isoformat())
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return days + [as_of]


class AccountValuer:
    def __init__(self, account, data, as_of):
        self.account, self.data, self.as_of = account, data, as_of
        self.moves = data.movements.get(account["id"], [])
        self.days = [m.day for m in self.moves]
        self._cache = {}

    def positions(self, day):
        """Units per asset after every line on or before the day."""
        n = bisect_right(self.days, day)
        if n not in self._cache:
            start = max((k for k in self._cache if k <= n), default=0)
            pos = dict(self._cache.get(start, {}))
            with localcontext() as ctx:
                ctx.prec = PRECISION
                for m in self.moves[start:n]:
                    pos[m.asset_id] = pos.get(m.asset_id, ZERO) + m.quantity
            self._cache[n] = pos
        return dict(self._cache[n])

    def basis(self, asset_id, units):
        lots = self.data.lots.get((self.account["id"], asset_id))
        if not lots or any(cost is None for _, cost in lots):
            return None
        with localcontext() as ctx:
            ctx.prec = PRECISION
            if sum((q for q, _ in lots), ZERO) != units:
                return None
            return sum((cost for _, cost in lots), ZERO)

    def holdings(self, day):
        positions = self.data.private.get(self.account["id"])
        if positions:                               # valued by its private positions (its lines carry cost and cash flows)
            return self.position_holdings(positions, day)
        held = []
        for asset_id, units in sorted(self.positions(day).items()):
            asset = self.data.assets.get(asset_id)
            if asset is None or units == 0 or (asset.kind != "currency" and abs(units) < DUST_UNITS):
                continue
            price, price_day, source = self.data.prices.price(asset, day)
            if asset.kind in ("crypto", "nft"):
                symbol, name = display(asset_id) or (asset.symbol or asset_id, asset.name or asset.symbol or asset_id)
            else:
                symbol, name = asset.symbol, asset.name or asset.symbol or asset_id
            held.append(Holding(asset_id, symbol, name, KIND[asset.kind], units, price, price_day,
                                source if price is not None else None,
                                self.basis(asset_id, units) if day == self.as_of and asset.kind != "currency" else None))
        return held

    def position_holdings(self, positions, day):
        held = []
        if self.account["id"] in self.data.private_cash:      # cash held at the platform (or payouts not yet assigned)
            for asset_id, units in sorted(self.positions(day).items()):
                asset = self.data.assets.get(asset_id)
                if asset is not None and asset.kind == "currency" and units != 0:
                    held.append(Holding(asset_id, asset.symbol, "Cash and payouts not yet assigned to investments", "cash", units,
                                        Decimal(1), day, "ledger"))
        for p in positions:
            mark = p.mark_on(day)
            if mark is None or (mark.value == 0 and p.status != "active" and (p.exited_on or mark.as_of) <= day):
                continue                            # not yet invested, or exited (its value is in the distributions)
            held.append(Holding(f"position:{p.id}", None, p.name, "security", Decimal(1), mark.value, mark.as_of, mark.method,
                                p.invested if day == self.as_of else None))
        return held

    def chains(self, day):
        """asset → [(chain, units)] for coins held on the day; nothing for accounts at a broker."""
        if self.account.get("custody") == "broker":
            return {}
        moved = defaultdict(list)
        for m in self.moves[:bisect_right(self.days, day)]:
            asset = self.data.assets.get(m.asset_id)
            if asset is not None and asset.kind == "crypto":
                moved[m.asset_id].append((m.network, m.quantity))
        return {a: split_by_chain(q, moved[a]) for a, q in self.positions(day).items()
                if q != 0 and a in moved and abs(q) >= DUST_UNITS}

    def valuations(self, days):
        out = []
        for day in days:
            held = self.holdings(day)
            with localcontext() as ctx:
                ctx.prec = PRECISION
                value = sum((h.value for h in held if h.price is not None), ZERO)
            out.append(Valuation(value, tuple(h.symbol or h.asset_id for h in held if h.price is None)))
        return out


class CompanyEquityValuer:
    """A company the book's owners own, as one holding: their share of the company's net worth (every account of the
    company's book, valued as in that book) on any day."""

    def __init__(self, account, company, share, as_of):
        self.account, self.company, self.share, self.as_of = account, company, share, as_of

    def valuations(self, days):
        per_account = [v.valuations(days) for v in self.company.valuers.values()]
        out = []
        for i in range(len(days)):
            with localcontext() as ctx:
                ctx.prec = PRECISION
                total = sum((vals[i].value or ZERO for vals in per_account), ZERO)
            unpriced = tuple(sorted({u for vals in per_account for u in vals[i].unpriced}))
            out.append(Valuation(total * self.share, unpriced))
        return out

    def holdings(self, day):
        value = self.valuations([day])[0].value
        return [Holding(self.account["id"], None, self.account["name"], "security", Decimal(1), value, day,
                        f"{self.company.book.name} books ({self.share * 100:g}% owned)")] if value else []

    def chains(self, day):
        return {}


# A difference between a coin's units and its chain movements this small (relative) stays with the largest chain.
CHAIN_DUST = Decimal("0.005")


def split_by_chain(coin_units, movements):
    """Split a coin's units across the chains its movements were on.

    ``movements``: (chain, units) for every movement of the coin up to the day. Each chain gets the net
    units moved on it (all of it when every movement is on one chain); a remainder the chains do not
    explain is kept as chain None, except dust, which stays with the largest chain. Returns
    [(chain, units)], summing to ``coin_units``."""
    with localcontext() as ctx:
        ctx.prec = PRECISION
        net = defaultdict(lambda: ZERO)
        for chain, units in movements:
            if chain:
                net[chain] += units
        if len(net) == 1:
            return [(next(iter(net)), coin_units)]
        parts = {c: u for c, u in net.items() if u > 0}
        if not parts:
            return [(None, coin_units)]
        if len(parts) == 1:
            return [(next(iter(parts)), coin_units)]
        rest = coin_units - sum(parts.values(), ZERO)
        largest = max(parts, key=parts.get)
        if abs(rest) <= abs(coin_units) * CHAIN_DUST:
            parts[largest] += rest
        elif rest > 0:
            parts[None] = rest
        else:
            return [(None, coin_units)]
        return sorted(parts.items(), key=lambda p: -p[1])


def merge(holdings):
    """Combine holdings of the same asset across accounts (exact sums; basis known only if all are)."""
    out = {}
    with localcontext() as ctx:
        ctx.prec = PRECISION
        for h in holdings:
            if h.asset_id not in out:
                out[h.asset_id] = Holding(h.asset_id, h.symbol, h.name, h.kind, h.units, h.price, h.price_day,
                                          h.price_source, h.basis, h.accounts)
                continue
            m = out[h.asset_id]
            m.units += h.units
            m.basis = None if m.basis is None or h.basis is None else m.basis + h.basis
            m.accounts = m.accounts + h.accounts
            if m.price is None:
                m.price, m.price_day, m.price_source = h.price, h.price_day, h.price_source
    return [h for h in out.values() if h.units != 0]
