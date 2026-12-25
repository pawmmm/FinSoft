"""Sources page: connections by category, the accounts and assets that rely on each, and API keys
(only a fragment is ever returned; a new key goes to the Keychain)."""

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from finsoft.security.secrets import MemoryStore, SecurityCliStore
from finsoft.connections.service import ConnectionsService
from finsoft.ledger import store
from finsoft.ledger.read import LedgerFile
from ledger_fixture import make_ledger
from finsoft.security.secrets import memory_secrets

LOCAL = ("127.0.0.1", 50000)


class FakeRepo:
    def __init__(self):
        self.creds = [
            {"id": "k1", "provider": "infura", "label": "key", "configured": 1},
            {"id": "p1", "provider": "utxo", "label": "public", "configured": 1},
            {"id": "x1", "provider": "kraken", "label": "exchange", "configured": 1},
            {"id": "g1", "provider": "getblock", "label": "unused", "configured": 0},
        ]
        self.srcs = [
            {"id": "s1", "provider": "infura", "label": "Ledger · Ethereum", "credential_id": "k1", "config": {"address": "0xABC"}},
            {"id": "s2", "provider": "solana", "label": "Phantom · Solana", "credential_id": "k1", "config": {"address": "So1"}},
            {"id": "s3", "provider": "utxo", "label": "Ledger · bitcoin", "credential_id": "p1", "config": {"address": "bc1q"}},
            {"id": "s4", "provider": "infura", "label": "Kraken · funding proofs", "credential_id": "k1", "config": {}},
            {"id": "s5", "provider": "kraken", "label": "Kraken", "credential_id": "x1", "config": {}},
            {"id": "s6", "provider": "manual", "label": "Old exports", "credential_id": "p1", "config": {}},
            {"id": "s7", "provider": "infura", "label": "Empty wallet · Ethereum", "credential_id": "k1", "config": {"address": "0xnone"}},
        ]
        self.marked = []

    def credentials(self):
        return [dict(c) for c in self.creds]

    def sources(self):
        return [dict(s) for s in self.srcs]

    def configured(self, credential_id):
        self.marked.append(credential_id)


class FakeKeychain:
    def __init__(self):
        self.items = {"k1": {"api_key": "infura-secret-1234"}}

    def get(self, ref):
        return self.items[ref]

    def set(self, ref, value):
        self.items[ref] = value


class FakeBooks:
    def books(self):
        return [{"id": "home", "owners": ["personal", "retirement"]}, {"id": "acme", "owners": ["acme"]}]


@pytest.fixture
def service(tmp_path):
    ledger = make_ledger(tmp_path / "ledger.sqlite")
    db = store.connect(ledger)
    db.executemany("INSERT OR IGNORE INTO assets (id, kind, symbol) VALUES (?, 'crypto', ?)", [(c, c) for c in ("SOL", "DOT", "LINK")])
    db.executemany("INSERT INTO prices VALUES (?,?,?,?,?)", [
        ("SOL", "2026-01-01T23:59:59Z", "100", "Coinbase+Kraken", "market"), ("MATIC", "2026-01-01T23:59:59Z", "1", "Coinbase", "market"),
        ("DOT", "2026-01-01T23:59:59Z", "0.01", "Recorded DOT sale prices", "recorded"),
        ("LINK", "2026-01-01T23:59:59Z", "0.01", "DefiLlama+CoinGecko (ethereum:0x5149)", "valuation"),
        ("DOT", "2026-01-02T23:59:59Z", "0.02", "DefiLlama (coingecko:polkadot)", "valuation")])
    db.execute("UPDATE accounts SET name = 'Ledger' WHERE id = 'w1'")
    db.commit()
    db.close()
    prices = MemoryStore({("test", "cg"): "coingecko-key-WXYZ"})
    svc = ConnectionsService(FakeRepo(), LedgerFile(ledger), FakeBooks(), FakeKeychain(),
                             price_keys={"CoinGecko": {"service": "test", "account": "cg"}}, price_store=prices)
    svc.prices = prices.items
    return svc


def by_id(listing):
    return {c["id"]: c for cat in listing["categories"] for c in cat["connections"]}


