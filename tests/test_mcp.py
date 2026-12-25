"""The MCP server: OAuth registration, the owner's approval, tokens (PKCE, rotation, reuse, revocation), personal
tokens, and tools called with a bearer token."""

import base64
import hashlib
import json
import sqlite3
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from finsoft.api import create_app
from finsoft.mcp.scopes import SCOPES
from finsoft.security.secrets import memory_secrets
from finsoft.security.users import Users
from ledger_fixture import make_ledger

LOCAL = ("127.0.0.1", 50000)
ORIGIN = {"Origin": "http://testserver"}
REDIRECT = "http://127.0.0.1:33418/callback"
VERIFIER = "synthetic-pkce-verifier-0123456789-abcdefghijklmnopqrstuvwxyz"       # test value only
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).decode().rstrip("=")
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@pytest.fixture
def ledger(tmp_path):
    return make_ledger(tmp_path / "finsoft.sqlite")


@pytest.fixture
def client(tmp_path, ledger):
    app = create_app(tmp_path, ledger_path=ledger, ingestion_database=tmp_path / "i.sqlite", run_worker=False, secrets=memory_secrets())
    with TestClient(app, client=LOCAL) as c:
        yield c


def owner_headers(client):
    return {"X-Finsoft-Token": client.get("/api/v1/session").json()["token"], **ORIGIN}


def register(client, **extra):
    body = {"redirect_uris": [REDIRECT], "client_name": "Test agent", "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"], **extra}
    return client.post("/register", json=body)


def authorize(client, client_id, scope="property:read purchases:write"):
    response = client.get("/authorize", params={"response_type": "code", "client_id": client_id, "redirect_uri": REDIRECT,
                                               "code_challenge": CHALLENGE, "code_challenge_method": "S256", "state": "s-1",
                                               "scope": scope}, follow_redirects=False)
    assert response.status_code == 302, response.text
    location = response.headers["location"]
    assert "/connect/" in location
    return location.rsplit("/", 1)[1]


def token(client, **form):
    return client.post("/token", data=form)


def connect(client, books=("personal",), scopes=("property:read", "purchases:write")):
    client_id = register(client).json()["client_id"]
    request_id = authorize(client, client_id)
    approved = client.post(f"/api/v1/mcp/requests/{request_id}/approve", json={"scopes": list(scopes), "books": list(books)},
                           headers=owner_headers(client))
    assert approved.status_code == 200, approved.text
    code = parse_qs(urlsplit(approved.json()["redirect"]).query)["code"][0]
    issued = token(client, grant_type="authorization_code", code=code, redirect_uri=REDIRECT, client_id=client_id, code_verifier=VERIFIER)
    assert issued.status_code == 200, issued.text
    return client_id, issued.json()


def call(client, access, tool, arguments=None):
    response = client.post("/mcp", headers={**MCP_HEADERS, "Authorization": f"Bearer {access}"},
                           json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments or {}}})
    return response


