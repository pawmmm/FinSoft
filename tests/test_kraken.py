"""Kraken connected directly (read-only API key), against a fake Kraken that checks every request's signature:
connecting, paging the ledger, trades with lots, staking rewards, spot ↔ staking moves, dollar transfers paired with
the bank, coin transfers waiting for the wallet's feed, the balance check, and the HTTP routes."""

import base64
import hashlib
import hmac
import json
import sqlite3
import urllib.parse
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from finsoft.api import create_app
from finsoft.feeds.kraken.feed import coin
from finsoft.feeds.kraken.feed import ExchangeFeed
from finsoft.ledger import store
from finsoft.ledger.store import Entry, Ledger, Line
from finsoft.security.secrets import memory_secrets
from test_plaid import FakePlaid, rows, setup as plaid_setup, tx

CLOCK = lambda: datetime(2026, 4, 5, 12, tzinfo=timezone.utc)
KEY = {"api_key": "K" * 56, "api_secret": base64.b64encode(b"s" * 64).decode()}
T = lambda day, hour=12: str(datetime.fromisoformat(f"{day}T{hour:02d}:00:00+00:00").timestamp())


def entry(lid, refid, day, type_, asset, amount, fee="0", subtype=""):
    return lid, {"refid": refid, "time": T(day), "type": type_, "subtype": subtype, "aclass": "currency", "asset": asset,
                 "amount": amount, "fee": fee, "balance": "0"}


class FakeKraken:
    def __init__(self):
        self.ledger = dict([
            entry("L0", "R0", "2025-12-01", "trade", "XXBT", "0.3"), entry("L0b", "R0", "2025-12-01", "trade", "ZUSD", "-20000"),
            entry("L7", "R7", "2026-03-20", "deposit", "XETH", "1"),
            entry("L1a", "R1", "2026-04-01", "trade", "ZUSD", "-7000", "10", "tradespot"),
            entry("L1b", "R1", "2026-04-01", "trade", "XXBT", "0.1", subtype="tradespot"),
            entry("L2", "R2", "2026-04-02", "staking", "ETH2.S", "0.01"),
            entry("L3a", "R3", "2026-04-02", "transfer", "XETH", "-0.5", subtype="spottostaking"),
            entry("L3b", "R3", "2026-04-02", "transfer", "ETH2.S", "0.5", subtype="stakingfromspot"),
            entry("L5", "R5", "2026-04-02", "deposit", "ZUSD", "500"),
            entry("L4a", "R4", "2026-04-03", "trade", "XXBT", "-0.5", subtype="tradespot"),
            entry("L4b", "R4", "2026-04-03", "trade", "ZUSD", "35000", "50", "tradespot"),
            entry("L6", "R6", "2026-04-04", "withdrawal", "XXBT", "-0.2", "0.0001")])
        self.balances = {"XXBT": "0.3999", "ZUSD": "28440", "XETH": "0.5", "ETH2.S": "0.51"}
        self.calls, self.nonces = [], []

    def __call__(self, url, body, headers):
        path = url.split("api.kraken.com", 1)[1]
        params = dict(urllib.parse.parse_qsl(body))
        assert headers["API-Key"] == KEY["api_key"]
        digest = hashlib.sha256((params["nonce"] + body).encode()).digest()
        expected = base64.b64encode(hmac.new(base64.b64decode(KEY["api_secret"]), path.encode() + digest, hashlib.sha512).digest()).decode()
        if headers["API-Sign"] != expected:
            return 200, {"error": ["EAPI:Invalid signature"]}
        assert not self.nonces or int(params["nonce"]) > self.nonces[-1]
        self.nonces.append(int(params["nonce"]))
        self.calls.append((path, params))
        if path == "/0/private/Balance":
            return 200, {"error": [], "result": self.balances}
        if path == "/0/private/Ledgers":
            start = float(params.get("start", 0))
            items = sorted(((k, v) for k, v in self.ledger.items() if float(v["time"]) >= start), key=lambda kv: -float(kv[1]["time"]))
            ofs = int(params["ofs"])
            return 200, {"error": [], "result": {"ledger": dict(items[ofs:ofs + 4]), "count": len(items)}}   # pages of 4
        raise AssertionError(path)


