"""The OAuth authorization server behind the MCP server: the SDK's provider interface, backed by ``GrantStore``.
Authorization sends the owner's browser to the approval page (``/connect/<request>``); the page approves or denies
through the app's API (``routes.py``)."""

import json
from urllib.parse import urlsplit

from mcp.server.auth.provider import (AccessToken, AuthorizationCode, AuthorizationParams, RefreshToken, RegistrationError,
                                      TokenError)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl

from ..config import is_loopback
from .scopes import SCOPES


def redirect_allowed(uri):
    """Redirects go back to the client on this computer (any port) or to an HTTPS address."""
    parts = urlsplit(str(uri))
    return parts.scheme == "https" or (parts.scheme == "http" and is_loopback(parts.hostname or ""))


class Provider:
    def __init__(self, grants, issuer):
        self.grants, self.issuer = grants, issuer.rstrip("/")

    # ---- clients -----------------------------------------------------------------------------
    async def get_client(self, client_id):
        info = self.grants.client(client_id)
        return None if info is None else OAuthClientInformationFull.model_validate(info)

    async def register_client(self, client_info):
        bad = [str(u) for u in client_info.redirect_uris or [] if not redirect_allowed(u)]
        if bad:
            raise RegistrationError("invalid_redirect_uri", f"Redirect URIs must be on this computer or HTTPS: {', '.join(bad)}")
        self.grants.register_client(client_info.client_id, client_info.client_name,
                                    client_info.model_dump(mode="json", exclude_none=True))

    # ---- authorization -----------------------------------------------------------------------
    async def authorize(self, client, params: AuthorizationParams):
        scopes = params.scopes or (client.scope.split() if client.scope else list(SCOPES))
        request_id = self.grants.create_request(client.client_id, {
            "redirect_uri": str(params.redirect_uri), "redirect_uri_explicit": params.redirect_uri_provided_explicitly,
            "state": params.state, "scopes": [s for s in scopes if s in SCOPES], "code_challenge": params.code_challenge,
            "resource": params.resource})
        return f"{self.issuer}/connect/{request_id}"

    async def load_authorization_code(self, client, authorization_code):
        row = self.grants.code(client.client_id, authorization_code)
        if row is None:
            return None
        return AuthorizationCode(code=authorization_code, scopes=json.loads(row["scopes"]), expires_at=row["expires_at"],
                                 client_id=client.client_id, code_challenge=row["code_challenge"], redirect_uri=AnyUrl(row["redirect_uri"]),
                                 redirect_uri_provided_explicitly=bool(row["redirect_uri_explicit"]), resource=row["resource"])

    async def exchange_authorization_code(self, client, authorization_code):
        issued = self.grants.exchange_code(client.client_id, authorization_code.code)
        if issued is None:
            raise TokenError("invalid_grant", "The authorization code was used, expired or revoked")
        return self._oauth_token(issued)

    # ---- tokens ------------------------------------------------------------------------------
    async def load_refresh_token(self, client, refresh_token):
        found = self.grants.token(refresh_token, ("refresh",))
        if found is None or found["client_id"] != client.client_id:
            return None
        return RefreshToken(token=refresh_token, client_id=client.client_id, scopes=found["scopes"], expires_at=found["expires_at"],
                            resource=found["resource"])

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        issued = self.grants.rotate(refresh_token.token, scopes)
        if issued is None:
            raise TokenError("invalid_grant", "The refresh token was used or revoked")
        return self._oauth_token(issued)

    async def load_access_token(self, token):
        found = self.grants.token(token, ("access", "personal"))
        if found is None:
            return None
        self.grants.touch(found["grant_id"])
        return AccessToken(token=token, client_id=found["client_id"] or "personal", scopes=found["scopes"], expires_at=found["expires_at"],
                           resource=found["resource"], subject=found["approved_by"],
                           claims={"grant": found["grant_id"], "books": found["books"], "name": found["name"]})

    async def revoke_token(self, token):
        self.grants.revoke_token(token.token)

    @staticmethod
    def _oauth_token(issued):
        return OAuthToken(access_token=issued["access_token"], expires_in=issued["expires_in"], scope=" ".join(issued["scopes"]),
                          refresh_token=issued["refresh_token"])
