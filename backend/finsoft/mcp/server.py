"""The MCP server: streamable HTTP at ``/mcp`` on FinSoft's own address, with the OAuth endpoints the MCP
authorization spec asks for (``/.well-known/...``, ``/register``, ``/authorize``, ``/token``, ``/revoke``). Tools
are thin: they check the caller's scopes and books and call services; no logic lives here."""

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from ..evidence import EvidenceError
from ..property.service import PropertyError
from ..purchases.service import PurchaseError

from . import accounting_tools, document_tools, payee_tools
from .oauth import Provider
from .scopes import SCOPES
from .store import GrantStore

OAUTH_PATHS = ("/mcp", "/authorize", "/token", "/register", "/revoke")

INSTRUCTIONS = """FinSoft keeps the owner's books (personal and company): its database is the ledger of record. Use the
tools to read and submit data for the books this connection was approved for. Submitted data is checked and filed by
FinSoft; nothing you send is posted unchecked. Call whoami first to see the books and permissions you have.

Working as the books' accountant: read before you write (accounts_list, entries_find, entry_get, the statements).
Change the books only with the owner's decision, and preview first (dry_run). Never invent amounts, costs, prices or
ownership. Correct a closed (filed) year with an entry in an open year. Coins and securities move only through the
feeds and their questions; entries you post are in US dollars. Two companies keep separate books: each company's side
is its own entry. An invoice or bill is a document (document_issue): on a cash basis it changes no figure until it is
paid (document_pay), and each company records its own side. A payee is the company that bills the charge, named one way
(payees_list); what was bought goes in the memo."""


class BookRef(BaseModel):
    id: str
    name: str


class Permission(BaseModel):
    scope: str
    allows: str


class WhoAmI(BaseModel):
    connection: str = Field(description="The name this connection was approved under")
    approved_by: str | None = Field(description="Who approved it")
    books: list[BookRef] = Field(description="Books this connection may use")
    permissions: list[Permission]


class Valued(BaseModel):
    as_of: str
    value: str
    source: str
    method: str
    status: str = Field(description="active (counts), pending (waiting for the owner) or rejected")


class Loan(BaseModel):
    id: str
    name: str
    balance: str = Field(description="The loan's balance in the books (negative: owed)")


class PropertyRow(BaseModel):
    id: str = Field(description="The account id to pass to property_set_value")
    name: str
    kind: Literal["real_estate", "vehicle", "gold", "other"]
    book: str
    closed: str | None = Field(description="The day it was closed (sold), if closed")
    cost: str = Field(description="What the books record for it (purchase, improvements, adjustments), USD")
    value: str = Field(description="Its value in force today, USD")
    value_as_of: str | None = Field(description="The day the value in force is from (none: the books' balance)")
    value_source: str
    last_valuations: list[Valued]
    loans: list[Loan] = Field(description="Loans secured by it")


class PropertyList(BaseModel):
    properties: list[PropertyRow]


class SetValueResult(BaseModel):
    status: Literal["applied", "waiting_for_owner", "unchanged"]
    account_id: str
    account: str
    as_of: str
    value: str
    source: str
    previous_value: str | None = Field(description="The value in force on that day before this one")
    change_percent: str | None
    note: str


class Category(BaseModel):
    id: str
    name: str
    path: str = Field(description="Parent:Child for a sub-category")
    type: Literal["expense", "income"]
    book: str


class CategoryList(BaseModel):
    categories: list[Category]


class ItemIn(BaseModel):
    name: str = Field(description="The item as the merchant names it", max_length=300)
    amount: str = Field(description="The line's total for this item before tax, shipping and fees (quantity × unit price), USD")
    quantity: str | None = Field(None, description="Default 1")
    unit_price: str | None = None
    item_ref: str | None = Field(None, description="The merchant's item id (e.g. ASIN/SKU); default: its position in the order", max_length=80)
    category: str | None = Field(None, description="A category id from categories_list (preferred) or its name / Parent:Child path", max_length=120)


class PaymentIn(BaseModel):
    kind: Literal["charge", "refund"] = "charge"
    amount: str = Field(description="Exactly as charged or refunded, to the cent, USD (positive)")
    paid_on: str = Field(description="The day the merchant charged or refunded it (YYYY-MM-DD)")
    card_last4: str | None = Field(None, description="The card's last 4 digits as the merchant shows them, if it does")
    method: Literal["card", "gift_card", "points", "other"] = "card"
    payment_ref: str | None = Field(None, description="The merchant's id for this charge or refund, if shown", max_length=80)
    items: list[str] | None = Field(None, description="item_refs this payment covers (one charge per shipment); default: the whole order")


