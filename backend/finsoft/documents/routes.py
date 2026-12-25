"""The app's view of invoices and bills (HTTP transport only): a book's documents, what each is for and what is paid."""

from fastapi import HTTPException, Query

from .service import DocumentError

ID = r"^[A-Za-z0-9_-]{1,40}$"


def install(app, documents, books):
    @app.get("/api/v1/documents")
    def listing(book: str = Query(..., pattern=ID), kind: str | None = Query(None, pattern=r"^(invoice|bill)$"),
                status: str | None = Query(None, pattern=r"^(all|open|paid|void)$")):
        if book not in {b["id"] for b in books.books()}:
            raise HTTPException(404, "Book not found")
        try:
            return {"documents": documents.list([book], book, kind, status)}
        except DocumentError as error:
            raise HTTPException(422, str(error)) from None
