"""The app's view of purchases (HTTP transport only): a book's submitted orders and what became of their payments."""

from fastapi import HTTPException, Query

ID = r"^[A-Za-z0-9_-]{1,40}$"


def install(app, purchases, books):
    @app.get("/api/v1/purchases")
    def listing(book: str = Query(..., pattern=ID), since: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$")):
        if book not in {b["id"] for b in books.books()}:
            raise HTTPException(404, "Book not found")
        return {"purchases": purchases.status([book], since=since, limit=500)}
