"""HTTP transport for exchanges connected directly (Kraken): connecting with a key on this computer or a new
read-only key, syncing, the balance check. Keys never reach the browser."""

from fastapi import HTTPException, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from ...ledger.store import LedgerError
from ...security.auth import actor
from ...security.secrets import SecretStoreError
from .client import KrakenError

ID = r"^[A-Za-z0-9:._-]{1,100}$"


class ConnectInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_id: str = Field(..., pattern=ID)
    key_ref: str | None = Field(None, pattern=ID)
    api_key: str | None = Field(None, max_length=200)
    api_secret: str | None = Field(None, max_length=300)


def install(app, exchanges):
    def guarded(call):
        try:
            return call()
        except KeyError:
            raise HTTPException(404, "Not found") from None
        except (ValueError, LedgerError) as error:
            raise HTTPException(422, str(error)) from None
        except KrakenError as error:
            raise HTTPException(422, f"Kraken: {error.message} ({error.code})") from None
        except SecretStoreError as error:
            raise HTTPException(503, error.message) from None

    @app.get("/api/v1/exchanges")
    def status(book: str | None = Query(None, pattern=r"^[A-Za-z0-9_-]{1,40}$")):
        return guarded(lambda: exchanges.status(book=book))

    @app.post("/api/v1/exchanges")
    def connect(value: ConnectInput, request: Request):
        def run():
            out = exchanges.connect(value.account_id, value.key_ref, value.api_key, value.api_secret, actor=actor(request))
            try:
                exchanges.run()
            except KrakenError:
                pass
            return out
        return guarded(run)

    @app.post("/api/v1/exchanges/{account_id}/remove")
    def remove(request: Request, account_id: str = Path(..., pattern=ID)):
        return guarded(lambda: exchanges.remove(account_id, actor=actor(request)))

    @app.post("/api/v1/exchanges/sync")
    def sync(request: Request):
        exchanges.actor = actor(request)
        return guarded(exchanges.run)
