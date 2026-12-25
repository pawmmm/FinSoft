"""MCP tools for invoices and bills: list them, record one the owner issued or received, record its payment (an entry
that files the income or expense on the day the money moves), link a payment already in the books, void one issued by
mistake. Tools are thin: every rule lives in ``documents.service``."""

from typing import Annotated, Any, Literal

from mcp.server.fastmcp.exceptions import ToolError
from pydantic import BaseModel, Field

from ..accounting.service import AccountingError
from ..ledger.store import LedgerError

DAY = r"^\d{4}-\d{2}-\d{2}$"
Book = Annotated[str, Field(description="A book id from whoami")]


class DocumentLineIn(BaseModel):
    description: str = Field(description="What the line is for, as the document shows it", min_length=1, max_length=300)
    amount: str = Field(description="US dollars, positive, e.g. \"250.00\"; exact decimals are kept")
    account_id: str = Field(description="Where it is filed when paid (accounts_list): an invoice's income category, a bill's "
                                        "expense category, or a liability or asset the payment settles")


class DocumentIn(BaseModel):
    kind: Literal["invoice", "bill"] = Field(description="invoice: the owner billed someone; bill: the owner was billed")
    number: str = Field(description="The document's number (a bill's as the supplier gave it)", min_length=1, max_length=40)
    counterparty: str = Field(description="Who is billed (invoice) or who billed (bill)", min_length=1, max_length=120)
    issued_on: str = Field(description="The day it was issued (YYYY-MM-DD)", pattern=DAY)
    due_on: str | None = Field(None, description="When payment is due (YYYY-MM-DD), if set", pattern=DAY)
    memo: str | None = Field(None, description="What it is", max_length=500)
    note: str | None = Field(None, description="Why: the evidence or the owner's decision it follows", max_length=1000)
    lines: list[DocumentLineIn] = Field(description="1 to 49 lines; the total is their sum", min_length=1, max_length=49)


def register(server, caller_for, documents):
    def run(call):
        try:
            return call()
        except (AccountingError, LedgerError, ValueError) as error:
            raise ToolError(str(error)) from None

    @server.tool(name="documents_list", description=(
        "Invoices (what a book billed others: money it is owed) and bills (what it was billed: money it owes) in the approved "
        "books, newest first, each with its lines, what is paid and still owed (status open, partly_paid, paid or void; "
        "overdue past its due date) and the payment entries. On a cash basis an unpaid document is in no balance or statement."))
    def documents_list(book: Annotated[str | None, Field(description="One book id from whoami; default: every approved book")] = None,
                       kind: Annotated[Literal["invoice", "bill"] | None, Field(description="Only invoices or only bills")] = None,
                       status: Annotated[Literal["all", "open", "paid", "void"], Field(description="open: open or partly paid")] = "all"
                       ) -> dict[str, Any]:
        caller = caller_for("documents_list")
        caller.require("books:read")
        return run(lambda: {"documents": documents.list(caller.books, book and caller.book(book), kind, status)})

    @server.tool(name="document_issue", description=(
        "Record an invoice the owner issued or a bill it received, with its lines and where each is filed when paid. Nothing "
        "is posted (cash basis): the books change when it is paid (document_pay). Each company records its own side: a bill "
        "one company sends another is that company's invoice and the other's bill. The same number and content again is "
        "unchanged. Use dry_run first."))
    def document_issue(book: Book, document: Annotated[DocumentIn, Field(description="The invoice or bill")],
                       entity_id: Annotated[str | None, Field(description="The owner, when the book combines several")] = None,
                       dry_run: Annotated[bool, Field(description="Check and preview only")] = False) -> dict[str, Any]:
        caller = caller_for("document_issue")
        caller.require("entries:write")
        return run(lambda: documents.create(caller.books, caller.book(book), document.model_dump(), caller.actor, dry_run, entity_id))

    @server.tool(name="document_pay", description=(
        "Record an invoice's or bill's payment: posts an entry on the day the money moved, with the money account (a bank, "
        "card, cash or clearing account of the document's owner) on one side and the document's lines on the other (an "
        "invoice's income, a bill's expense). Default amount: what is still owed; less pays each line in proportion. A line "
        "on a bank-fed account is matched by the bank feed when the bank reports it. Use dry_run first."))
    def document_pay(document_id: Annotated[str, Field(description="The document id from documents_list")],
                     paid_on: Annotated[str, Field(description="The day the money moved (YYYY-MM-DD)", pattern=DAY)],
                     account_id: Annotated[str, Field(description="The account the money went into (invoice) or out of (bill)")],
                     amount: Annotated[str | None, Field(description="US dollars, positive; default: what is still owed")] = None,
                     memo: Annotated[str | None, Field(description="The entry's memo", max_length=500)] = None,
                     dry_run: Annotated[bool, Field(description="Check and preview only")] = False) -> dict[str, Any]:
        caller = caller_for("document_pay")
        caller.require("entries:write")
        return run(lambda: documents.pay(caller.books, document_id, paid_on, account_id, caller.actor, amount, memo, dry_run))

    @server.tool(name="document_link_payment", description=(
        "Mark an entry already in the books (a deposit or payment the bank feed or a question filed) as an invoice's or "
        "bill's payment, for an amount (default: what is still owed). The entry is not changed. Use dry_run first."))
    def document_link_payment(document_id: Annotated[str, Field(description="The document id")],
                              entry_id: Annotated[str, Field(description="The entry that paid it")],
                              amount: Annotated[str | None, Field(description="US dollars, positive; default: what is still owed")] = None,
                              dry_run: Annotated[bool, Field(description="Check and preview only")] = False) -> dict[str, Any]:
        caller = caller_for("document_link_payment")
        caller.require("entries:write")
        return run(lambda: documents.link_payment(caller.books, document_id, entry_id, caller.actor, amount, dry_run))

    @server.tool(name="document_void", description=(
        "Void an invoice or bill recorded by mistake (kept, marked void). One with a payment in the books is not voided: "
        "void the payment's entry first. Use dry_run first."))
    def document_void(document_id: Annotated[str, Field(description="The document id")],
                      reason: Annotated[str, Field(description="Why (kept in the history)", min_length=3, max_length=500)],
                      dry_run: Annotated[bool, Field(description="Check and preview only")] = False) -> dict[str, Any]:
        caller = caller_for("document_void")
        caller.require("entries:write")
        return run(lambda: documents.void(caller.books, document_id, reason, caller.actor, dry_run))
