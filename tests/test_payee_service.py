"""Payees for agents and the app (docs/payees.md): the list scoped to the caller's books, renaming, merging and aliases
through the service, the bank wording no payee is known for yet, entries posted by an agent linked to their payee,
and the MCP tools over them with their permissions."""

import json

import pytest

from finsoft.accounting.service import AccountingService
from finsoft.ledger import store
from finsoft.payees.service import PayeeError, PayeesService
from test_accounting import ACTOR, TODAY, entry, path, rows  # noqa: F401 (fixtures)
from test_mcp import call, client, connect, ledger  # noqa: F401 (fixtures)
from test_plaid import setup, tx


@pytest.fixture
def svc(path):  # noqa: F811
    return PayeesService(path)


def test_posting_links_the_payee_and_the_list_is_scoped(svc, path):  # noqa: F811
    accounting = AccountingService(path, today=lambda: TODAY)
    preview = accounting.post_entry(["acme"], entry(payee="First Bank"), ACTOR, dry_run=True)
    assert "First Bank is a new payee (see payees_list for the names in use)" in preview["warnings"]
    posted = accounting.post_entry(["acme"], entry(payee="First Bank"), ACTOR)
    bank = rows(path, "SELECT payee_id FROM entries WHERE id = ?", posted["entry"]["id"])[0]["payee_id"]
    again = accounting.post_entry(["acme"], entry(day="2026-03-02", payee="first bank"), ACTOR, dry_run=True)
    assert again["entry"]["payee"] == "First Bank" and not any("new payee" in w for w in again["warnings"])
    acme = svc.list(["acme"])
    assert [(p["name"], p["entries"]) for p in acme["payees"]] == [("First Bank", 1)]
    assert svc.list(["personal"])["payees"] == []                                   # another book's payee is not shown
    with pytest.raises(PayeeError, match="not use|may use"):
        svc.rename(["personal"], bank, "Mine now", "mcp:x")
    fresh = svc.create(["personal"], "Corner Store", "mcp:x")                         # not used yet: every book sees it
    assert [p["name"] for p in svc.list(["acme"])["payees"]] == ["First Bank", "Corner Store"]
    assert svc.list(["acme"], query="corner")["payees"][0]["id"] == fresh["id"]


def test_rename_merge_and_aliases(svc, path):  # noqa: F811
    accounting = AccountingService(path, today=lambda: TODAY)
    accounting.post_entry(["acme"], entry(payee="Hulu"), ACTOR)
    accounting.post_entry(["acme"], entry(day="2026-03-02", payee="Huluplus"), ACTOR)
    hulu, plus = (svc.list(["acme"], query=q)["payees"][0]["id"] for q in ("hulu", "huluplus"))
    got = svc.add_alias(["acme"], plus, "HLU*PLUS 123", ACTOR, memo="Hulu Plus")
    assert got["aliases"] == [{"id": got["aliases"][0]["id"], "kind": "text", "pattern": "hlu plus", "memo": "Hulu Plus", "origin": ACTOR}]
    with pytest.raises(PayeeError, match="already means Huluplus"):
        svc.add_alias(["acme"], hulu, "hlu plus", ACTOR)
    merged = svc.merge(["acme"], plus, hulu, ACTOR)
    assert merged["name"] == "Hulu" and [a["pattern"] for a in merged["aliases"]] == ["hlu plus"]
    assert {r["payee"] for r in rows(path, "SELECT payee FROM entries WHERE payee_id IS NOT NULL")} == {"Hulu"}
    assert svc.rename(["acme"], hulu, "Hulu LLC", ACTOR)["name"] == "Hulu LLC"
    removed = svc.remove_alias(["acme"], merged["aliases"][0]["id"], ACTOR)
    assert removed["aliases"] == []
    with pytest.raises(PayeeError, match="No payee"):
        svc.rename(["acme"], plus, "Back", ACTOR)                                       # merged away
    actions = [r["action"] for r in rows(path, "SELECT action FROM audit_log WHERE action LIKE 'payee%' ORDER BY id")]
    assert actions[-4:] == ["payee_alias_add", "payee_merge", "payee_rename", "payee_alias_remove"]


def test_unresolved_bank_wording(tmp_path):
    ledger, secrets, plaid, feed = setup(tmp_path)
    feed.add_item("public-sandbox-123", {"institution_id": "ins_1", "name": "Test Bank"})
    feed.map_account("p-visa", "visa")
    plaid.pages = [{"added": [tx("t-1", "p-visa", "2026-04-01", 9.5, "SQ *BLUEDOOR Cafe"),
                              tx("t-2", "p-visa", "2026-04-02", 7.25, "SQ *BLUEDOOR CAFE #2"),
                              tx("t-3", "p-visa", "2026-04-02", 95, "ANNUAL MEMBERSHIP FEE", category="BANK_FEES")], "next_cursor": "c"}]
    feed.run()
    svc = PayeesService(ledger)
    got = svc.unresolved(["personal"])
    assert got["total"] == 1                                                            # the fee is the bank's: not unresolved
    g = got["groups"][0]
    assert (g["pattern"], g["suggested_name"], g["processor"], g["count"], g["asked"], g["institution"]) == (
        "bluedoor cafe", "Bluedoor Cafe", "Square", 2, 2, "Test Bank")
    assert svc.unresolved(["acme"]) == {"groups": [], "total": 0}
    cafe = svc.create(["personal"], "Bluedoor Cafe", "mcp:x")
    svc.add_alias(["personal"], cafe["id"], "bluedoor cafe", "mcp:x")
    assert svc.unresolved(["personal"])["total"] == 0                                   # named now


