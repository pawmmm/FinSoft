"""A book's working context: its accounts, their placement and valuers, and cached valuations."""

from decimal import Decimal
from functools import cached_property

from .classify import CRYPTO_WALLETS, Classifier
from .valuation import AccountValuer, merge, month_ends


def money(value):
    if value is None:
        return None
    text = f"{value:.2f}"
    return "0.00" if text == "-0.00" else text


def plain(value):
    """Exact decimal as a plain string (no exponent)."""
    if value is None:
        return None
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


class BookContext:
    ROLLUP_NAMES = {CRYPTO_WALLETS: "Crypto Wallets"}

    def __init__(self, book, data, settings, as_of, valuers=None):
        """``valuers``: account id → valuer for accounts not valued from this book's ledger lines (a company the
        owners own, valued from the company's book)."""
        self.book, self.data, self.settings, self.as_of = book, data, settings, as_of
        self.classifier = Classifier(settings)
        self.accounts = {a["id"]: a for a in data.accounts}
        self.placements = {a["id"]: self.classifier.place(a) for a in data.accounts}
        self.valuers = {a["id"]: (valuers or {}).get(a["id"]) or AccountValuer(a, data, as_of) for a in data.accounts}

    # ---- accounts ------------------------------------------------------------------------
    @property
    def primary(self):
        """The book's financial accounts."""
        return self.data.accounts

    def members(self, account_id):
        """Accounts behind an id: itself, or every account in a roll-up."""
        if account_id in self.ROLLUP_NAMES:
            return [a for a in self.primary if self.placements[a["id"]].rollup == account_id]
        if account_id not in self.accounts:
            raise KeyError(account_id)
        return [self.accounts[account_id]]

    # ---- values --------------------------------------------------------------------------
    def holdings(self, account_id, day=None):
        held = []
        for h in self.valuers[account_id].holdings(day or self.as_of):
            h.accounts = (account_id,)
            held.append(h)
        return held

    def merged_holdings(self, account_ids, day=None):
        return merge([h for a in account_ids for h in self.holdings(a, day)])

    @cached_property
    def current(self):
        return {a: v.valuations([self.as_of])[0] for a, v in self.valuers.items()}

    @cached_property
    def months(self):
        """Month-end days from the first movement through the as-of day."""
        first = min([moves[0].day for moves in self.data.movements.values() if moves]
                    + [p.invested_on for positions in self.data.private.values() for p in positions], default=self.as_of)
        return month_ends(first, self.as_of)

    @cached_property
    def monthly(self):
        return {a: v.valuations(self.months) for a, v in self.valuers.items()}

    def balance(self, account_ids):
        total, unpriced = Decimal(0), []
        for a in account_ids:
            v = self.current[a]
            total += v.value or 0
            unpriced += v.unpriced
        return total, tuple(sorted(set(unpriced)))