def test_categories_history_and_prices(service):
    listing = service.list()
    assert [c["id"] for c in listing["categories"]] == ["public"]           # institutions connect through Plaid
    conns = by_id(listing)
    # exchange APIs and file sources are not connections
    assert not {"chain:kraken", "chain:manual", "institution:kraken"} & set(conns)
    infura = conns["chain:infura"]
    # wallets by address (Solana syncs through Infura); evidence captures without an address are not accounts;
    # a synced wallet with no ledger account is listed by name without a link
    assert [(a["name"], a["id"], a["book"]) for a in infura["history"]] == [
        ("Empty wallet", None, None), ("Ledger", "w1", "home"), ("Phantom", "w2", "home")]
    assert infura["key"] == {"required": True, "configured": True, "fragment": "…1234"}
    assert conns["chain:utxo"]["key"]["required"] is False and [a["name"] for a in conns["chain:utxo"]["history"]] == ["Ledger"]
    assert conns["chain:getblock"]["history"] == [] and conns["chain:getblock"]["key"]["configured"] is False
    # price feeds from the ledger's price tables; renamed coins show their current ticker; a recorded price is not a feed
    assert [p["ticker"] for p in conns["prices:coinbase"]["prices"]] == ["BTC", "ETH", "POL", "SOL"]
    assert [p["coin"] for p in conns["prices:kraken"]["prices"]] == ["BTC", "SOL"]
    assert [p["coin"] for p in conns["prices:defillama"]["prices"]] == ["DOT", "LINK", "MATIC"]
    assert conns["prices:coingecko"]["key"] == {"required": True, "configured": True, "fragment": "…WXYZ"}
    assert conns["prices:coinbase"]["key"]["required"] is False
    assert not any("Recorded" in c["name"] for c in conns.values())
    assert "infura-secret" not in json.dumps(listing) and "coingecko-key" not in json.dumps(listing)
    home = by_id(service.list("home"))                                      # one book: its accounts only
    assert [a["name"] for a in home["chain:infura"]["history"]] == ["Ledger", "Phantom"]
    assert "prices:coinbase" in home and "chain:getblock" in home          # price feeds and unused keyed services
    assert [p["coin"] for p in home["prices:coinbase"]["prices"]] == ["BTC", "ETH"]        # the coins the book holds
    acme = by_id(service.list("acme"))
    assert "chain:utxo" not in acme
    assert {c: [p["coin"] for p in v["prices"]] for c, v in acme.items() if c.startswith("prices:")} == {"prices:coinbase": ["ETH"]}   # its coins only
    with pytest.raises(KeyError):
        service.list("nope")


def test_keys_are_replaced_never_returned(service):
    assert service.set_key("chain:infura", "new-infura-key-9876") == {"required": True, "configured": True, "fragment": "…9876"}
    assert service.keychain.items["k1"] == {"api_key": "new-infura-key-9876"} and service.repo.marked == ["k1"]
    assert service.set_key("prices:coingecko", "CG-new-key-0001")["fragment"] == "…0001"
    assert service.prices[("test", "cg")] == "CG-new-key-0001"
    with pytest.raises(ValueError, match="public"):
        service.set_key("chain:utxo", "whatever-key")
    with pytest.raises(ValueError, match="public"):
        service.set_key("prices:coinbase", "whatever-key")
    with pytest.raises(ValueError):
        service.set_key("chain:infura", 'bad key "quoted"')
    with pytest.raises(KeyError):
        service.set_key("chain:nothing", "whatever-key")


def test_security_cli_item_passes_the_key_on_stdin():
    calls = []

    class Done:
        returncode, stdout, stderr = 0, "secret-value\n", ""

    def run(args, **kw):
        calls.append((args, kw.get("input")))
        return Done()

    item = SecurityCliStore(runner=run)
    assert item.get("svc", "acct") == "secret-value"
    item.set("svc", "acct", "abcdEFGH1234")
    args, stdin = calls[-1]
    assert args == ["security", "-i"] and "abcdEFGH1234" in stdin and "abcdEFGH1234" not in " ".join(args)
    with pytest.raises(ValueError):
        item.set("svc", "acct", 'x"; rm -rf /')


def test_connections_http(tmp_path, monkeypatch, service):
    import finsoft.api
    monkeypatch.setattr(finsoft.api, "ConnectionsService", lambda *args, **kw: service)
    app = finsoft.api.create_app(tmp_path, ingestion_database=tmp_path / "i.sqlite", run_worker=False, secrets=memory_secrets())
    client = TestClient(app, client=LOCAL)
    assert by_id(client.get("/api/v1/connections").json())["chain:infura"]["key"]["fragment"] == "…1234"
    url = "/api/v1/connections/chain:infura/key"
    assert client.put(url, json={"key": "brand-new-key-5555"}).status_code == 403          # no session token
    headers = {"X-Finsoft-Token": client.get("/api/v1/session").json()["token"], "Origin": "http://testserver"}
    done = client.put(url, json={"key": "brand-new-key-5555"}, headers=headers)
    assert done.status_code == 200 and done.json()["key"]["fragment"] == "…5555" and "brand-new" not in done.text
    assert client.put("/api/v1/connections/chain:utxo/key", json={"key": "abcdefgh"}, headers=headers).status_code == 422
    assert client.put("/api/v1/connections/bad id/key", json={"key": "abcdefgh"}, headers=headers).status_code == 422
    assert client.put("/api/v1/connections/chain:nothing/key", json={"key": "abcdefgh"}, headers=headers).status_code == 404