def test_mcp_payee_tools(client, ledger):  # noqa: F811
    _, reader = connect(client, books=("personal",), scopes=("books:read",))
    _, writer = connect(client, books=("personal",), scopes=("books:read", "entries:write"))
    denied = call(client, reader["access_token"], "payee_create", {"name": "Hulu"}).json()["result"]
    assert denied["isError"] and "entries:write" in denied["content"][0]["text"]
    made = call(client, writer["access_token"], "payee_create", {"name": "Hulu"}).json()["result"]["structuredContent"]
    alias = call(client, writer["access_token"], "payee_alias_add", {"payee_id": made["id"], "pattern": "HLU*Hulu"}).json()["result"]
    assert alias["structuredContent"]["aliases"][0]["pattern"] == "hlu hulu"
    listed = call(client, reader["access_token"], "payees_list", {"query": "hlu"}).json()["result"]["structuredContent"]
    assert [p["name"] for p in listed["payees"]] == ["Hulu"]
    bad = call(client, writer["access_token"], "payee_rename", {"payee_id": "pay_nope", "name": "X"}).json()["result"]
    assert bad["isError"] and "No payee" in bad["content"][0]["text"]
    assert call(client, reader["access_token"], "payees_unresolved").json()["result"]["structuredContent"] == {"groups": [], "total": 0}
    log = json.loads(rows(ledger, "SELECT detail FROM audit_log WHERE action = 'payee_create'")[0]["detail"])
    assert log == {"name": "Hulu", "origin": "mcp:Test agent"}


def test_routes(client, ledger):  # noqa: F811
    from test_mcp import owner_headers
    h = owner_headers(client)
    assert client.post("/api/v1/payees", json={"book": "personal", "name": "Hulu"}).status_code == 403      # the owner's only
    assert client.get("/api/v1/payees?book=nope").status_code == 404
    hulu = client.post("/api/v1/payees", json={"book": "personal", "name": "Hulu"}, headers=h).json()
    plus = client.post("/api/v1/payees", json={"book": "personal", "name": "Huluplus"}, headers=h).json()
    got = client.post(f"/api/v1/payees/{plus['id']}/aliases", json={"book": "personal", "pattern": "HLU*PLUS"}, headers=h).json()
    assert [a["pattern"] for a in got["aliases"]] == ["hlu plus"]
    bad = client.post(f"/api/v1/payees/{hulu['id']}/aliases", json={"book": "personal", "pattern": "hlu plus"}, headers=h)
    assert bad.status_code == 422 and "already means Huluplus" in bad.json()["detail"]
    assert client.put(f"/api/v1/payees/{hulu['id']}", json={"book": "personal", "name": "Hulu LLC"}, headers=h).json()["name"] == "Hulu LLC"
    merged = client.post(f"/api/v1/payees/{plus['id']}/merge", json={"book": "personal", "into": hulu["id"]}, headers=h).json()
    assert merged["name"] == "Hulu LLC" and len(merged["aliases"]) == 1
    removed = client.post(f"/api/v1/payees/aliases/{merged['aliases'][0]['id']}/remove", json={"book": "personal"}, headers=h).json()
    assert removed["aliases"] == []
    listed = client.get("/api/v1/payees?book=personal").json()
    assert [p["name"] for p in listed["payees"]] == ["Hulu LLC"]
    assert client.get("/api/v1/payees/unresolved?book=personal").json() == {"groups": [], "total": 0}
    log = [r["action"] for r in rows(ledger, "SELECT action FROM audit_log WHERE action LIKE 'payee%' ORDER BY id")]
    assert log == ["payee_create", "payee_create", "payee_alias_add", "payee_rename", "payee_merge", "payee_alias_remove"]
    actor = rows(ledger, "SELECT actor FROM audit_log WHERE action = 'payee_rename'")[0]["actor"]
    assert actor and not actor.startswith("mcp:")


def test_split_rule_tool(client, ledger):  # noqa: F811
    _, writer = connect(client, books=("personal",), scopes=("books:read", "entries:write"))
    _, reader = connect(client, books=("personal",), scopes=("books:read",))
    made = call(client, writer["access_token"], "payee_create", {"name": "Phone Co"}).json()["result"]["structuredContent"]
    args = {"payee_id": made["id"], "owner": "personal", "example_amount": "100", "below": "300",
            "parts": [{"category_id": "fuel", "weight": "1"}, {"category_id": "groceries", "weight": "2"}]}
    assert call(client, reader["access_token"], "payee_split_rule_set", args).json()["result"]["isError"]
    shown = call(client, writer["access_token"], "payee_split_rule_set", {**args, "dry_run": True}).json()["result"]["structuredContent"]
    assert shown["status"] == "preview" and [x["amount"] for x in shown["example"]] == ["33.33", "66.67"]
    assert not rows(ledger, "SELECT 1 FROM rules WHERE kind = 'bank_payee'")
    assert call(client, writer["access_token"], "payee_split_rule_set", args).json()["result"]["structuredContent"]["status"] == "set"
    assert call(client, writer["access_token"], "payee_split_rule_set", {**args, "owner": "acme"}).json()["result"]["isError"]
    assert rows(ledger, "SELECT actor FROM audit_log WHERE action = 'rule_set'") == [{"actor": "mcp:Test agent"}]
