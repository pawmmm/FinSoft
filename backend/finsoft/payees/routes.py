"""The app's view of payees (HTTP transport only): a book's payees with their aliases, the bank wording no payee is
known for yet, and the owner's changes — create, rename, merge, add or remove an alias — each logged under the user."""

from fastapi import HTTPException, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from ..security.auth import actor
from .service import PayeeError

ID = r"^[A-Za-z0-9_-]{1,40}$"


class NameInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    book: str = Field(pattern=ID)
    name: str = Field(min_length=1, max_length=120)


class MergeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    book: str = Field(pattern=ID)
    into: str = Field(pattern=ID)


class AliasInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    book: str = Field(pattern=ID)
    pattern: str = Field(min_length=1, max_length=200)
    kind: str = Field("text", pattern=r"^(text|merchant)$")
    memo: str | None = Field(None, max_length=200)


class BookInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    book: str = Field(pattern=ID)


def install(app, payees, books):
    def book_of(book):
        if book not in {b["id"] for b in books.books()}:
            raise HTTPException(404, "Book not found")
        return [book]

    def guarded(call):
        try:
            return call()
        except PayeeError as error:
            raise HTTPException(422, str(error)) from None
        except KeyError:
            raise HTTPException(404, "Not found") from None

    @app.get("/api/v1/payees")
    def listing(book: str = Query(..., pattern=ID), q: str | None = Query(None, max_length=80),
                limit: int = Query(500, ge=1, le=1000)):
        return guarded(lambda: payees.list(book_of(book), q, limit))

    @app.get("/api/v1/payees/unresolved")
    def unresolved(book: str = Query(..., pattern=ID), limit: int = Query(100, ge=1, le=500)):
        return guarded(lambda: payees.unresolved(book_of(book), limit))

    @app.post("/api/v1/payees")
    def create(value: NameInput, request: Request):
        return guarded(lambda: payees.create(book_of(value.book), value.name, actor(request)))

    @app.put("/api/v1/payees/{payee_id}")
    def rename(value: NameInput, request: Request, payee_id: str = Path(..., pattern=ID)):
        return guarded(lambda: payees.rename(book_of(value.book), payee_id, value.name, actor(request)))

    @app.post("/api/v1/payees/{payee_id}/merge")
    def merge(value: MergeInput, request: Request, payee_id: str = Path(..., pattern=ID)):
        return guarded(lambda: payees.merge(book_of(value.book), payee_id, value.into, actor(request)))

    @app.post("/api/v1/payees/{payee_id}/aliases")
    def add_alias(value: AliasInput, request: Request, payee_id: str = Path(..., pattern=ID)):
        return guarded(lambda: payees.add_alias(book_of(value.book), payee_id, value.pattern, actor(request), value.kind, value.memo))

    @app.post("/api/v1/payees/aliases/{alias_id}/remove")
    def remove_alias(value: BookInput, request: Request, alias_id: str = Path(..., pattern=ID)):
        return guarded(lambda: payees.remove_alias(book_of(value.book), alias_id, actor(request)))
