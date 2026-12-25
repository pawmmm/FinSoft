"""HTTP transport for AI suggestions: their status (key entered, on or off, model, the month's spend, how often the
owner kept them), the settings, and the OpenAI key (write-only: it is never returned)."""

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from ..ledger.store import LedgerError
from ..security.auth import actor
from ..security.secrets import SecretStoreError


class SettingsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    model: str | None = Field(None, max_length=60)
    monthly_cap_usd: str | None = Field(None, pattern=r"^\d{1,4}(\.\d{1,2})?$")
    price_input_per_mtok: str | None = Field(None, pattern=r"^\d{1,4}(\.\d{1,4})?$")
    price_output_per_mtok: str | None = Field(None, pattern=r"^\d{1,4}(\.\d{1,4})?$")


class KeyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=20, max_length=320)


def install(app, suggestions):
    def guarded(call):
        try:
            return call()
        except (ValueError, LedgerError) as error:
            raise HTTPException(422, str(error)) from None
        except SecretStoreError as error:
            raise HTTPException(503, f"The secret store refused: {error}") from None

    @app.get("/api/v1/ai")
    def status():
        return suggestions.status()

    @app.put("/api/v1/ai/settings")
    def settings(value: SettingsInput, request: Request):
        return guarded(lambda: suggestions.set_settings(actor(request), value.enabled, value.model, value.monthly_cap_usd,
                                                        value.price_input_per_mtok, value.price_output_per_mtok))

    @app.put("/api/v1/ai/key")
    def key(value: KeyInput, request: Request):
        return guarded(lambda: suggestions.set_key(value.key, actor(request)))

    @app.delete("/api/v1/ai/key")
    def clear_key(request: Request):
        return guarded(lambda: suggestions.clear_key(actor(request)))
