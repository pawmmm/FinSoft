"""Sign-in, sessions and request protection.

Two modes, decided by the ledger's ``users`` table:

- **No users** (a fresh installation on one computer): only loopback clients are served; writes need
  this process's token and the app's own Origin, as before sign-in existed.
- **Users exist**: every API call except health and sign-in needs a session — an HTTP-only, SameSite=Strict
  cookie signed with the installation's session key (kept in the secret store), valid 12 hours and ended
  early by sign-out, a password change or disabling the user. Writes also need the session's CSRF token
  (``X-Finsoft-Token``) and a permitted Origin.
"""

import base64
import hashlib
import hmac
import secrets
import threading
import time

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from ..config import is_loopback
from .secrets import APP_SERVICE

COOKIE = "finsoft_session"
LIFETIME = 12 * 3600
OPEN = ("/api/v1/health", "/api/v1/session")
FAILURES, LOCKOUT = 5, 60          # five failed sign-ins for a name or address lock it for a minute


class SignIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., max_length=64)
    password: str = Field(..., max_length=1024)


class Sessions:
    """Signed session cookies: ``v1.<user id>.<session version>.<expires>.<signature>``."""

    def __init__(self, store):
        self.store, self._key = store, None

    def key(self):
        if self._key is None:
            value = self.store.get(APP_SERVICE, "session-key")
            if not value:
                value = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
                self.store.set(APP_SERVICE, "session-key", value)
            self._key = base64.urlsafe_b64decode(value)
        return self._key

    def _sign(self, text):
        return base64.urlsafe_b64encode(hmac.new(self.key(), text.encode(), hashlib.sha256).digest()).decode().rstrip("=")

    def issue(self, user, now=None):
        body = f"v1.{user['id']}.{user['session_version']}.{int((now or time.time()) + LIFETIME)}"
        return f"{body}.{self._sign(body)}"

    def read(self, cookie, now=None):
        """(user id, session version) of a valid, unexpired cookie, else None."""
        try:
            version, user_id, session_version, expires, signature = (cookie or "").split(".")
        except ValueError:
            return None
        body = f"{version}.{user_id}.{session_version}.{expires}"
        if version != "v1" or not hmac.compare_digest(signature, self._sign(body)):
            return None
        if not expires.isdigit() or int(expires) < (now or time.time()):
            return None
        return user_id, int(session_version) if session_version.isdigit() else -1

    def csrf(self, cookie):
        return self._sign("csrf:" + cookie)


class Throttle:
    def __init__(self):
        self.failures, self.lock = {}, threading.Lock()

    def blocked(self, *keys):
        now = time.time()
        with self.lock:
            return any(len([t for t in self.failures.get(k, []) if now - t < LOCKOUT]) >= FAILURES for k in keys)

    def fail(self, *keys):
        now = time.time()
        with self.lock:
            for k in keys:
                self.failures[k] = [t for t in self.failures.get(k, []) if now - t < LOCKOUT] + [now]

    def clear(self, *keys):
        with self.lock:
            for k in keys:
                self.failures.pop(k, None)


def actor(request):
    """Who is acting, for the audit log."""
    user = getattr(request.state, "user", None)
    return user["name"] if user else "owner"


def install(app, config, users, secret_store):
    sessions, throttle = Sessions(secret_store), Throttle()
    process_token = secrets.token_urlsafe(32)
    origins = config.origins()

    def denied(status, detail):
        return JSONResponse({"detail": detail}, status_code=status, headers={"Cache-Control": "no-store"})

    def origin_ok(request):
        origin = request.headers.get("origin", "")
        own = str(request.base_url).rstrip("/")
        return origin in origins | {own} and request.headers.get("sec-fetch-site") != "cross-site"

    def users_exist():
        try:
            return users.count() > 0
        except Exception:            # no ledger yet, or before the users migration
            return False

    def session_user(request):
        cookie = request.cookies.get(COOKIE)
        found = sessions.read(cookie)
        if not found:
            return None, None
        user = users.get(found[0])
        if not user or user["session_version"] != found[1]:
            return None, None
        return user, cookie

    @app.middleware("http")
    async def protect(request: Request, call_next):
        path = request.url.path
        if not path.startswith("/api/"):
            return await call_next(request)            # the web app itself holds no data
        writing = request.method not in ("GET", "HEAD", "OPTIONS")
        if users_exist():
            user, cookie = session_user(request)
            request.state.user = user
            if path not in OPEN:
                if user is None:
                    return denied(401, "Sign in to continue.")
                if writing and (not origin_ok(request) or not hmac.compare_digest(
                        request.headers.get("x-finsoft-token", ""), sessions.csrf(cookie))):
                    return denied(403, "This request needs the app's session token and origin. Reload the app and retry.")
        else:
            request.state.user = None
            client = request.client.host if request.client else ""
            if not is_loopback(client):
                return denied(403, "This installation has no users yet; it serves only this computer. "
                                   "Create a user (python -m finsoft user add NAME) to allow sign-in from elsewhere.")
            if writing and path not in OPEN and (not origin_ok(request) or not hmac.compare_digest(
                    request.headers.get("x-finsoft-token", ""), process_token)):
                return denied(403, "Local request token and a permitted Origin are required. Reload the app and retry.")
        return await call_next(request)

    @app.get("/api/v1/session")
    def session(request: Request):
        if not users_exist():
            return {"auth": "none", "user": None, "token": process_token}
        user = request.state.user
        if user is None:
            return {"auth": "password", "user": None, "token": None}
        return {"auth": "password", "user": {"name": user["name"], "role": user["role"]},
                "token": sessions.csrf(request.cookies[COOKIE])}

    @app.post("/api/v1/session")
    def sign_in(value: SignIn, request: Request):
        if not users_exist():
            return denied(409, "This installation has no users; sign-in is not needed.")
        if not origin_ok(request):
            return denied(403, "Sign in from the app's own page.")
        address = "ip:" + (request.client.host if request.client else "")
        name = "name:" + value.name.lower()
        if throttle.blocked(address, name):
            return denied(429, "Too many failed sign-ins. Wait a minute and retry.")
        user = users.authenticate(value.name, value.password)
        if user is None:
            throttle.fail(address, name)
            return denied(401, "The name or password is wrong.")
        throttle.clear(name)
        cookie = sessions.issue(user)
        response = JSONResponse({"auth": "password", "user": {"name": user["name"], "role": user["role"]},
                                 "token": sessions.csrf(cookie)})
        response.set_cookie(COOKIE, cookie, max_age=LIFETIME, httponly=True, samesite="strict",
                            secure=config.public_https, path="/")
        return response

    @app.delete("/api/v1/session")
    def sign_out(request: Request):
        response = JSONResponse({"auth": "password" if users_exist() else "none", "user": None, "token": None})
        response.delete_cookie(COOKIE, path="/", httponly=True, samesite="strict", secure=config.public_https)
        return response

    return sessions