class PurchaseIn(BaseModel):
    merchant: str = Field(description="The merchant's name, the same way every time (e.g. its brand name)", max_length=80)
    order_ref: str = Field(description="The merchant's order number", max_length=80)
    ordered_on: str = Field(description="The order day (YYYY-MM-DD)")
    items: list[ItemIn]
    total: str = Field(description="The order total = items + tax + shipping + fees − discount, USD")
    tax: str | None = None
    shipping: str | None = None
    fees: str | None = Field(None, description="Other order-level charges in the order summary (a state retail delivery fee, a bag "
                                               "fee); not items. FinSoft spreads tax, shipping and fees over the items")
    discount: str | None = None
    payments: list[PaymentIn] = Field(default_factory=list, description="Each charge and refund as the merchant lists it, if it shows "
                                                                        "them; leave out when it does not (FinSoft then expects one "
                                                                        "card charge of the total)")
    url: str | None = Field(None, description="The order's page")
    payee_aliases: list[str] | None = Field(None, description="Other names the merchant's charges carry on card statements (e.g. a "
                                                               "marketplace descriptor); added to how FinSoft recognises them")
    evidence_text: str | None = Field(None, description="The order page's text (what you read the figures from)")
    evidence_screenshot_base64: str | None = None


class Filed(BaseModel):
    category: str
    amount: str
    memo: str | None


class Charge(BaseModel):
    date: str
    account: str | None
    mask: str | None


class PaymentOut(BaseModel):
    payment_ref: str
    kind: str
    paid_on: str
    amount: str
    method: str
    card_last4: str | None
    status: str = Field(description="unmatched (no card transaction yet), matched (filed), asked (waiting for the owner), ambiguous, "
                                    "not_banked (gift card or points), kept (the owner kept their own filing, or not changed), "
                                    "elsewhere (paid with a card of a book this connection is not approved for)")
    reason: str | None
    charge: Charge | None = Field(description="The card transaction it matched")
    filed: list[Filed] = Field(description="How the charge is filed in the books")


class ItemOut(BaseModel):
    item_ref: str
    name: str
    quantity: str
    amount: str
    category: str | None


class PurchaseOut(BaseModel):
    id: str
    merchant: str
    order_ref: str
    ordered_on: str
    total: str
    tax: str
    shipping: str
    fees: str = "0"
    discount: str
    url: str | None
    status: str
    revision: int
    origin: str
    items: list[ItemOut]
    payments: list[PaymentOut]


class SubmitResult(BaseModel):
    merchant: str | None
    order_ref: str | None
    outcome: Literal["stored", "updated", "unchanged", "rejected"]
    reason: str | None = None
    status: str | None = None
    payments: list[PaymentOut] = Field(default_factory=list)


class SubmitResults(BaseModel):
    purchases: list[SubmitResult]


class PurchaseList(BaseModel):
    purchases: list[PurchaseOut]


class CardNumber(BaseModel):
    last4: str
    note: str | None


class Card(BaseModel):
    institution: str | None
    name: str | None = Field(description="The account as the institution names it")
    account: str = Field(description="The account in the books")
    type: str = Field(description="credit or depository")
    last4: str | None = Field(description="The last digits the bank feed reports")
    other_numbers: list[CardNumber] = Field(description="Other card numbers the owner said this account is used under (a virtual "
                                                         "card, a reissued card); a payment with any of these matches it")
    book: str


class CardList(BaseModel):
    cards: list[Card]


class UnmatchedCharge(BaseModel):
    date: str
    amount: str
    kind: Literal["charge", "refund"]
    account: str
    card_last4: str | None
    description: str | None
    pending: bool
    status: str


class UnmatchedCharges(BaseModel):
    charges: list[UnmatchedCharge]


def issuer_of(config):
    return config.base_url or f"http://localhost:{config.port}"


class Caller:
    """Who is calling a tool: the approved grant's name, scopes and books."""

    def __init__(self, grants, tool):
        token = get_access_token()
        if token is None:
            raise ToolError("Not authorized")
        claims = token.claims or {}
        self.grant, self.name, self.books = claims.get("grant"), claims.get("name"), list(claims.get("books") or [])
        self.scopes, self.approved_by = list(token.scopes), token.subject
        grants.touch(self.grant, tool)

    def require(self, scope):
        if scope not in self.scopes:
            raise ToolError(f"This connection was not approved for {scope}. Approve it again in FinSoft with that permission.")

    def book(self, book_id):
        if book_id not in self.books:
            raise ToolError(f"This connection was not approved for the book {book_id!r}. Approved: {', '.join(self.books) or 'none'}.")
        return book_id

    @property
    def actor(self):
        return f"mcp:{self.name}"


