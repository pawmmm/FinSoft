"""The app's side of property values (HTTP transport only): the owner records a value by hand on the account page."""

from fastapi import HTTPException, Path, Request
from pydantic import BaseModel, ConfigDict, Field

from ..security.auth import actor
from .service import PropertyError

ID = r"^[A-Za-z0-9_-]{1,40}$"


class ValueInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: str = Field(..., max_length=20)
    as_of: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    source: str = Field("Owner", min_length=1, max_length=60)
    method: str = Field("judgement", pattern="^(estimate|appraisal|sale|judgement)$")
    url: str | None = Field(None, max_length=500)


def install(app, property_values, books):
    @app.post("/api/v1/books/{book_id}/accounts/{account_id}/value")
    def set_value(value: ValueInput, request: Request, book_id: str = Path(..., pattern=ID), account_id: str = Path(..., pattern=ID)):
        if book_id not in {b["id"] for b in books.books()}:
            raise HTTPException(404, "Book not found")
        try:
            return property_values.set_value([book_id], account_id, value.value, value.source, actor(request), as_of=value.as_of,
                                             method=value.method, url=value.url or None, origin="manual", review=False)
        except PropertyError as error:
            raise HTTPException(422, str(error)) from None
