"""HTTP transport for books: validation and error mapping only."""

import re

from fastapi import HTTPException, Path, Query

from ..ledger import read
from .reports import REPORTS
from .service import BooksService

ID = r"^[A-Za-z0-9:._-]{1,80}$"
DAY = r"^\d{4}-\d{2}-\d{2}$"


def install(app, service: BooksService):
    def guard(call, missing="Not found"):
        try:
            return call()
        except KeyError:
            raise HTTPException(status_code=404, detail=missing) from None

    @app.get("/api/v1/books")
    def books():
        return {"books": service.books()}

    @app.get("/api/v1/books/{book_id}/accounts")
    def account_tree(book_id: str):
        return guard(lambda: service.tree(book_id), "Book not found")

    @app.get("/api/v1/books/{book_id}/account-list")
    def account_list(book_id: str):
        return guard(lambda: service.accounts(book_id), "Book not found")

    @app.get("/api/v1/books/{book_id}/accounts/{account_id}/snapshot")
    def account_snapshot(book_id: str, account_id: str = Path(..., pattern=ID)):
        return guard(lambda: service.snapshot(book_id, account_id), "Account not found")

    @app.get("/api/v1/books/{book_id}/categories")
    def book_categories(book_id: str, year: str | None = Query(None, pattern=r"^\d{4}$")):
        return guard(lambda: service.categories(book_id, year), "Book not found")

    @app.get("/api/v1/books/{book_id}/home")
    def home(book_id: str = Path(..., pattern=ID)):
        """The sections the book's Home page shows, in order, or null for the default of its kind."""
        if not any(b["id"] == book_id for b in service.books()):
            raise HTTPException(status_code=404, detail="Book not found")
        return {"widgets": (read.settings(service.ledger, "home_widgets", {}) or {}).get(book_id)}

    @app.get("/api/v1/books/{book_id}/reports")
    def reports(book_id: str):
        return {"reports": [{"id": r.id, "title": r.title} for r in REPORTS.values()]}

    @app.get("/api/v1/books/{book_id}/reports/{report_id}")
    def report(book_id: str, report_id: str, months: int | None = Query(None, ge=0, le=1200)):
        params = {} if months is None or report_id not in ("net-worth-by-month", "income-vs-expenses") else {"months": months}
        return guard(lambda: service.report(book_id, report_id, **params), "Report not found")

    def statement(call, missing="Book not found"):
        try:
            return guard(call, missing)
        except ValueError as error:                     # a day that is not a date, a period that ends before it starts
            raise HTTPException(status_code=422, detail=str(error) or "Invalid date") from None

    @app.get("/api/v1/books/{book_id}/statements/income-expense")
    def income_expense(book_id: str = Path(..., pattern=ID), start: str = Query(..., pattern=DAY),
                       end: str = Query(..., pattern=DAY)):
        return statement(lambda: service.income_expense(book_id, start, end))

    @app.get("/api/v1/books/{book_id}/statements/income-expense/groups")
    def income_expense_groups(book_id: str = Path(..., pattern=ID), start: str = Query(..., pattern=DAY),
                              end: str = Query(..., pattern=DAY),
                              account: list[str] = Query(..., min_length=1, max_length=500)):
        """The categories' amounts by payee, or by asset for capital gains."""
        check_ids(account)
        return statement(lambda: service.category_groups(book_id, account, start, end), "Category not found")

    @app.get("/api/v1/books/{book_id}/statements/income-expense/transactions")
    def income_expense_transactions(book_id: str = Path(..., pattern=ID), start: str = Query(..., pattern=DAY),
                                    end: str = Query(..., pattern=DAY),
                                    account: list[str] = Query(..., min_length=1, max_length=500),
                                    key: str | None = Query(None, max_length=300), blank: bool = False):
        """One group's transactions: the payee ``key`` (or ``blank=true``: no payee); for capital gains the asset ``key``
        (or ``blank=true``: no known asset)."""
        check_ids(account)
        return statement(lambda: service.category_transactions(book_id, account, start, end, None if blank else (key or "").strip(),
                                                               blank), "Category not found")

    @app.get("/api/v1/books/{book_id}/saved-reports")
    def saved_reports(book_id: str = Path(..., pattern=ID)):
        """The book's saved reports: each a title and the categories it adds up."""
        return {"reports": guard(lambda: service.saved_reports(book_id), "Book not found")}

    @app.get("/api/v1/books/{book_id}/saved-reports/{report_id}")
    def saved_report(book_id: str = Path(..., pattern=ID), report_id: str = Path(..., pattern=ID),
                     start: str = Query(..., pattern=DAY), end: str = Query(..., pattern=DAY),
                     exclude: list[str] = Query([], max_length=500)):
        """A saved report for a period: income vs. expenses kept to its categories; ``exclude`` turns parts off for
        this view (a category id, or ``<category id>:own`` for what was posted to the category itself)."""
        check_ids(exclude)

        def build():
            try:
                return service.saved_report(book_id, report_id, start, end, exclude)
            except StopIteration:
                raise KeyError(report_id) from None
        return statement(build, "Report not found")

    @app.get("/api/v1/books/{book_id}/statements/profit-and-loss")
    def profit_and_loss(book_id: str = Path(..., pattern=ID), start: str = Query(..., pattern=DAY),
                        end: str = Query(..., pattern=DAY)):
        return statement(lambda: service.profit_and_loss(book_id, start, end))

    @app.get("/api/v1/books/{book_id}/statements/net-worth-change")
    def net_worth_change(book_id: str = Path(..., pattern=ID), start: str = Query(..., pattern=DAY),
                         end: str = Query(..., pattern=DAY)):
        return statement(lambda: service.net_worth_change(book_id, start, end))

    @app.get("/api/v1/books/{book_id}/statements/net-worth-change/transfers")
    def net_worth_transfers(book_id: str = Path(..., pattern=ID), start: str = Query(..., pattern=DAY),
                            end: str = Query(..., pattern=DAY), account: str = Query(..., pattern=ID)):
        """The transactions behind one account of transfers and other."""
        return statement(lambda: service.net_worth_transfers(book_id, account, start, end))

    @app.get("/api/v1/books/{book_id}/statements/capital-gains")
    def capital_gains(book_id: str = Path(..., pattern=ID), start: str = Query(..., pattern=DAY),
                      end: str = Query(..., pattern=DAY), retirement: bool = False):
        """Realized gains by term, asset and sale; ``retirement=true`` includes retirement accounts."""
        return statement(lambda: service.capital_gains(book_id, start, end, retirement))

    @app.get("/api/v1/books/{book_id}/statements/trial-balance")
    def trial_balance(book_id: str = Path(..., pattern=ID), date: str = Query(..., pattern=DAY)):
        return statement(lambda: service.trial_balance(book_id, date))

    @app.get("/api/v1/books/{book_id}/statements/balance-sheet")
    def balance_sheet(book_id: str = Path(..., pattern=ID), date: str = Query(..., pattern=DAY)):
        return statement(lambda: service.balance_sheet(book_id, date))

    def check_ids(ids):
        if any(not re.fullmatch(ID, a) for a in ids):
            raise HTTPException(status_code=422, detail="Invalid category")

    return service