def world(tmp_path):
    ledger, secrets, plaid, banks = plaid_setup(tmp_path)
    banks.add_item("public-sandbox-123", {"name": "Test Bank"})
    banks.map_account("p-chk", "chk")
    plaid.pages = [{"added": [tx("b-kr", "p-chk", "2026-04-01", 500, "KRAKEN DEPOSIT", category="TRANSFER_OUT",
                                 detailed="TRANSFER_OUT_INVESTMENT_AND_RETIREMENT_FUNDS")], "next_cursor": "c1"}]
    banks.run()
    db = store.connect(ledger)
    with db:                                                    # the wallet's feed already posted the ETH deposit to Kraken
        Ledger(db, "test").post(Entry("2026-03-20", "transfer", "manual", [Line("w2", "0", "ETH", "-1", "principal", network="ethereum"),
                                                                         Line("ex", "0", "ETH", "1", "principal", network="ethereum")]))
    db.close()
    secrets.app.set("org.finsoft.local.ingestion", "cred-1", json.dumps(KEY))
    sync = tmp_path / "sync.sqlite"
    s = sqlite3.connect(sync)
    s.execute("CREATE TABLE credentials (id TEXT, provider TEXT, label TEXT, configured INTEGER, last_nonce INTEGER)")
    s.execute("INSERT INTO credentials VALUES ('cred-1', 'kraken', 'Kraken key', 1, 0)")
    s.commit()
    s.close()
    kraken = FakeKraken()
    feed = ExchangeFeed(ledger, secrets.app, kraken, clock=CLOCK, ingestion_path=sync)
    return ledger, secrets, kraken, feed, banks


def test_asset_codes():
    assert [coin(c) for c in ("XXBT", "XXBT.F", "ETH2.S", "TAO.B", "ZUSD", "USDC", "XETH", "POL")] == \
        ["BTC", "BTC", "ETH", "TAO", "USD", "USDC", "ETH", "MATIC"]                    # a renamed coin: the books' id


def test_kraken_connect_sync_and_classify(tmp_path):
    ledger, secrets, kraken, feed, banks = world(tmp_path)
    db = store.connect(ledger)
    assert feed.status(db)["found_keys"] == [{"id": "cred-1", "label": "Kraken key"}]
    db.close()
    feed.connect("ex", key_ref="cred-1")
    db = sqlite3.connect(ledger)
    with db:
        db.execute("UPDATE exchange_connections SET start = '2026-03-15'")
    db.close()
    assert feed.run()["added"] == 10                                               # 2025's trade is before the start: not read
    assert [c for c in kraken.calls if c[0] == "/0/private/Ledgers"][0][1].get("start")     # from before the start, not all history
    st = {r["refid"]: r["status"] for r in rows(ledger, "SELECT refid, status FROM exchange_entries")}
    assert st == {"R7": "covered", "R1": "posted", "R2": "posted", "R3": "ignored", "R5": "posted",
                  "R4": "posted", "R6": "waiting"}

    names = lambda: {r["id"]: r["name"] for r in rows(ledger, "SELECT id, name FROM accounts")}
    lines = lambda ref: [(names()[r["account_id"]], r["asset_id"], r["amount"], r["quantity"]) for r in rows(
        ledger, "SELECT l.* FROM lines l JOIN entries e ON e.id = l.entry_id WHERE e.external_id = ? AND e.origin = 'feed:kraken' "
                "ORDER BY l.position", ref)]
    assert lines("R1") == [("Kraken", "USD", "-7010", "-7010"), ("Kraken", "BTC", "7010", "0.1")]            # the fee is in the cost
    assert lines("R2") == [("Kraken", "ETH", "25", "0.01"), ("Crypto rewards and staking", None, "-25", None)]
    assert lines("R4") == [("Kraken", "BTC", "0", "-0.5"), ("Realized gain/loss — basis unknown", None, "-34950", None),
                           ("Kraken", "USD", "34950", "34950")]                                              # FIFO: the 2022 lot, no cost
    assert lines("R5") == [("Kraken", "USD", "500", "500"), ("Transfers in transit", None, "-500", None)]
    bank = rows(ledger, "SELECT status, entry_id FROM bank_transactions WHERE id = 'b-kr'")[0]
    assert bank["status"] == "posted"
    assert {r["account_id"] for r in rows(ledger, "SELECT account_id FROM lines WHERE entry_id = ?", bank["entry_id"])} == {"chk", "transit"}
    assert rows(ledger, "SELECT cost FROM lots WHERE account_id = 'ex' AND asset_id = 'BTC' AND origin = 'purchase'")[0]["cost"] == "7010"
    assert rows(ledger, "SELECT custody FROM accounts WHERE id = 'ex'")[0]["custody"] == "broker"

    db = store.connect(ledger)
    with db:                                                    # the wallet's feed posts the BTC withdrawal it received
        Ledger(db, "test").post(Entry("2026-04-04", "transfer", "manual", [Line("ex", "0", "BTC", "-0.2", "principal", network="bitcoin"),
                                                                         Line("w1", "0", "BTC", "0.2", "principal", network="bitcoin")]))
    db.close()
    feed.classify()
    assert rows(ledger, "SELECT status, reason FROM exchange_entries WHERE refid = 'R6'")[0] == \
        {"status": "covered", "reason": "already in the books; Kraken's fee posted apart"}
    assert lines("R6") == [("Kraken", "BTC", "0", "-0.0001"), ("Realized gain/loss — basis unknown", None, "-7", None),
                           ("Network and exchange fees", None, "7", None)]                                  # 0.0001 BTC at $70,000
    feed.run()                                                                     # again: nothing twice
    assert rows(ledger, "SELECT count(*) n FROM entries WHERE origin = 'feed:kraken' AND status = 'posted'")[0]["n"] == 5
    assert kraken.nonces == sorted(set(kraken.nonces))

    st = feed.status()["connections"][0]
    by = {c["coin"]: c for c in st["coins"]}
    assert by["ETH"]["kraken"] == "1.01" and by["USD"]["kraken"] == "28440"
    assert "waiting" not in st["counts"]
    db = sqlite3.connect(ledger)
    assert not db.execute("""SELECT l.entry_id FROM lines l JOIN accounts a ON a.id = l.account_id JOIN entries e ON e.id = l.entry_id
                             WHERE e.status = 'posted' GROUP BY 1, a.entity_id HAVING abs(sum(CAST(l.amount AS REAL))) > 1e-9""").fetchall()


