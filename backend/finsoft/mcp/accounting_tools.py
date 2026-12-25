"""MCP tools for an agent working as the books' accountant: read the books (chart of accounts, entries, statements,
questions, reconciliations, closed periods, the change history) and, with the owner's approval of each permission,
answer questions, post and correct entries, keep the chart of accounts, reconcile accounts and close filed years.

Tools are thin: they check the caller's permission and books and call the services (``accounting.service``,
``books.service``, ``feeds.questions``, the crypto feed's lot re-identification); every rule lives there."""

from typing import Annotated, Any, Literal

from mcp.server.fastmcp.exceptions import ToolError
from pydantic import BaseModel, Field

from ..accounting.service import ENTRY_KINDS, KINDS, AccountingError
from ..feeds.lots import METHODS
from ..feeds.questions import AnswerInput
from ..ledger.read import LedgerUnavailable
from ..ledger.store import LedgerError

SIGNS = ("Amounts are US dollars, signed: positive is a debit (an asset or expense goes up; a liability, income or equity goes "
         "down), negative a credit. Each owner's lines must add up to zero. Example: a $100 deposit to the bank for consulting "
         "is the bank +100 and the income category −100.")
DAY = r"^\d{4}-\d{2}-\d{2}$"
Book = Annotated[str, Field(description="A book id from whoami")]
OptionalBook = Annotated[str | None, Field(description="One book id from whoami; default: every approved book")]
Day = Annotated[str, Field(description="YYYY-MM-DD", pattern=DAY)]


class LineIn(BaseModel):
    account_id: str = Field(description="An account or category id from accounts_list")
    amount: str = Field(description="US dollars, signed (debit positive, credit negative), e.g. \"604.12\" or \"-604.12\"; "
                                    "exact decimals are kept")
    memo: str | None = Field(None, description="This line's memo", max_length=500)


class EntryIn(BaseModel):
    date: str = Field(description="The day it happened (YYYY-MM-DD); not in a closed year, not in the future", pattern=DAY)
    lines: list[LineIn] = Field(description="2 to 50 lines; each owner's lines add up to zero", min_length=2, max_length=50)
    payee: str | None = Field(None, description="Who was paid or paid (the register's description)", max_length=200)
    memo: str | None = Field(None, description="What it is", max_length=500)
    note: str | None = Field(None, description="Why it was entered: the evidence or the owner's decision it follows", max_length=1000)
    number: str | None = Field(None, description="A check, invoice or document number", max_length=40)
    kind: Literal[ENTRY_KINDS] = Field("journal", description="journal (default) or adjustment, payment, deposit, transfer")
    reference: str | None = Field(None, description="Your own id for this entry, so sending it again is safe (same reference and "
                                                    "content: unchanged)", max_length=80)


class LotCostIn(BaseModel):
    lot_id: str = Field(description="A lot id from entry_get's lots_created")
    cost: str = Field(description="The lot's whole cost in US dollars, e.g. \"70.55\"")


