"""The app's side of the MCP server (HTTP transport only): the approval page's request, approve and deny; Connected
apps (grants, revoke, personal tokens). Approving or revoking needs the owner role."""

from fastapi import HTTPException, Request
from mcp.server.auth.provider import construct_redirect_uri
from pydantic import BaseModel, ConfigDict, Field

from ..security.auth import actor
from .scopes import SCOPES
from .server import connect_url


class Approval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scopes: list[str] = Field(..., max_length=20)
    books: list[str] = Field(..., min_length=1, max_length=20)


class PersonalToken(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., min_length=1, max_length=60)
    scopes: list[str] = Field(..., min_length=1, max_length=20)
    books: list[str] = Field(..., min_length=1, max_length=20)


def install(app, grants, books, config):
    def owner(request):
        user = getattr(request.state, "user", None)
        if user is not None and user["role"] != "owner":
            raise HTTPException(403, "Only an owner can connect or revoke apps.")
        return actor(request)

    def checked(scopes, book_ids):
        unknown = [s for s in scopes if s not in SCOPES]
        if unknown:
            raise HTTPException(422, f"Unknown permissions: {', '.join(unknown)}")
        known = {b["id"] for b in books.books()}
        missing = [b for b in book_ids if b not in known]
        if missing:
            raise HTTPException(422, f"Unknown books: {', '.join(missing)}")
        return sorted(set(scopes), key=list(SCOPES).index), list(dict.fromkeys(book_ids))

    def scope_rows():
        return [{"scope": s, "allows": text} for s, text in SCOPES.items()]

    @app.get("/api/v1/mcp")
    def info():
        return {"url": connect_url(config), "scopes": scope_rows(), "books": books.books(), "apps": grants.grants()}

    @app.get("/api/v1/mcp/requests/{request_id}")
    def request_info(request_id: str):
        found = grants.request(request_id)
        if found is None:
            raise HTTPException(404, "This connection request has expired or was already answered. Start connecting again from the app.")
        redirect = found["params"]["redirect_uri"]
        return {"id": request_id, "client": found["client_name"] or "An MCP client", "redirect": redirect,
                "requested": found["params"]["scopes"], "scopes": scope_rows(), "books": books.books()}

    @app.post("/api/v1/mcp/requests/{request_id}/approve")
    def approve(request_id: str, value: Approval, request: Request):
        who = owner(request)
        scopes, book_ids = checked(value.scopes, value.books)
        try:
            found, code = grants.approve(request_id, scopes, book_ids, who)
        except KeyError:
            raise HTTPException(404, "This connection request has expired or was already answered.") from None
        params = found["params"]
        return {"redirect": construct_redirect_uri(params["redirect_uri"], code=code, state=params.get("state"))}

    @app.post("/api/v1/mcp/requests/{request_id}/deny")
    def deny(request_id: str, request: Request):
        who = owner(request)
        try:
            found = grants.deny(request_id, who)
        except KeyError:
            raise HTTPException(404, "This connection request has expired or was already answered.") from None
        params = found["params"]
        return {"redirect": construct_redirect_uri(params["redirect_uri"], error="access_denied",
                                                   error_description="The owner did not approve this connection", state=params.get("state"))}

    @app.post("/api/v1/mcp/apps/{grant_id}/revoke")
    def revoke(grant_id: str, request: Request):
        try:
            grants.revoke_grant(grant_id, owner(request))
        except KeyError:
            raise HTTPException(404, "No such connected app") from None
        return {"apps": grants.grants()}

    @app.post("/api/v1/mcp/apps/{grant_id}/permissions")
    def change(grant_id: str, value: Approval, request: Request):
        who = owner(request)
        scopes, book_ids = checked(value.scopes, value.books)
        if not scopes:
            raise HTTPException(422, "Choose at least one permission, or revoke the app.")
        try:
            grants.change_grant(grant_id, scopes, book_ids, who)
        except KeyError:
            raise HTTPException(404, "No such connected app") from None
        return {"apps": grants.grants()}

    @app.post("/api/v1/mcp/tokens")
    def personal(value: PersonalToken, request: Request):
        who = owner(request)
        scopes, book_ids = checked(value.scopes, value.books)
        grant_id, token = grants.personal_token(value.name.strip(), scopes, book_ids, who)
        return {"id": grant_id, "token": token, "apps": grants.grants()}