def test_metadata_and_registration(client):
    meta = client.get("/.well-known/oauth-authorization-server").json()
    assert meta["code_challenge_methods_supported"] == ["S256"] and meta["registration_endpoint"].endswith("/register")
    assert set(meta["scopes_supported"]) == set(SCOPES)
    resource = client.get("/.well-known/oauth-protected-resource/mcp").json()
    assert resource["resource"].endswith("/mcp")
    assert register(client).status_code == 201
    bad = register(client, redirect_uris=["http://evil.test/callback"])
    assert bad.status_code == 400 and bad.json()["error"] == "invalid_redirect_uri"
    assert client.post("/mcp", headers=MCP_HEADERS, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 401


def test_the_owner_approves_and_the_agent_calls_tools(client, ledger):
    client_id = register(client).json()["client_id"]
    request_id = authorize(client, client_id, scope="property:read")
    shown = client.get(f"/api/v1/mcp/requests/{request_id}").json()
    assert shown["client"] == "Test agent" and shown["requested"] == ["property:read"] and shown["redirect"] == REDIRECT
    assert client.post(f"/api/v1/mcp/requests/{request_id}/approve", json={"scopes": ["property:read"], "books": ["personal"]},
                       headers=ORIGIN).status_code == 403                                   # the app's own token is required
    assert client.post(f"/api/v1/mcp/requests/{request_id}/approve", json={"scopes": ["root"], "books": ["personal"]},
                       headers=owner_headers(client)).status_code == 422
    approved = client.post(f"/api/v1/mcp/requests/{request_id}/approve", json={"scopes": ["property:read"], "books": ["personal"]},
                           headers=owner_headers(client)).json()
    query = parse_qs(urlsplit(approved["redirect"]).query)
    assert approved["redirect"].startswith(REDIRECT) and query["state"] == ["s-1"]
    code = query["code"][0]
    assert client.get(f"/api/v1/mcp/requests/{request_id}").status_code == 404             # answered
    # PKCE: the wrong verifier is refused; the code works once
    assert token(client, grant_type="authorization_code", code=code, redirect_uri=REDIRECT, client_id=client_id,
                 code_verifier="x" * 50).status_code == 400
    issued = token(client, grant_type="authorization_code", code=code, redirect_uri=REDIRECT, client_id=client_id, code_verifier=VERIFIER)
    assert issued.status_code == 200 and issued.json()["scope"] == "property:read"
    assert token(client, grant_type="authorization_code", code=code, redirect_uri=REDIRECT, client_id=client_id,
                 code_verifier=VERIFIER).status_code == 400
    access = issued.json()["access_token"]
    listed = client.post("/mcp", headers={**MCP_HEADERS, "Authorization": f"Bearer {access}"},
                         json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).json()
    assert "whoami" in {t["name"] for t in listed["result"]["tools"]}
    result = call(client, access, "whoami").json()["result"]
    who = result["structuredContent"]
    assert who["connection"] == "Test agent" and who["books"] == [{"id": "personal", "name": "Personal"}]
    assert [p["scope"] for p in who["permissions"]] == ["property:read"]
    assert call(client, "fs_at_not-a-token", "whoami").status_code == 401
    db = sqlite3.connect(ledger)
    assert db.execute("SELECT last_tool FROM oauth_grants").fetchone()[0] == "whoami"
    stored = [r[0] for r in db.execute("SELECT token_hash FROM oauth_tokens")]
    assert access not in stored and hashlib.sha256(access.encode()).hexdigest() in stored          # hashes only
    assert db.execute("SELECT count(*) FROM audit_log WHERE action = 'mcp_approve'").fetchone()[0] == 1


def test_refresh_rotates_and_reuse_revokes(client):
    client_id, issued = connect(client)
    rotated = token(client, grant_type="refresh_token", refresh_token=issued["refresh_token"], client_id=client_id)
    assert rotated.status_code == 200 and rotated.json()["refresh_token"] != issued["refresh_token"]
    access = rotated.json()["access_token"]
    assert call(client, access, "whoami").status_code == 200
    # the first refresh token used again: someone else has it — the whole grant ends
    assert token(client, grant_type="refresh_token", refresh_token=issued["refresh_token"], client_id=client_id).status_code == 400
    assert call(client, access, "whoami").status_code == 401
    assert client.get("/api/v1/mcp").json()["apps"] == []


def test_deny_revoke_and_reconnect(client):
    client_id = register(client).json()["client_id"]
    request_id = authorize(client, client_id)
    denied = client.post(f"/api/v1/mcp/requests/{request_id}/deny", headers=owner_headers(client)).json()
    assert parse_qs(urlsplit(denied["redirect"]).query)["error"] == ["access_denied"]
    client_id, issued = connect(client)
    apps = client.get("/api/v1/mcp").json()["apps"]
    assert [(a["name"], a["books"], a["scopes"]) for a in apps] == [("Test agent", ["personal"], ["property:read", "purchases:write"])]
    # connecting the same client again replaces its earlier approval
    _, again = connect(client)
    assert len(client.get("/api/v1/mcp").json()["apps"]) == 2              # two registrations, one grant each
    revoked = client.post(f"/api/v1/mcp/apps/{apps[0]['id']}/revoke", headers=owner_headers(client))
    assert revoked.status_code == 200
    assert call(client, issued["access_token"], "whoami").status_code == 401
    assert call(client, again["access_token"], "whoami").status_code == 200


def test_personal_tokens(client):
    made = client.post("/api/v1/mcp/tokens", json={"name": "Nightly agent", "scopes": ["purchases:write"], "books": ["personal"]},
                       headers=owner_headers(client))
    assert made.status_code == 200
    personal = made.json()["token"]
    who = call(client, personal, "whoami").json()["result"]["structuredContent"]
    assert who["connection"] == "Nightly agent" and [p["scope"] for p in who["permissions"]] == ["purchases:write"]
    assert all("token" not in json.dumps(a) or personal not in json.dumps(a) for a in client.get("/api/v1/mcp").json()["apps"])
    client.post(f"/api/v1/mcp/apps/{made.json()['id']}/revoke", headers=owner_headers(client))
    assert call(client, personal, "whoami").status_code == 401


def test_only_an_owner_approves(tmp_path, ledger):
    users = Users(ledger)
    users.add("owner", "synthetic-test-passphrase")          # test values only
    users.add("viewer", "synthetic-test-passphrase", role="viewer")
    app = create_app(tmp_path, ledger_path=ledger, ingestion_database=tmp_path / "i.sqlite", run_worker=False, secrets=memory_secrets())
    with TestClient(app, client=LOCAL) as c:
        client_id = register(c).json()["client_id"]
        request_id = authorize(c, client_id)
        assert c.get(f"/api/v1/mcp/requests/{request_id}").status_code == 401             # sign in first
        signed = c.post("/api/v1/session", json={"name": "viewer", "password": "synthetic-test-passphrase"}, headers=ORIGIN).json()
        assert c.post(f"/api/v1/mcp/requests/{request_id}/approve", json={"scopes": ["property:read"], "books": ["personal"]},
                      headers={"X-Finsoft-Token": signed["token"], **ORIGIN}).status_code == 403
        signed = c.post("/api/v1/session", json={"name": "owner", "password": "synthetic-test-passphrase"}, headers=ORIGIN).json()
        assert c.post(f"/api/v1/mcp/requests/{request_id}/approve", json={"scopes": ["property:read"], "books": ["personal"]},
                      headers={"X-Finsoft-Token": signed["token"], **ORIGIN}).status_code == 200
        assert sqlite3.connect(ledger).execute("SELECT approved_by FROM oauth_grants").fetchone()[0] == "owner"


def test_approving_a_client_again_replaces_its_grant(client):
    client_id = register(client).json()["client_id"]
    tokens = []
    for _ in range(2):
        request_id = authorize(client, client_id)
        approved = client.post(f"/api/v1/mcp/requests/{request_id}/approve", json={"scopes": ["property:read"], "books": ["personal"]},
                               headers=owner_headers(client)).json()
        code = parse_qs(urlsplit(approved["redirect"]).query)["code"][0]
        tokens.append(token(client, grant_type="authorization_code", code=code, redirect_uri=REDIRECT, client_id=client_id,
                            code_verifier=VERIFIER).json()["access_token"])
    assert len(client.get("/api/v1/mcp").json()["apps"]) == 1
    assert call(client, tokens[0], "whoami").status_code == 401 and call(client, tokens[1], "whoami").status_code == 200


def test_property_tools(client, ledger):
    _, read_only = connect(client, scopes=("property:read",))
    listed = call(client, read_only["access_token"], "property_list").json()["result"]
    house = listed["structuredContent"]["properties"][0]
    assert (house["id"], house["cost"], house["value"], house["loans"][0]["name"]) == ("house", "500000.00", "500000.00", "Mortgage")
    refused = call(client, read_only["access_token"], "property_set_value", {"account_id": "house", "value": "520000", "source": "Estimator",
                                                                          "as_of": "2026-01-15"}).json()["result"]
    assert refused["isError"] and "property:write" in refused["content"][0]["text"]
    _, writer = connect(client, scopes=("property:read", "property:write"))
    bad = call(client, writer["access_token"], "property_set_value", {"account_id": "chk", "value": "1", "source": "x"}).json()["result"]
    assert bad["isError"] and "No property account" in bad["content"][0]["text"]
    done = call(client, writer["access_token"], "property_set_value", {"account_id": "house", "value": "900000", "source": "Estimator",
                                                                       "as_of": "2026-01-15", "url": "https://estimates.example/h"}).json()["result"]
    assert done["structuredContent"]["status"] == "waiting_for_owner"
    db = sqlite3.connect(ledger)
    assert db.execute("SELECT origin FROM account_valuations").fetchone()[0] == "mcp:Test agent"
    # the owner answers on the Questions page
    question = next(q for q in client.get("/api/v1/questions?book=personal").json()["questions"] if q["kind"] == "property_value")
    assert question["valuation"]["value"] == "900000.00" and question["options"] == ["accept", "reject"]
    answered = client.post(f"/api/v1/questions/{question['id']}/answer", json={"action": "accept"}, headers=owner_headers(client))
    assert answered.status_code == 200, answered.text
    assert client.get("/api/v1/books/personal/accounts/house/snapshot").json()["value"] == "900000.00"


def test_purchase_tools(client, ledger):
    _, granted = connect(client, scopes=("purchases:write",))
    access = granted["access_token"]
    cats = call(client, access, "categories_list").json()["result"]["structuredContent"]["categories"]
    assert any(c["path"] == "Auto:Fuel" for c in cats)
    order = {"merchant": "Shopmart", "order_ref": "A-9", "ordered_on": "2026-01-10", "total": "10.00",
             "items": [{"name": "Apples", "amount": "10.00", "category": "groceries"}],
             "payments": [{"amount": "10.00", "paid_on": "2026-01-10", "card_last4": "4242"}]}
    done = call(client, access, "purchases_submit", {"orders": [order, {**order, "order_ref": "A-10", "total": "11.00"}]}).json()["result"]
    results = done["structuredContent"]["purchases"]
    assert [r["outcome"] for r in results] == ["stored", "rejected"] and results[0]["payments"][0]["status"] == "unmatched"
    again = call(client, access, "purchases_submit", {"orders": [order]}).json()["result"]["structuredContent"]["purchases"][0]
    assert again["outcome"] == "unchanged"
    listed = call(client, access, "purchases_status", {"merchant": "Shopmart"}).json()["result"]["structuredContent"]["purchases"]
    assert [p["order_ref"] for p in listed] == ["A-9"] and listed[0]["items"][0]["category"] == "groceries"
    assert call(client, access, "purchases_unmatched_charges", {"merchant": "Shopmart"}).json()["result"]["structuredContent"] == {"charges": []}
    assert call(client, access, "cards_list").json()["result"]["structuredContent"] == {"cards": []}
    _, other = connect(client, scopes=("property:read",))
    assert call(client, other["access_token"], "purchases_submit", {"orders": [order]}).json()["result"]["isError"]
    assert call(client, other["access_token"], "cards_list").json()["result"]["isError"]
    assert sqlite3.connect(ledger).execute("SELECT origin FROM purchases").fetchone()[0] == "mcp:Test agent"


def test_the_owner_changes_an_apps_permissions(client, ledger):
    client_id, issued = connect(client, scopes=("property:read",))
    access = issued["access_token"]
    assert call(client, access, "categories_list").json()["result"]["isError"]
    grant = client.get("/api/v1/mcp").json()["apps"][0]["id"]
    assert client.post(f"/api/v1/mcp/apps/{grant}/permissions", json={"scopes": ["root"], "books": ["personal"]},
                       headers=owner_headers(client)).status_code == 422
    assert client.post(f"/api/v1/mcp/apps/{grant}/permissions", json={"scopes": [], "books": ["personal"]},
                       headers=owner_headers(client)).status_code == 422
    changed = client.post(f"/api/v1/mcp/apps/{grant}/permissions", json={"scopes": ["property:read", "purchases:write"],
                                                                         "books": ["personal", "acme"]}, headers=owner_headers(client))
    assert changed.status_code == 200 and changed.json()["apps"][0]["books"] == ["personal", "acme"]
    who = call(client, access, "whoami").json()["result"]["structuredContent"]          # the same token, at once
    assert [p["scope"] for p in who["permissions"]] == ["property:read", "purchases:write"] and len(who["books"]) == 2
    assert not call(client, access, "categories_list").json()["result"].get("isError")
    rotated = token(client, grant_type="refresh_token", refresh_token=issued["refresh_token"], client_id=client_id).json()
    assert rotated["scope"] == "property:read purchases:write"
    assert sqlite3.connect(ledger).execute("SELECT count(*) FROM audit_log WHERE action = 'mcp_change'").fetchone()[0] == 1