def register(server, caller_for, books, accounting, questions, engine):
    """Add the accounting tools to the FastMCP ``server``; ``caller_for(tool)`` returns the checked caller."""

    def run(call):
        try:
            return call()
        except (AccountingError, LedgerError, ValueError) as error:
            raise ToolError(str(error)) from None
        except KeyError as error:
            raise ToolError(f"Not found: {error.args[0] if error.args else ''}") from None
        except LedgerUnavailable as error:
            raise ToolError(str(error)) from None

    def book_of(caller, book):
        return caller.book(book)

    # ---- reading -----------------------------------------------------------------------------
    @server.tool(name="accounts_list", description=(
        "The chart of accounts of the approved books: every account (banks, cards, loans, receivables, fixed assets, "
        "clearing and equity accounts) and category, with its id, type, where it shows on the statements, whether it is "
        "active, and its balance on a day (book value in US dollars; debit positive, credit negative; income and expense "
        "also for the fiscal year to that day). Inactive accounts with no balance are left out unless asked for."))
    def accounts_list(book: OptionalBook = None,
                      include_inactive: Annotated[bool, Field(description="Also list inactive accounts with no balance")] = False,
                      as_of: Annotated[str | None, Field(description="Balances on this day (YYYY-MM-DD); default today")] = None,
                      type: Annotated[Literal["asset", "liability", "equity", "income", "expense"] | None,
                                      Field(description="Only this type")] = None) -> dict[str, Any]:
        caller = caller_for("accounts_list")
        caller.require("books:read")
        return run(lambda: {"accounts": accounting.accounts(caller.books, book and book_of(caller, book), include_inactive, as_of, type)})

    @server.tool(name="entries_find", description=(
        "Find entries (transactions) in the approved books, newest first, with all their lines: by account or category, "
        "dates, words in the payee, memo, note, number, transaction hash or line memos, an exact amount (either sign) or "
        "origin (e.g. \"manual\", \"feed:plaid\", \"import:quickbooks\", \"seed:*\"). Void entries only when asked. "
        "Lines on accounts of other books show as \"(another book)\"."))
    def entries_find(book: OptionalBook = None,
                     account_id: Annotated[str | None, Field(description="Only entries touching this account or category")] = None,
                     start: Annotated[str | None, Field(description="From this day (YYYY-MM-DD)")] = None,
                     end: Annotated[str | None, Field(description="Through this day (YYYY-MM-DD)")] = None,
                     search: Annotated[str | None, Field(description="Words to find", max_length=200)] = None,
                     amount: Annotated[str | None, Field(description="An exact amount, e.g. \"604.12\" (matches either sign)")] = None,
                     origin: Annotated[str | None, Field(description="An origin; end with * for a prefix", max_length=80)] = None,
                     include_void: bool = False,
                     limit: Annotated[int, Field(ge=1, le=200)] = 50,
                     offset: Annotated[int, Field(ge=0)] = 0) -> dict[str, Any]:
        caller = caller_for("entries_find")
        caller.require("books:read")
        return run(lambda: accounting.find_entries(caller.books, book and book_of(caller, book), account_id, start, end, search, amount,
                                                   origin, include_void, limit, offset))

    @server.tool(name="entry_get", description=(
        "One entry in full: its lines, whether it is in a filed (closed) year, the lots it disposed of and created (coins and "
        "securities), the bank transaction behind it, the question that posted it, and its history (who posted or changed it)."))
    def entry_get(entry_id: Annotated[str, Field(description="The entry id")]) -> dict[str, Any]:
        caller = caller_for("entry_get")
        caller.require("books:read")
        return run(lambda: accounting.get_entry(caller.books, entry_id))

    @server.tool(name="statement_profit_and_loss", description=(
        "A book's profit and loss for a period, laid out like an accountant's (income, cost of goods sold, expenses, other "
        "income and expenses), each line with its accounts."))
    def statement_profit_and_loss(book: Book, start: Day, end: Day) -> dict[str, Any]:
        caller = caller_for("statement_profit_and_loss")
        caller.require("books:read")
        return run(lambda: books.profit_and_loss(book_of(caller, book), start, end))

    @server.tool(name="statement_balance_sheet", description=(
        "A book's balance sheet on a day at book value: assets, liabilities and equity (with retained earnings and this "
        "fiscal year's net income)."))
    def statement_balance_sheet(book: Book, date: Day) -> dict[str, Any]:
        caller = caller_for("statement_balance_sheet")
        caller.require("books:read")
        return run(lambda: books.balance_sheet(book_of(caller, book), date))

    @server.tool(name="statement_trial_balance", description=(
        "A book's trial balance on a day: every account's balance as a debit or credit (income and expenses for the fiscal "
        "year to the day; earlier years' net income as one line), and whether debits equal credits. Each row's \"exact\" "
        "is the unrounded amount."))
    def statement_trial_balance(book: Book, date: Day) -> dict[str, Any]:
        caller = caller_for("statement_trial_balance")
        caller.require("books:read")
        return run(lambda: books.trial_balance(book_of(caller, book), date))

    @server.tool(name="statement_capital_gains", description=(
        "A book's realized capital gains for a period, lot by lot: short-term, long-term and basis unknown, by asset and sale, "
        "with what each gain account holds that its lots do not explain."))
    def statement_capital_gains(book: Book, start: Day, end: Day,
                                retirement: Annotated[bool, Field(description="Include retirement accounts")] = False) -> dict[str, Any]:
        caller = caller_for("statement_capital_gains")
        caller.require("books:read")
        return run(lambda: books.capital_gains(book_of(caller, book), start, end, retirement))

    @server.tool(name="questions_list", description=(
        "Questions FinSoft is asking about the approved books (bank and card transactions, crypto movements, prices, property "
        "values, purchases), newest first, each with the answers it can take (options), FinSoft's suggestion and, for bank "
        "transactions, entries already in the books it may be. Answer with question_answer."))
    def questions_list(book: OptionalBook = None,
                       status: Literal["open", "answered", "dismissed"] = "open") -> dict[str, Any]:
        caller = caller_for("questions_list")
        caller.require("books:read")
        chosen = [book_of(caller, book)] if book else caller.books
        def read():
            seen, out = set(), []
            for b in chosen:
                for q in questions.list(status, b):
                    if q["id"] not in seen:
                        seen.add(q["id"])
                        out.append(q)
            out.sort(key=lambda q: q["occurred_at"] or "", reverse=True)
            return {"questions": out}
        return run(read)

    @server.tool(name="reconciliation_status", description=(
        "Where an account stands against a statement: its reconciled balance, its balance in the books on the statement day, "
        "the last reconciliation, and the lines through that day not yet reconciled (cleared means the bank feed matched it)."))
    def reconciliation_status(account_id: Annotated[str, Field(description="A bank, card or loan account id")],
                              statement_date: Day) -> dict[str, Any]:
        caller = caller_for("reconciliation_status")
        caller.require("books:read")
        return run(lambda: accounting.reconciliation(caller.books, account_id, statement_date))

    @server.tool(name="periods_list", description=(
        "Each owner of the approved books with its fiscal year start, accounting basis (cash or accrual) and the day its "
        "books are closed through (filed years: nothing can be posted there)."))
    def periods_list() -> dict[str, Any]:
        caller = caller_for("periods_list")
        caller.require("books:read")
        return run(lambda: {"owners": accounting.periods(caller.books)})

    @server.tool(name="changes_list", description=(
        "The change history of the approved books' entries and accounts, newest first: postings, voids, moved lines, answers, "
        "renames, reconciliations, closed periods — who did it and when."))
    def changes_list(since: Annotated[str | None, Field(description="From this day (YYYY-MM-DD)")] = None,
                     actor: Annotated[str | None, Field(description="Only this actor, e.g. \"mcp:Claude Code\" or \"owner\"")] = None,
                     limit: Annotated[int, Field(ge=1, le=500)] = 100) -> dict[str, Any]:
        caller = caller_for("changes_list")
        caller.require("books:read")
        return run(lambda: {"changes": accounting.changes(caller.books, since, actor, limit)})

    # ---- questions ---------------------------------------------------------------------------
    @server.tool(name="question_answer", description=(
        "Answer a question as the owner would on the Questions page: an action from its options, with what that action needs "
        "(a category_id or new_category, an account_id, splits with amounts, a payee, a price…). always=true also files "
        "future transactions like it the same way. Only answer what the owner decided."))
    def question_answer(question_id: Annotated[str, Field(description="The question id from questions_list")],
                        answer: Annotated[AnswerInput, Field(description="The answer")]) -> dict[str, Any]:
        caller = caller_for("question_answer")
        caller.require("questions:write")
        def write():
            owners = questions.book_of(question_id)
            if not owners or not owners & set(caller.books):
                raise ToolError(f"No question {question_id!r} in the books this connection may use")
            result = questions.answer(question_id, answer.model_dump(exclude_none=True), caller.actor)
            return result if isinstance(result, dict) else {"result": result}
        return run(write)

    # ---- entries -----------------------------------------------------------------------------
    @server.tool(name="entry_post", description=(
        "Post a balanced journal entry in US dollars: adjustments, reclassifications, accruals, depreciation, income from "
        "a fund's K-1, a bill or invoice paid, an owner's contribution or draw. " + SIGNS + " Use dry_run first to check it "
        "and see each account's balance afterwards. Coins and securities are not entered here (they move through the feeds). "
        "A line on a bank-fed account is matched by the bank feed when the bank reports the same amount within a few days."))
    def entry_post(entry: Annotated[EntryIn, Field(description="The entry")],
                   dry_run: Annotated[bool, Field(description="Check and preview only; post nothing")] = False) -> dict[str, Any]:
        caller = caller_for("entry_post")
        caller.require("entries:write")
        return run(lambda: accounting.post_entry(caller.books, entry.model_dump(), caller.actor, dry_run))

    @server.tool(name="entry_void", description=(
        "Void an entry with the reason (it is kept, marked void; lots it used are given back). Give the corrected entry as "
        "replacement to swap it in one step; an entry that records a bank transaction can only be replaced, with the same "
        "amount on the bank account. Entries in closed years, and the crypto and exchange feeds' records, cannot be voided. "
        "Use dry_run first."))
    def entry_void(entry_id: Annotated[str, Field(description="The entry id")],
                   reason: Annotated[str, Field(description="Why (kept in the history)", min_length=3, max_length=500)],
                   replacement: Annotated[EntryIn | None, Field(description="The corrected entry, posted in the same step")] = None,
                   dry_run: Annotated[bool, Field(description="Check and preview only")] = False) -> dict[str, Any]:
        caller = caller_for("entry_void")
        caller.require("entries:write")
        return run(lambda: accounting.void_entry(caller.books, entry_id, reason, caller.actor,
                                                 None if replacement is None else replacement.model_dump(), dry_run))

    @server.tool(name="entry_move_line", description=(
        "Move one line of an entry to another account or category of the same owner (re-file a category, clear a clearing "
        "account): the amount, day and other lines stay. Not for the bank's own side of a bank transaction, coin or security "
        "lines, or closed years."))
    def entry_move_line(entry_id: Annotated[str, Field(description="The entry id")],
                        line_id: Annotated[str, Field(description="The line id from entry_get or entries_find")],
                        to_account_id: Annotated[str, Field(description="The account or category it moves to")],
                        memo: Annotated[str | None, Field(description="A new memo for the line", max_length=500)] = None) -> dict[str, Any]:
        caller = caller_for("entry_move_line")
        caller.require("entries:write")
        return run(lambda: accounting.move_line(caller.books, entry_id, line_id, to_account_id, caller.actor, memo))

    @server.tool(name="entry_describe", description=(
        "Change an entry's payee or memo (never its amounts; allowed in filed years). An empty text clears it."))
    def entry_describe(entry_id: Annotated[str, Field(description="The entry id")],
                       payee: Annotated[str | None, Field(max_length=200)] = None,
                       memo: Annotated[str | None, Field(max_length=500)] = None) -> dict[str, Any]:
        caller = caller_for("entry_describe")
        caller.require("entries:write")
        return run(lambda: accounting.describe_entry(caller.books, entry_id, caller.actor, payee, memo))

    @server.tool(name="entry_relot", description=(
        "Re-identify which lots a crypto sale or disposal used (transactions FinSoft posted from a feed, self-custody "
        "wallets, open years): lowest_gain (the standing rule), fifo, hifo, lifo, or specific lots as [lot_id, quantity] "
        "pairs. A change made after the sale may not be adequate identification for the IRS; record why in the owner's "
        "decisions."))
    def entry_relot(entry_id: Annotated[str, Field(description="The entry id")],
                    method: Annotated[Literal[METHODS], Field(description="How to pick lots")],
                    lots: Annotated[list[tuple[str, str]] | None, Field(description="For specific: [lot_id, quantity] pairs",
                                                                       max_length=200)] = None) -> dict[str, Any]:
        caller = caller_for("entry_relot")
        caller.require("entries:write")
        def write():
            if accounting.get_entry(caller.books, entry_id)["filed_year"]:
                raise AccountingError("This entry is in a closed (filed) year")
            return {"entry": accounting.get_entry(caller.books, engine.relot(entry_id, method, lots, actor=caller.actor))}
        return run(write)

    @server.tool(name="lot_set_cost", description=(
        "Give coin or security lots recorded with unknown cost the cost a record shows (lot ids from entry_get's lots_created; "
        "cost in US dollars for the whole lot), with the evidence: where each cost was found and the owner's decision. Each "
        "cost goes on its lot and on its account in US dollars against Opening balance (or counter_account_id, an equity "
        "account), on the day the lot came in or the first open day. Only lots not used since; never an estimate. Use "
        "dry_run first."))
    def lot_set_cost(lots: Annotated[list[LotCostIn], Field(description="The lots and their cost", min_length=1, max_length=200)],
                     evidence: Annotated[str, Field(description="Where each cost was found and the owner's decision",
                                                    min_length=10, max_length=1000)],
                     counter_account_id: Annotated[str | None, Field(description="An equity account; default Opening balance")] = None,
                     dry_run: bool = False) -> dict[str, Any]:
        caller = caller_for("lot_set_cost")
        caller.require("entries:write")
        return run(lambda: accounting.set_lot_cost(caller.books, [l.model_dump() for l in lots], evidence, caller.actor,
                                                   counter_account_id, dry_run))

    # ---- chart of accounts -------------------------------------------------------------------
    @server.tool(name="account_create", description=(
        "Add an account or category to a book: kind is one of " + ", ".join(KINDS) + ". A category or account can go under a "
        "top-level one of the same kind (parent_id), e.g. an accumulated depreciation account under its equipment. "
        "statement_line overrides where it shows on the statements. Crypto wallets and connected bank accounts are added "
        "in FinSoft, not here."))
    def account_create(book: Book, name: Annotated[str, Field(min_length=1, max_length=80)],
                       kind: Annotated[Literal[tuple(KINDS)], Field(description="What it is")],
                       parent_id: Annotated[str | None, Field(description="A top-level account of the same kind")] = None,
                       statement_line: Annotated[str | None, Field(description="e.g. other_income, other_expense, cogs, "
                                                                               "fixed_asset, long_term_liability")] = None,
                       number: Annotated[str | None, Field(max_length=20)] = None,
                       entity_id: Annotated[str | None, Field(description="The owner, when the book combines several")] = None) -> dict[str, Any]:
        caller = caller_for("account_create")
        caller.require("accounts:write")
        return run(lambda: accounting.create_account(caller.books, book_of(caller, book), name, kind, caller.actor, parent_id,
                                                     statement_line, number, entity_id))

    @server.tool(name="account_update", description=(
        "Rename an account or category, make an account inactive (closed: kept in the books, left out of lists) or active, "
        "set or clear where it shows on the statements, or set or clear its parent."))
    def account_update(account_id: str,
                       name: Annotated[str | None, Field(max_length=80)] = None,
                       active: bool | None = None,
                       statement_line: str | None = None,
                       clear_statement_line: bool = False,
                       parent_id: str | None = None,
                       clear_parent: bool = False) -> dict[str, Any]:
        caller = caller_for("account_update")
        caller.require("accounts:write")
        return run(lambda: accounting.update_account(caller.books, account_id, caller.actor, name, active, statement_line, parent_id,
                                                     clear_statement_line, clear_parent))

    # ---- reconciliation and periods ----------------------------------------------------------
    @server.tool(name="account_reconcile", description=(
        "Reconcile an account to a statement: the lines the statement shows (line_ids from reconciliation_status; default "
        "every open line through the statement day) plus those reconciled before must equal the statement's ending balance "
        "(as the books show it: a card's amount owed is negative). If they do, they are marked reconciled; if not, nothing "
        "changes and the difference is returned."))
    def account_reconcile(account_id: str, statement_date: Day,
                          statement_balance: Annotated[str, Field(description="The statement's ending balance, signed as in the books")],
                          line_ids: Annotated[list[str] | None, Field(max_length=5000)] = None,
                          dry_run: bool = False) -> dict[str, Any]:
        caller = caller_for("account_reconcile")
        caller.require("reconcile:write")
        return run(lambda: accounting.reconcile(caller.books, account_id, statement_date, statement_balance, caller.actor, line_ids,
                                                dry_run))

    @server.tool(name="period_close", description=(
        "Close a book's years through a fiscal year end once that year's return is filed: nothing can be posted, voided or "
        "moved there afterwards (corrections go into an open year). Open questions in the period must be answered first. "
        "Only the owner can reopen a year, in FinSoft."))
    def period_close(book: Book, through: Day, dry_run: bool = False) -> dict[str, Any]:
        caller = caller_for("period_close")
        caller.require("periods:write")
        return run(lambda: accounting.close_period(caller.books, book_of(caller, book), through, caller.actor, dry_run))