def build(config, books, grants=None, property_values=None, purchases=None, accounting=None, questions=None, engine=None,
          documents=None, payees=None, banks=None):
    """The FastMCP server and its ASGI app. ``books``: BooksService (book names, statements); ``property_values``:
    PropertyService; ``accounting``: AccountingService; ``questions``: QuestionsService; ``engine``: the crypto feed
    (lot re-identification); ``documents``: DocumentsService (invoices and bills); ``banks``: the bank feed (split rules)."""
    grants = grants or GrantStore(config.ledger_path)
    issuer = issuer_of(config)
    hosts = sorted({*(f"{h}:*" for h in config.hosts()), *config.hosts()})
    origins = sorted({f"{scheme}://{h}" for h in config.hosts() for scheme in ("http", "https")} |
                     {f"http://{h}:*" for h in config.hosts()} | config.origins())
    server = FastMCP(
        "FinSoft", instructions=INSTRUCTIONS, website_url=issuer,
        auth_server_provider=Provider(grants, issuer),
        auth=AuthSettings(issuer_url=issuer, resource_server_url=f"{issuer}/mcp", validate_token_resource=False,
                          service_documentation_url=None,
                          client_registration_options=ClientRegistrationOptions(enabled=True, valid_scopes=list(SCOPES),
                                                                                default_scopes=list(SCOPES)),
                          revocation_options=RevocationOptions(enabled=True)),
        stateless_http=True, json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=hosts, allowed_origins=origins))

    @server.tool(name="whoami", description="The books and permissions this connection was approved for.")
    def whoami() -> WhoAmI:
        caller = Caller(grants, "whoami")
        names = {b["id"]: b["name"] for b in books.books()}
        return WhoAmI(connection=caller.name, approved_by=caller.approved_by,
                      books=[BookRef(id=b, name=names.get(b, b)) for b in caller.books],
                      permissions=[Permission(scope=s, allows=SCOPES.get(s, s)) for s in caller.scopes])

    @server.tool(name="property_list", description=(
        "Property accounts (real estate, vehicles, gold, equipment) in the books this connection may use: what the books record "
        "for each (cost), its value in force and where it came from, its latest valuations and the loans secured by it."))
    def property_list(
            book: Annotated[str | None, Field(description="One book id (from whoami); default: every approved book")] = None,
            include_closed: Annotated[bool, Field(description="Also list closed (sold) property")] = False) -> PropertyList:
        caller = Caller(grants, "property_list")
        caller.require("property:read")
        try:
            return PropertyList(properties=property_values.list(caller.books, book, include_closed))
        except PropertyError as error:
            raise ToolError(str(error)) from None

    @server.tool(name="property_set_value", description=(
        "Record what a property account is worth from a day on (an online estimate, an appraisal, a sale price). Give the value "
        "exactly as the source shows it, in US dollars, with the source's name and the page's address. The same account, day and "
        "source replaces the earlier reading. A value more than 20% away from the value in force waits for the owner to confirm "
        "it. Valuations never change the books' entries."))
    def property_set_value(
            account_id: Annotated[str, Field(description="The account id from property_list")],
            value: Annotated[str, Field(description="The value in US dollars, e.g. \"1452300\" or \"1452300.00\"")],
            source: Annotated[str, Field(description="Who gives the value, e.g. the estimate service's name", max_length=60)],
            as_of: Annotated[str | None, Field(description="The day the value is for (YYYY-MM-DD); default today")] = None,
            method: Annotated[Literal["estimate", "appraisal", "sale", "judgement"], Field(description="How the value was reached")] = "estimate",
            low: Annotated[str | None, Field(description="The low end of the source's range, if it shows one")] = None,
            high: Annotated[str | None, Field(description="The high end of the source's range, if it shows one")] = None,
            url: Annotated[str | None, Field(description="The page the value was read from")] = None,
            evidence_text: Annotated[str | None, Field(description="The page's text around the value (what you read it from)")] = None,
            evidence_screenshot_base64: Annotated[str | None, Field(description="A PNG or JPEG screenshot of the value, base64")] = None,
    ) -> SetValueResult:
        caller = Caller(grants, "property_set_value")
        caller.require("property:write")
        try:
            return SetValueResult(**property_values.set_value(
                caller.books, account_id, value, source, caller.actor, as_of=as_of, method=method, low=low, high=high, url=url,
                evidence_text=evidence_text, evidence_image=evidence_screenshot_base64))
        except (PropertyError, EvidenceError) as error:
            raise ToolError(str(error)) from None

    @server.tool(name="categories_list", description=(
        "The spending and income categories of the books this connection may use, to give each purchased item a category id."))
    def categories_list(book: Annotated[str | None, Field(description="One book id; default: every approved book")] = None) -> CategoryList:
        caller = Caller(grants, "categories_list")
        caller.require("purchases:write")
        try:
            return CategoryList(categories=purchases.categories(caller.books, book))
        except PurchaseError as error:
            raise ToolError(str(error)) from None

    @server.tool(name="cards_list", description=(
        "For reference: the connected cards and bank accounts of the books this connection may use, with each one's last 4 "
        "digits and the other card numbers it is used under (no balances). Not needed to submit purchases."))
    def cards_list(book: Annotated[str | None, Field(description="One book id; default: every approved book")] = None) -> CardList:
        caller = Caller(grants, "cards_list")
        caller.require("purchases:write")
        try:
            return CardList(cards=purchases.cards(caller.books, book))
        except PurchaseError as error:
            raise ToolError(str(error)) from None

    @server.tool(name="purchases_submit", description=(
        "Submit itemised purchases (online orders, receipts) from any merchant, as the merchant shows them: the items with "
        "a category each (from categories_list); tax, shipping, fees and discount from the order summary (not as items); the "
        "total; and the charges and refunds if it lists "
        "them. That is all: FinSoft keeps each order once (by merchant and order number; resending is safe, a changed order "
        "is updated), finds the card or bank charge it was paid with whenever that charge arrives in the bank feed, and "
        "files it split by the items' categories. You do not match anything. Items + tax + shipping + fees − discount must equal "
        "the total. Send 1 to 50 orders at a time."))
    def purchases_submit(orders: Annotated[list[PurchaseIn], Field(description="The orders", min_length=1, max_length=50)]) -> SubmitResults:
        caller = Caller(grants, "purchases_submit")
        caller.require("purchases:write")
        try:
            done = purchases.submit(caller.books, [o.model_dump() for o in orders], caller.actor)
        except PurchaseError as error:
            raise ToolError(str(error)) from None
        return SubmitResults(purchases=[SubmitResult(**r) for r in done["purchases"]])

    @server.tool(name="purchases_status", description="What became of submitted purchases: each payment's match and how it is filed.")
    def purchases_status(
            merchant: Annotated[str | None, Field(description="Only this merchant")] = None,
            order_refs: Annotated[list[str] | None, Field(description="Only these order numbers")] = None,
            since: Annotated[str | None, Field(description="Orders on or after this day (YYYY-MM-DD)")] = None) -> PurchaseList:
        caller = Caller(grants, "purchases_status")
        caller.require("purchases:write")
        try:
            return PurchaseList(purchases=purchases.status(caller.books, merchant, order_refs, since))
        except PurchaseError as error:
            raise ToolError(str(error)) from None

    @server.tool(name="purchases_unmatched_charges", description=(
        "A merchant's card charges and refunds in the bank feed that no submitted order explains yet, newest first — fetch "
        "exactly these orders. The merchant is recognised by its name and the payee aliases given with earlier orders."))
    def purchases_unmatched_charges(
            merchant: Annotated[str, Field(description="The merchant's name as you submit it")],
            since: Annotated[str | None, Field(description="From this day (YYYY-MM-DD)")] = None,
            until: Annotated[str | None, Field(description="Through this day (YYYY-MM-DD)")] = None) -> UnmatchedCharges:
        caller = Caller(grants, "purchases_unmatched_charges")
        caller.require("purchases:write")
        try:
            return UnmatchedCharges(charges=purchases.unmatched_charges(caller.books, merchant, since, until))
        except PurchaseError as error:
            raise ToolError(str(error)) from None

    if accounting is not None:
        accounting_tools.register(server, lambda tool: Caller(grants, tool), books, accounting, questions, engine)
    if documents is not None:
        document_tools.register(server, lambda tool: Caller(grants, tool), documents)
    if payees is not None:
        payee_tools.register(server, lambda tool: Caller(grants, tool), payees, banks)

    app = server.streamable_http_app()
    return server, app, grants


class Dispatch:
    """Sends the MCP and OAuth paths to the MCP app, everything else to FinSoft's API and web app."""

    def __init__(self, app, mcp_app):
        self.app, self.mcp_app = app, mcp_app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and (scope["path"] in OAUTH_PATHS or scope["path"].startswith("/.well-known/oauth-")):
            return await self.mcp_app(scope, receive, send)
        return await self.app(scope, receive, send)


def connect_url(config):
    """The address agents connect to."""
    return f"{issuer_of(config)}/mcp"