def test_refused_key_and_routes(tmp_path):
    ledger, secrets, kraken, feed, banks = world(tmp_path)
    kraken.balances = None
    secrets.app.set("org.finsoft.local.ingestion", "cred-1", json.dumps({**KEY, "api_secret": base64.b64encode(b"x" * 64).decode()}))
    try:
        feed.connect("ex", key_ref="cred-1")
        raise AssertionError("a refused key must not connect")
    except Exception as error:
        assert "Invalid signature" in str(error)
    assert not rows(ledger, "SELECT 1 FROM exchange_connections")
    app = create_app(tmp_path, ledger_path=ledger, ingestion_database=tmp_path / "sync2.sqlite", run_worker=False, secrets=secrets,
                     exchange_transport=FakeKraken())
    client = TestClient(app, client=("127.0.0.1", 50000))
    headers = {"X-Finsoft-Token": client.get("/api/v1/session").json()["token"], "Origin": "http://testserver"}
    assert client.get("/api/v1/exchanges").json()["connections"] == []
    r = client.post("/api/v1/exchanges", json={"account_id": "chk", "api_key": KEY["api_key"], "api_secret": KEY["api_secret"]}, headers=headers)
    assert r.status_code == 422                                                    # not an exchange account
    r = client.post("/api/v1/exchanges", json={"account_id": "ex", "api_key": KEY["api_key"], "api_secret": KEY["api_secret"]}, headers=headers)
    assert r.status_code == 200 and r.json()["connections"][0]["account"] == "Kraken"
    assert KEY["api_secret"] not in json.dumps(r.json())
    assert json.loads(secrets.app.get("org.finsoft.server", "kraken.ex")) == KEY
    assert client.get("/api/v1/exchanges", params={"book": "acme"}).json()["connections"] == []
    assert client.post("/api/v1/exchanges/ex/remove", headers=headers).json() == {"id": "ex", "status": "removed"}
    assert secrets.app.get("org.finsoft.server", "kraken.ex") == ""
