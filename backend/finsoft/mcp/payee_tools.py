"""MCP tools for payees (docs/payees.md): list the payees of the approved books with their aliases, see the bank
wording no payee is known for yet, keep the registry — create, rename, merge, add or remove an alias — and share out a
payee's charges between categories (a split rule of the bank feed). Tools are thin:
every rule lives in ``payees.service`` and ``ledger.store.Payees``; every change is in the audit log."""

from typing import Annotated, Any, Literal

from mcp.server.fastmcp.exceptions import ToolError
from pydantic import BaseModel, Field

from ..payees.service import PayeeError

PayeeId = Annotated[str, Field(description="A payee id from payees_list")]


class SplitPart(BaseModel):
    category_id: str = Field(description="A spending category id from categories_list; one of the payer's owner is a distribution to them")
    weight: str = Field(description="Its share, relative to the other parts: a percentage, or the amount on a typical bill, e.g. \"60.00\"")
    memo: str | None = Field(None, description="What this part is", max_length=200)


def register(server, caller_for, payees, banks=None):
    def run(call):
        try:
            return call()
        except (PayeeError, ValueError) as error:
            raise ToolError(str(error)) from None
        except KeyError as error:
            raise ToolError(f"Not found: {error.args[0] if error.args else ''}") from None

    @server.tool(name="payees_list", description=(
        "The payees of the approved books — who was paid or paid, named one way — most used first, with how many entries "
        "each has and its aliases: 'text' aliases are the words a bank's wording contains for it (e.g. 'hlu hulu'), "
        "'merchant' aliases Plaid's merchant ids; an alias's memo is what that wording says was bought. A payee is the "
        "company that bills the charge (a brand billed by its parent goes under the parent); what was bought is the memo."))
    def payees_list(query: Annotated[str | None, Field(description="Words in the name or an alias")] = None,
                    limit: Annotated[int, Field(ge=1, le=1000)] = 200) -> dict[str, Any]:
        caller = caller_for("payees_list")
        caller.require("books:read")
        return run(lambda: payees.list(caller.books, query, limit))

    @server.tool(name="payees_unresolved", description=(
        "Bank wording no payee is known for yet in the approved books (transactions still asked about, or posted without a "
        "payee), grouped by its cleaned words, most frequent first, with Plaid's merchant name, the account's institution, a "
        "suggested payee name and the card processor if one is named. Name them with payee_alias_add (an existing payee) or "
        "payee_create then payee_alias_add — with the owner's approval."))
    def payees_unresolved(limit: Annotated[int, Field(ge=1, le=500)] = 100) -> dict[str, Any]:
        caller = caller_for("payees_unresolved")
        caller.require("books:read")
        return run(lambda: payees.unresolved(caller.books, limit))

    @server.tool(name="payee_create", description=(
        "Add a payee by name (an existing one of that name, case ignored, is returned instead)."))
    def payee_create(name: Annotated[str, Field(min_length=1, max_length=120)]) -> dict[str, Any]:
        caller = caller_for("payee_create")
        caller.require("entries:write")
        return run(lambda: payees.create(caller.books, name, caller.actor))

    @server.tool(name="payee_rename", description=(
        "Rename a payee; its entries show the new name (no figure changes). A name another payee has is refused: merge "
        "them instead."))
    def payee_rename(payee_id: PayeeId, name: Annotated[str, Field(min_length=1, max_length=120)]) -> dict[str, Any]:
        caller = caller_for("payee_rename")
        caller.require("entries:write")
        return run(lambda: payees.rename(caller.books, payee_id, name, caller.actor))

    @server.tool(name="payee_merge", description=(
        "Merge a payee into another (the same company under two names): its aliases, entries, filing rules and purchases "
        "move to the other, and its name leads there from now on. Figures do not change."))
    def payee_merge(payee_id: Annotated[str, Field(description="The payee that goes away")],
                    into_payee_id: Annotated[str, Field(description="The payee it becomes")]) -> dict[str, Any]:
        caller = caller_for("payee_merge")
        caller.require("entries:write")
        return run(lambda: payees.merge(caller.books, payee_id, into_payee_id, caller.actor))

    @server.tool(name="payee_alias_add", description=(
        "Say that bank wording means this payee: 'text' — words the wording contains (digits, store numbers and punctuation "
        "are ignored; at least 3 letters), with an optional memo for what that wording says was bought (e.g. 'Prime Video "
        "Channels'); 'merchant' — a Plaid merchant id. Wording an alias names is filed under its payee from then on; an "
        "alias another payee has is refused."))
    def payee_alias_add(payee_id: PayeeId,
                        pattern: Annotated[str, Field(description="The words (text) or Plaid merchant id", min_length=1, max_length=200)],
                        kind: Annotated[Literal["text", "merchant"], Field(description="text (default) or merchant")] = "text",
                        memo: Annotated[str | None, Field(description="What this wording says was bought", max_length=200)] = None
                        ) -> dict[str, Any]:
        caller = caller_for("payee_alias_add")
        caller.require("entries:write")
        return run(lambda: payees.add_alias(caller.books, payee_id, pattern, caller.actor, kind, memo))

    @server.tool(name="payee_alias_remove", description="Remove one of a payee's aliases (entries already filed keep their payee).")
    def payee_alias_remove(alias_id: Annotated[str, Field(description="An alias id from payees_list")]) -> dict[str, Any]:
        caller = caller_for("payee_alias_remove")
        caller.require("entries:write")
        return run(lambda: payees.remove_alias(caller.books, alias_id, caller.actor))

    if banks is None:
        return

    @server.tool(name="payee_split_rule_set", description=(
        "Share out every future bank or card charge of a payee between spending categories, by weight — a bill that covers "
        "several things or people. A part may be a category of another approved book whose owner the payer is not a separate "
        "company of (a company paying its owner's costs): it is filed as the company's distribution to the owner and as the "
        "spending in the owner's book, in one entry. Charges outside the limits, and refunds, are asked; under the upper "
        "limit it files without asking, even above the book's \"always ask above\" amount. Replaces the payee's other rules "
        "for that owner. The owner can see and remove it on the Rules page. Use dry_run first, with the owner's approval."))
    def payee_split_rule_set(
            payee_id: PayeeId,
            owner: Annotated[str, Field(description="Whose accounts pay the charge: the 'owner' of those accounts in accounts_list")],
            parts: Annotated[list[SplitPart], Field(description="How a charge is shared out", min_length=2, max_length=20)],
            at_least: Annotated[str | None, Field(description="Only charges of at least this many dollars")] = None,
            below: Annotated[str | None, Field(description="Only charges under this many dollars; larger ones are asked")] = None,
            example_amount: Annotated[str | None, Field(description="Show how this amount would be shared out")] = None,
            dry_run: Annotated[bool, Field(description="Check and preview only")] = False) -> dict[str, Any]:
        caller = caller_for("payee_split_rule_set")
        caller.require("entries:write")
        return run(lambda: banks.set_split_rule(payee_id, owner, [p.model_dump() for p in parts], at_least, below,
                                                caller.actor, books=caller.books, example=example_amount, dry_run=dry_run))
