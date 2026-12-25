"""HTTP transport for connections: validation and error mapping only. Writes need the app's session
token and a local Origin (see the middleware in ingestion/api.py)."""

from fastapi import HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict, Field

ID = r"^(chain|institution|prices):[a-z0-9_-]{1,40}$"


class KeyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(..., min_length=1, max_length=4096)


def install(app, service):
    @app.get("/api/v1/connections")
    def connections(book: str | None = Query(None, pattern=r"^[A-Za-z0-9_-]{1,40}$")):
        try:
            return service.list(book)
        except KeyError:
            raise HTTPException(404, "Book not found") from None

    @app.put("/api/v1/connections/{connection_id}/key")
    def set_key(value: KeyInput, connection_id: str = Path(..., pattern=ID)):
        try:
            return {"id": connection_id, "key": service.set_key(connection_id, value.key)}
        except KeyError:
            raise HTTPException(404, "Connection not found") from None
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        except RuntimeError as error:
            raise HTTPException(503, str(error)) from None

    return service
