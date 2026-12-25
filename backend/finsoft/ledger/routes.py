"""HTTP transport for the ledger of record: registers and edits. Requests are authorized by
``security/auth.py``; edits are logged under the signed-in user."""

import re

from fastapi import HTTPException, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from . import views
from .read import LedgerUnavailable
from ..security.auth import actor
from .store import LedgerError

ID = r"^[A-Za-z0-9:._-]{1,80}$"


class NameInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field("", max_length=200)


class CounterInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_id: str = Field(..., pattern=ID)
    target_id: str = Field(..., pattern=ID)
    line_id: str | None = Field(None, pattern=ID)


class TextInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    payee: str | None = Field(None, max_length=200)
    memo: str | None = Field(None, max_length=500)


class ActiveInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    active: bool


class HomeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    widgets: list[str] | None = Field(..., max_length=20)


class SavedReportInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(..., max_length=200)
    categories: list[str] = Field(..., min_length=1, max_length=200)


class ReportLineInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    line: str | None = Field(..., max_length=40)


class CatchAllInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    catch_all: bool


class RetirementInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    retirement: bool


class BookInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(None, max_length=200)
    entities: list[str] | None = Field(None, max_length=20)


def install(app, ledger, editor, after_catch_all=None):
    def guarded(call):
        try:
            return call()
        except KeyError:
            raise HTTPException(404, "Not found") from None
        except LedgerError as error:
            raise HTTPException(422, str(error)) from None
        except LedgerUnavailable as error:
            raise HTTPException(503, str(error)) from None

    @app.get("/api/v1/ledger/accounts/{account_id}/transactions")
    def register(account_id: str = Path(..., pattern=ID), page: int = Query(1, ge=1),
                 search: str | None = Query(None, max_length=200), entry: str | None = Query(None, pattern=ID)):
        """``entry``: the page holding that entry (the register opened from a report)."""
        return guarded(lambda: views.register(ledger, account_id, page, search or None, entry=entry))

    @app.post("/api/v1/ledger/accounts/{account_id}/name")
    def rename(value: NameInput, request: Request, account_id: str = Path(..., pattern=ID)):
        """Rename a financial account or a category."""
        return guarded(lambda: {"id": account_id, "name": editor.as_actor(actor(request)).rename_account(account_id, value.name)})

    @app.put("/api/v1/ledger/entries/{entry_id}/counter")
    def change_counter(value: CounterInput, request: Request, entry_id: str = Path(..., pattern=ID)):
        """Change a transaction's category or the account it moved to or from (seen from ``account_id``)."""
        return guarded(lambda: editor.as_actor(actor(request)).change_counter(entry_id, value.account_id, value.target_id,
                                                                                      value.line_id))

    @app.put("/api/v1/ledger/entries/{entry_id}/text")
    def set_text(value: TextInput, request: Request, entry_id: str = Path(..., pattern=ID)):
        return guarded(lambda: editor.as_actor(actor(request)).set_text(entry_id, value.payee, value.memo))

    @app.put("/api/v1/ledger/accounts/{account_id}/active")
    def active(value: ActiveInput, request: Request, account_id: str = Path(..., pattern=ID)):
        """Mark an account active, or inactive (closed: left out of the account lists, kept in the books)."""
        return guard_active(request, account_id, value.active)

    def guard_active(request, account_id, value):
        return guarded(lambda: {"id": account_id, "active": editor.as_actor(actor(request)).set_active(account_id, value)})

    @app.put("/api/v1/ledger/accounts/{account_id}/retirement")
    def retirement(value: RetirementInput, request: Request, account_id: str = Path(..., pattern=ID)):
        """Mark an account as a retirement account (its gains and income are not taxed as they happen) or not."""
        return guarded(lambda: {"id": account_id, "retirement": editor.as_actor(actor(request)).set_retirement(account_id, value.retirement)})

    @app.put("/api/v1/ledger/accounts/{account_id}/report-line")
    def report_line(value: ReportLineInput, request: Request, account_id: str = Path(..., pattern=ID)):
        """Where an account appears on the company statements (``books.taxonomy.REPORT_LINES``); null for its default."""
        return guarded(lambda: {"id": account_id, "line": editor.as_actor(actor(request)).set_report_line(account_id, value.line)})

    @app.put("/api/v1/ledger/accounts/{account_id}/catch-all")
    def catch_all(value: CatchAllInput, request: Request, account_id: str = Path(..., pattern=ID)):
        """Mark a category as a catch-all or not; charges filed there are re-filed by submitted orders without asking."""
        out = guarded(lambda: {"id": account_id, "catch_all": editor.as_actor(actor(request)).set_catch_all(account_id, value.catch_all)})
        if after_catch_all is not None:
            after_catch_all()
        return out

    @app.put("/api/v1/books/{book_id}/home")
    def set_home(value: HomeInput, request: Request, book_id: str = Path(..., pattern=ID)):
        """Which sections the book's Home page shows, in order; null for the default of the book's kind."""
        if value.widgets is not None and any(not re.fullmatch(r"[a-z0-9-]{1,40}", w) for w in value.widgets):
            raise HTTPException(422, "Unknown Home section")
        return guarded(lambda: {"id": book_id, "widgets": editor.as_actor(actor(request)).set_home(book_id, value.widgets)})

    def saved_report(request, book_id, report_id, value):
        if any(not re.fullmatch(ID, c) for c in value.categories):
            raise HTTPException(422, "Invalid category")
        return guarded(lambda: editor.as_actor(actor(request)).save_report(book_id, report_id, value.title, value.categories))

    @app.post("/api/v1/books/{book_id}/saved-reports")
    def add_saved_report(value: SavedReportInput, request: Request, book_id: str = Path(..., pattern=ID)):
        """Save a report of the book: a title and the income and expense categories it adds up."""
        return saved_report(request, book_id, None, value)

    @app.put("/api/v1/books/{book_id}/saved-reports/{report_id}")
    def change_saved_report(value: SavedReportInput, request: Request, book_id: str = Path(..., pattern=ID),
                            report_id: str = Path(..., pattern=ID)):
        return saved_report(request, book_id, report_id, value)

    @app.delete("/api/v1/books/{book_id}/saved-reports/{report_id}")
    def delete_saved_report(request: Request, book_id: str = Path(..., pattern=ID), report_id: str = Path(..., pattern=ID)):
        return guarded(lambda: {"id": editor.as_actor(actor(request)).delete_report(book_id, report_id), "deleted": True})

    @app.put("/api/v1/books/{book_id}")
    def update_book(value: BookInput, request: Request, book_id: str = Path(..., pattern=ID)):
        guarded(lambda: editor.as_actor(actor(request)).update_book(book_id, value.name, value.entities))
        return {"id": book_id}
