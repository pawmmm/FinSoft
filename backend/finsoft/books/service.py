"""Builds book contexts from the ledger of record and caches them until the ledger or the day changes."""

import threading
from decimal import Decimal
from datetime import date

from ..ledger import read
from .categories import categories
from .context import BookContext
from .groupings import account_list, account_tree
from .reports import REPORTS
from .settings import Book, load_settings
from .snapshots import snapshot
from . import capital_gains, networth_change, statements
from .valuation import CompanyEquityValuer


class BooksService:
    def __init__(self, ledger, today=None):
        """``ledger``: a ``ledger.read.LedgerFile``."""
        self.ledger = ledger
        self.today = today or (lambda: date.today().isoformat())
        self._lock = threading.Lock()
        self._cache = {}

    def books(self):
        """Books with at least one account."""
        return [{k: b[k] for k in ("id", "name", "kind", "owners")} for b in read.books(self.ledger) if b["has_accounts"]]

    def _context(self, book_id):
        """Callers hold the lock: contexts fill their caches lazily."""
        found = next((b for b in read.books(self.ledger) if b["id"] == book_id), None)
        if found is None:
            raise KeyError(book_id)
        key = (self.ledger.revision(), book_id, self.today())
        if key not in self._cache:
            book = Book(found["id"], found["name"], found["kind"], tuple(found["owners"]))
            settings = load_settings(read.settings(self.ledger, "books_view", {}))
            data = read.load_book(self.ledger, list(book.owners))
            valuers = self._companies(book, data, settings)
            self._cache = {k: v for k, v in self._cache.items() if k[0] == key[0] and k[2] == key[2]}
            self._cache[key] = BookContext(book, data, settings, self.today(), valuers)
        return self._cache[key]

    def _companies(self, book, data, settings):
        """Companies the book's owners own (ledger setting ``company_ownership``: {book: {company book: share}}): each
        becomes one account of the book, under Property, worth the owners' share of the company's net worth."""
        owned = (read.settings(self.ledger, "company_ownership", {}) or {}).get(book.id) or {}
        valuers = {}
        for company_id, share in owned.items():
            found = next((b for b in read.books(self.ledger) if b["id"] == company_id), None)
            if found is None or company_id == book.id:
                continue
            company = Book(found["id"], found["name"], found["kind"], tuple(found["owners"]))
            ctx = BookContext(company, read.load_book(self.ledger, list(company.owners)), settings, self.today())
            account = {"id": f"company:{company_id}", "name": found["name"], "kind": "company_equity", "type": "asset",
                       "owner_id": book.owners[0] if book.owners else None, "owner": book.name, "custody": None, "is_closed": 0,
                       "is_hidden": 0, "placement": "property/assets", "asset_class": None, "secured_by": None, "opened_on": None,
                       "retirement": 0, "parent_id": None, "company_book": company_id, "share": str(share)}
            data.accounts.append(account)
            valuers[account["id"]] = CompanyEquityValuer(account, ctx, Decimal(str(share)), self.today())
        return valuers

    def run(self, book_id, view):
        with self._lock:
            return view(self._context(book_id))

    def tree(self, book_id):
        return self.run(book_id, account_tree)

    def accounts(self, book_id):
        return self.run(book_id, account_list)

    def snapshot(self, book_id, account_id):
        return self.run(book_id, lambda ctx: snapshot(ctx, account_id))

    def report(self, book_id, report_id, **params):
        rep = REPORTS[report_id]                            # KeyError: unknown report
        out = self.run(book_id, lambda ctx: rep.build(ctx, **params))
        return {"id": rep.id, "title": rep.title, "book": book_id, **out}

    def categories(self, book_id, year=None):
        return self.run(book_id, lambda ctx: categories(ctx, year))

    # ---- statements ----------------------------------------------------------------------
    def income_expense(self, book_id, start, end):
        return self.run(book_id, lambda ctx: statements.income_expense(ctx, start, end))

    def saved_reports(self, book_id):
        """The book's saved reports (ledger setting ``saved_reports``), in the order they were added."""
        if not any(b["id"] == book_id for b in read.books(self.ledger)):
            raise KeyError(book_id)
        return (read.settings(self.ledger, "saved_reports", {}) or {}).get(book_id) or []

    def saved_report(self, book_id, report_id, start, end, exclude=()):
        report = next(r for r in self.saved_reports(book_id) if r["id"] == report_id)    # StopIteration: unknown
        return self.run(book_id, lambda ctx: statements.saved_report(ctx, report, start, end, exclude))

    def category_groups(self, book_id, accounts, start, end):
        return self.run(book_id, lambda ctx: statements.groups(ctx, self.ledger, accounts, start, end))

    def category_transactions(self, book_id, accounts, start, end, key=None, blank=False):
        return self.run(book_id, lambda ctx: statements.transactions(ctx, self.ledger, accounts, start, end, key, blank))

    def profit_and_loss(self, book_id, start, end):
        return self.run(book_id, lambda ctx: statements.profit_and_loss(ctx, start, end))

    def balance_sheet(self, book_id, day):
        return self.run(book_id, lambda ctx: statements.balance_sheet(ctx, self.ledger, day))

    def trial_balance(self, book_id, day):
        return self.run(book_id, lambda ctx: statements.trial_balance(ctx, self.ledger, day))

    def net_worth_change(self, book_id, start, end):
        return self.run(book_id, lambda ctx: networth_change.net_worth_change(ctx, self.ledger, start, end))

    def net_worth_transfers(self, book_id, counter, start, end):
        return self.run(book_id, lambda ctx: networth_change.transfers(ctx, self.ledger, counter, start, end))

    def capital_gains(self, book_id, start, end, retirement=False):
        return self.run(book_id, lambda ctx: capital_gains.capital_gains(ctx, self.ledger, start, end, retirement))
