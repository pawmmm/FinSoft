"""HTTP transport for banks and cards (Plaid): keys, connecting institutions through Plaid Link, mapping
their accounts, syncing. Keys and access tokens never reach the browser; Link gets a short-lived token."""

from fastapi import HTTPException, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from ...ledger.store import LedgerError
from ...security.auth import actor
from ...security.secrets import SecretStoreError
from .client import PlaidError

ID = r"^[A-Za-z0-9:._-]{1,100}$"


class KeysInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: str = Field(..., max_length=64)
    secret: str = Field(..., max_length=64)
    environment: str = Field(..., pattern="^(sandbox|production)$")


PRODUCT = "^(transactions|liabilities|investments)$"


class LinkInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_id: str | None = Field(None, pattern=ID)
    product: str = Field("transactions", pattern=PRODUCT)


class Institution(BaseModel):
    model_config = ConfigDict(extra="ignore")
    institution_id: str | None = Field(None, max_length=60)
    name: str | None = Field(None, max_length=120)


class ConnectInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    public_token: str = Field(..., pattern=r"^public-[A-Za-z0-9-]{8,100}$")
    institution: Institution | None = None
    product: str = Field("transactions", pattern=PRODUCT)
    book: str | None = Field(None, pattern=r"^[A-Za-z0-9_-]{1,40}$")


class NewAccount(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., max_length=80)
    entity_id: str = Field(..., pattern=ID)


class MapInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_id: str | None = Field(None, pattern=ID)
    new: NewAccount | None = None
    mode: str | None = Field(None, pattern="^(on|off)$")
    ignored: bool | None = None


class CardNumberInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    last4: str = Field(..., pattern=r"^\d{4}$")
    note: str | None = Field(None, max_length=40)
    remove: bool = False


class LearnedEditInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    payee: str = Field(..., min_length=1, max_length=200)
    mode: str | None = Field(None, pattern="^(auto|suggest|off)$")
    target_id: str | None = Field(None, pattern=ID)
    reset: bool = False
    entity_id: str | None = Field(None, pattern=ID)


class AccountRuleInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_id: str = Field(..., pattern=ID)
    category_id: str = Field(..., pattern=ID)
    mode: str = Field("auto", pattern="^(auto|suggest)$")


class ReviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    above: str | None = Field(None, max_length=30)
    book: str | None = Field(None, pattern=r"^[A-Za-z0-9_-]{1,40}$")


class OwnerEquityInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entity_id: str = Field(..., pattern=r"^[A-Za-z0-9_-]{1,40}$")
    kind: str = Field(..., pattern="^(contributions|distributions)$")
    account_id: str | None = Field(None, pattern=r"^[A-Za-z0-9:._-]{1,80}$")


class LearnInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    learn_from_history: bool
    book: str | None = Field(None, pattern=r"^[A-Za-z0-9_-]{1,40}$")


def install(app, banks):
    def guarded(call):
        try:
            return call()
        except KeyError:
            raise HTTPException(404, "Not found") from None
        except (ValueError, LedgerError) as error:
            raise HTTPException(422, str(error)) from None
        except PlaidError as error:
            raise HTTPException(502 if error.status and error.status >= 500 else 422, f"Plaid: {error.message} ({error.code})") from None
        except SecretStoreError as error:
            raise HTTPException(503, error.message) from None

    @app.get("/api/v1/banks")
    def status(book: str | None = Query(None, pattern=r"^[A-Za-z0-9_-]{1,40}$")):
        return guarded(lambda: banks.status(book=book))

    @app.put("/api/v1/banks/keys")
    def keys(value: KeysInput, request: Request):
        return guarded(lambda: banks.set_keys(value.client_id, value.secret, value.environment, actor=actor(request)))

    @app.post("/api/v1/banks/link-token")
    def link_token(value: LinkInput, request: Request):
        return guarded(lambda: banks.link_token(value.item_id, product=value.product))      # a fixed id: Plaid must not get names

    @app.post("/api/v1/banks/items")
    def connect(value: ConnectInput, request: Request):
        def run():
            out = banks.add_item(value.public_token, value.institution.model_dump() if value.institution else None, actor=actor(request),
                                 product=value.product, book=value.book)
            try:
                banks.run()                       # first sync now (history may still be on its way: Plaid keeps adding)
            except PlaidError:
                pass
            return out
        return guarded(run)

    @app.post("/api/v1/banks/items/{item_id}/remove")
    def remove(request: Request, item_id: str = Path(..., pattern=ID)):
        return guarded(lambda: banks.remove_item(item_id, actor=actor(request)))

    @app.put("/api/v1/banks/accounts/{bank_account_id}")
    def map_account(value: MapInput, request: Request, bank_account_id: str = Path(..., pattern=ID)):
        def run():
            out = banks.map_account(bank_account_id, value.account_id, value.new.model_dump() if value.new else None,
                                    value.mode, actor=actor(request), ignored=value.ignored)
            banks.classify()
            return out
        return guarded(run)

    @app.put("/api/v1/banks/accounts/{bank_account_id}/card-numbers")
    def card_number(value: CardNumberInput, request: Request, bank_account_id: str = Path(..., pattern=ID)):
        user = getattr(request.state, "user", None)
        if user is not None and user["role"] != "owner":
            raise HTTPException(403, "Only an owner can change a card's numbers.")

        def run():
            out = banks.card_number(bank_account_id, value.last4, value.note, value.remove, actor=actor(request))
            banks.classify()                      # the charges a purchase now explains are filed by its items
            return out
        return guarded(run)

    @app.post("/api/v1/banks/sync")
    def sync(request: Request):
        banks.actor = actor(request)
        return guarded(banks.run)

    @app.get("/api/v1/rules")
    def rules(book: str | None = Query(None, pattern=r"^[A-Za-z0-9_-]{1,40}$")):
        return guarded(lambda: banks.rules(book=book))

    @app.post("/api/v1/rules/{rule_id}/remove")
    def remove_rule(request: Request, rule_id: str = Path(..., pattern=ID)):
        return guarded(lambda: banks.remove_rule(rule_id, actor=actor(request)))

    @app.put("/api/v1/rules/accounts")
    def account_rule(value: AccountRuleInput, request: Request):
        def run():
            out = banks.set_account_rule(value.account_id, value.category_id, value.mode, actor=actor(request))
            banks.classify()
            return out
        return guarded(run)

    @app.put("/api/v1/rules/review")
    def review(value: ReviewInput, request: Request):
        def run():
            out = banks.set_review_above(value.above, actor=actor(request), book=value.book)
            banks.classify()
            return out
        return guarded(run)

    @app.put("/api/v1/rules/learned")
    def edit_learned(value: LearnedEditInput, request: Request):
        def run():
            out = banks.edit_learned(value.payee, value.mode, value.target_id, value.reset, actor=actor(request), entity_id=value.entity_id)
            banks.classify()
            return out
        return guarded(run)

    @app.put("/api/v1/rules/owner-equity")
    def owner_equity(value: OwnerEquityInput, request: Request):
        return guarded(lambda: banks.set_owner_equity(value.entity_id, value.kind, value.account_id, actor=actor(request)))

    @app.put("/api/v1/rules/settings")
    def rule_settings(value: LearnInput, request: Request):
        def run():
            out = banks.set_learning(value.learn_from_history, actor=actor(request), book=value.book)
            banks.classify()
            return out
        return guarded(run)
