"""Feeds: synced chain records → rules or questions → ledger entries with lots; prices; schedule."""

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient

from finsoft.api import create_app
from finsoft.feeds.chains import decode
from finsoft.feeds.engine import FeedEngine
from finsoft.feeds.prices import PriceFeed
from finsoft.feeds.scheduler import Scheduler
from finsoft.ingestion.repository import IngestionRepository
from finsoft.ledger import store
from finsoft.security.secrets import memory_secrets
from ledger_fixture import make_ledger

A1, A2 = "0x" + "11" * 20, "0x" + "22" * 20          # the household wallet; the company wallet
X, Y, Z = "0x" + "aa" * 20, "0x" + "bb" * 20, "0x" + "cc" * 20   # outsiders
TOKEN, SPAM = "0x" + "c0" * 20, "0x" + "5a" * 20
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
GWEI = 10 ** 9
LOCAL = ("127.0.0.1", 50000)


def ts(text):
    return hex(int(datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp()))


def evm_records(h, when, frm, to, wei=0, fee_gas=21000, logs=(), status="0x1"):
    tx = {"hash": h, "from": frm, "to": to, "value": hex(wei), "blockTimestamp": ts(when), "gasPrice": hex(GWEI)}
    receipt = {"transactionHash": h, "status": status, "gasUsed": hex(fee_gas), "effectiveGasPrice": hex(GWEI), "logs": list(logs)}
    return [("evm_transaction", tx), ("evm_receipt", receipt)]


def token_log(contract, frm, to, amount):
    pad = lambda a: "0x" + "0" * 24 + a[2:]
    return {"address": contract, "topics": [TRANSFER, pad(frm), pad(to)], "data": hex(amount), "logIndex": "0x1"}


class Sync:
    """A synthetic sync store with one wallet source per address."""

    def __init__(self, path):
        IngestionRepository(path)                      # creates the schema
        self.db = sqlite3.connect(path)
        self.n = 0

    def source(self, source_id, address, network="ethereum", provider="infura"):
        self.db.execute("INSERT INTO credentials (id, provider, label, configured) VALUES (?,?,?,1)", ("c-" + source_id, provider, "k"))
        self.db.execute("INSERT INTO sources VALUES (?,?,?,?,?,?,?)", (source_id, f"wallet · {network}", provider, None, "c-" + source_id,
                                                                       json.dumps({"network": network, "address": address, **({"from_block": 0} if provider == "infura" else {})}), "2026-01-01"))
        self.db.commit()

    def add(self, source_id, tx_hash, records):
        for family, value in records:
            self.n += 1
            self.db.execute("INSERT INTO records (id, source_id, family, external_id, fingerprint, record_json, observed_at, fetch_id, job_id, tx_hash) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?)", (f"r{self.n}", source_id, family, f"{tx_hash}:{family}", "f", json.dumps(value),
                                                            "2026-04-02", "fetch", "job", tx_hash))
        self.db.commit()


@pytest.fixture
def world(tmp_path):
    ledger = make_ledger(tmp_path / "finsoft.sqlite")
    db = store.connect(ledger)
    db.execute("DELETE FROM account_addresses")
    db.executemany("INSERT INTO account_addresses VALUES (?,?,?,NULL)", [("w1", "ethereum", A1), ("w1", "monad", A1), ("dw", "ethereum", A2)])
    db.executemany("INSERT INTO lots (id, account_id, asset_id, acquired_on, quantity, cost, original_quantity, original_cost, origin, created_at) "
                   "VALUES (?,?,?,?,?,?,?,?,'opening','2026-01-01')", [
                       ("e1", "w1", "ETH", "2021-01-01", "2", "1000", "2", "1000"),
                       ("e2", "w1", "ETH", "2026-01-01", "1", "3000", "1", "3000")])
    db.execute("INSERT INTO settings VALUES ('feed', ?)", (json.dumps({"start": "2026-03-31T00:00:00Z", "accounts": {}}),))
    db.commit()
    db.close()
    sync = Sync(tmp_path / "sync.sqlite")
    sync.source("s-w1", A1)
    sync.source("s-dw", A2)
    sync.source("s-w1-monad", A1, "monad")
    started = []
    engine = FeedEngine(ledger, tmp_path / "sync.sqlite", on_new_account=lambda *a: started.append(a))
    return ledger, sync, engine, started


def rows(ledger, sql, *args):
    db = sqlite3.connect(ledger)
    db.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in db.execute(sql, args)]
    finally:
        db.close()


def entry_lines(ledger, entry_id):
    return [(r["account_id"], r["amount"], r["asset_id"], r["quantity"], r["role"]) for r in rows(
        ledger, "SELECT * FROM lines WHERE entry_id = ? ORDER BY position", entry_id)]


def balanced(ledger):
    """Every posted entry balances for each entity."""
    bad = rows(ledger, """SELECT l.entry_id, a.entity_id, sum(CAST(l.amount AS REAL)) t FROM lines l JOIN accounts a ON a.id = l.account_id
                          JOIN entries e ON e.id = l.entry_id WHERE e.status = 'posted' GROUP BY 1, 2 HAVING abs(t) > 1e-9""")
    return not bad


# ---- decoding ---------------------------------------------------------------------------------------
def test_evm_decoding_fee_native_and_tokens():
    records = evm_records("0x01", "2026-04-01T10:00:00", A1, X, wei=5 * 10 ** 17, logs=[token_log(TOKEN, Y, A1, 7_000_000)])
    tx = decode(records, "ethereum", {A1}, "w1", "s", "0x01")
    got = {(m.asset, str(m.quantity), m.role, m.counterparty) for m in tx.movements}
    assert ("ETH", "-0.000021", "fee", None) in got and ("ETH", "-0.5", "principal", X) in got
    assert (f"erc20-base:ethereum:{TOKEN}", "7000000", "principal", Y) in got
    assert tx.occurred_at == "2026-04-01T10:00:00Z"
    failed = decode(evm_records("0x02", "2026-04-01T10:00:00", A1, X, wei=10 ** 18, status="0x0"), "ethereum", {A1}, "w1", "s", "0x02")
    assert failed.failed and [m.role for m in failed.movements] == ["fee"]


def test_utxo_and_solana_decoding():
    tx = {"txid": "t", "fee": 500, "status": {"block_time": 1775000000},
          "vin": [{"prevout": {"scriptpubkey_address": "mine1", "value": 100_000}}],
          "vout": [{"scriptpubkey_address": "them", "value": 60_000}, {"scriptpubkey_address": "mine2", "value": 39_500}]}
    out = decode([("utxo_transaction", tx)], "bitcoin", {"mine1", "mine2"}, "w", "s", "t")
    assert {(m.role, str(m.quantity), m.counterparty) for m in out.movements} == {("fee", "-0.000005", None), ("principal", "-0.0006", "them")}
    sol = {"blockTime": 1775000000, "meta": {"err": None, "fee": 5000, "preBalances": [10 ** 9, 0], "postBalances": [5 * 10 ** 8 - 5000, 5 * 10 ** 8],
                                               "preTokenBalances": [], "postTokenBalances": []},
           "transaction": {"message": {"accountKeys": [{"pubkey": "me"}, {"pubkey": "you"}]}}}
    out = decode([("solana_transaction", sol)], "solana", {"me"}, "w", "s", "sig")
    assert {(m.role, str(m.quantity), m.counterparty) for m in out.movements} == {("fee", "-0.000005", None), ("principal", "-0.5", "you")}
    unknown = decode([("cosmos_transaction", {"timestamp": "2026-04-01T00:00:00Z"})], "cosmos", {"me"}, "w", "s", "c1")
    assert unknown.kind == "unsupported" and not unknown.movements and unknown.occurred_at == "2026-04-01T00:00:00Z"
    waiting = decode([("solana_signature", {"blockTime": 1775000000, "signature": "s"})], "solana", {"me"}, "w", "s", "s")
    assert waiting.kind == "incomplete" and not waiting.movements


# ---- the engine -------------------------------------------------------------------------------------
def test_rules_post_transfers_and_questions_wait_for_answers(world):
    ledger, sync, engine, started = world
    # owner → company: a capital contribution, lots carried at cost (lowest gain takes the 3000 lot first)
    sync.add("s-w1", "0xt1", evm_records("0xt1", "2026-04-01T10:00:00", A1, A2, wei=5 * 10 ** 17))
    sync.add("s-dw", "0xt1", evm_records("0xt1", "2026-04-01T10:00:00", A1, A2, wei=5 * 10 ** 17))
    # a payment to an outsider, a received token, a spam airdrop, one before the feed start, one already recorded
    sync.add("s-w1", "0xt2", evm_records("0xt2", "2026-04-01T11:00:00", A1, X, wei=10 ** 17))
    sync.add("s-w1", "0xt3", evm_records("0xt3", "2026-04-01T12:00:00", Y, TOKEN, logs=[token_log(TOKEN, Y, A1, 100_000_000)]))
    sync.add("s-w1", "0xt4", evm_records("0xt4", "2026-04-01T13:00:00", Z, SPAM, logs=[token_log(SPAM, Z, A1, 10 ** 18)]))
    sync.add("s-w1", "0xt5", evm_records("0xt5", "2026-03-30T13:00:00", A1, X, wei=10 ** 16))
    db = store.connect(ledger)
    store.Ledger(db, "test").post(store.Entry("2026-04-01", "transfer", "manual", [store.Line("chk", "0"), store.Line("chk", "0")],
                                              tx_hash="0xt6", external_id="m6"))
    db.commit()
    db.close()
    sync.add("s-w1", "0xt6", evm_records("0xt6", "2026-04-01T14:00:00", A1, X, wei=10 ** 16))
    counts = engine.run()
    assert counts == {"posted": 1, "question": 3, "covered": 2, "before_start": 1}
    assert balanced(ledger)
    t1 = rows(ledger, "SELECT * FROM entries WHERE tx_hash = '0xt1'")
    assert len(t1) == 1 and t1[0]["kind"] == "transfer" and t1[0]["origin"] == "feed:ethereum"
    lines = entry_lines(ledger, t1[0]["id"])
    assert ("dw", "1500", "ETH", "0", "value") in lines and ("w1", "-1500", "ETH", "0", "cost") in lines
    names = {r["id"]: r["name"] for r in rows(ledger, "SELECT id, name FROM accounts")}
    counters = {names[a]: amt for a, amt, _, _, role in lines if role == "counter"}
    assert counters["Transfers with Acme"] == "1500" and counters["Owner contributions — Me"] == "-1500"
    assert counters["Network and exchange fees"] == "0.0525"            # 0.000021 ETH at 2,500
    carried = rows(ledger, "SELECT * FROM lots WHERE account_id = 'dw' AND origin = 'transfer'")
    assert [(l["acquired_on"], l["quantity"], l["cost"]) for l in carried] == [("2026-01-01", "0.5", "1500")]
    assert rows(ledger, "SELECT quantity FROM lots WHERE id = 'e2'")[0]["quantity"] == "0.499979"
    # nothing is posted twice
    assert engine.run() == {}
    questions = {json.loads(q["payload"])["tx"]["tx_hash"]: q for q in rows(ledger, "SELECT * FROM questions WHERE status = 'open'")}
    assert {h: q["kind"] for h, q in questions.items()} == {"0xt2": "unknown_outflow", "0xt3": "unknown_token", "0xt4": "unknown_token"}

    # a payment, always for this address: a disposal at value with its lots
    result = engine.answer(questions["0xt2"]["id"], {"action": "payment", "new_category": "Software", "payee": "Vendor", "always": True})
    reliefs = rows(ledger, "SELECT * FROM reliefs WHERE entry_id = ? AND kind = 'payment'", result["entry_id"])
    assert [(r["lot_id"], r["quantity"], r["cost"], r["proceeds"], r["term"]) for r in reliefs] == [("e2", "0.1", "300", "250", "short")]
    assert balanced(ledger)
    # spam is dropped for good; a kept token is asked about again as a receipt, then posted as income at face value
    engine.answer(questions["0xt4"]["id"], {"action": "spam"})
    assert rows(ledger, "SELECT status FROM feed_items WHERE tx_hash = '0xt4'")[0]["status"] == "ignored"
    with pytest.raises(ValueError, match="decimals"):
        engine.answer(questions["0xt3"]["id"], {"action": "keep", "symbol": "USDC"})
    kept = engine.answer(questions["0xt3"]["id"], {"action": "keep", "symbol": "USDC", "name": "USD Coin (test)", "decimals": 6})
    assert kept["outcome"] == "question"
    again = rows(ledger, "SELECT * FROM questions WHERE status = 'open'")
    assert [q["kind"] for q in again] == ["unknown_inflow"]
    with pytest.raises(ValueError):
        engine.answer(again[0]["id"], {"action": "payment"})            # not an answer to a receipt
    engine.answer(again[0]["id"], {"action": "income"})
    income = rows(ledger, "SELECT l.* FROM lines l JOIN entries e ON e.id = l.entry_id WHERE e.tx_hash = '0xt3' AND l.role = 'value'")
    assert [(l["asset_id"], l["amount"]) for l in income] == [(f"token:ethereum:{TOKEN}", "100")]     # 100 USDC at face value
    principal = rows(ledger, "SELECT l.quantity FROM lines l JOIN entries e ON e.id = l.entry_id WHERE e.tx_hash = '0xt3' AND l.role = 'principal'")
    assert principal == [{"quantity": "100"}]
    # the rule from "always" posts the next payment to the same address without a question
    sync.add("s-w1", "0xt7", evm_records("0xt7", "2026-04-02T10:00:00", A1, X, wei=10 ** 16))
    assert engine.run() == {"posted": 1}
    assert balanced(ledger)
    log = [r["action"] for r in rows(ledger, "SELECT action FROM audit_log WHERE action IN ('answer', 'feed_run', 'post')")]
    assert log.count("answer") == 4 and "feed_run" in log


def test_one_address_with_a_different_account_on_each_chain_is_read_per_chain(world):
    """The company's address is one wallet account on Ethereum and another on Base: each chain's history goes to that
    chain's account (not skipped as ambiguous), and a counterparty on Base is the Base account."""
    ledger, sync, engine, _ = world
    db = store.connect(ledger)
    db.execute("INSERT INTO accounts (id, entity_id, type, subtype, name, is_financial, custody, origin, created_at) "
               "VALUES ('dwb', 'acme', 'asset', 'crypto_wallet', 'Acme Base wallet', 1, 'self', 'manual', '2026-01-01')")
    db.executemany("INSERT INTO account_addresses VALUES (?,?,?,NULL)", [("dwb", "base", A2), ("w1", "base", A1)])
    db.commit()
    db.close()
    sync.source("s-dw-base", A2, "base")
    sync.source("s-w1-base", A1, "base")
    for source in ("s-w1-base", "s-dw-base"):
        sync.add(source, "0xb1", evm_records("0xb1", "2026-04-01T10:00:00", A1, A2, wei=5 * 10 ** 17))
    sync.add("s-dw", "0xe1", evm_records("0xe1", "2026-04-01T11:00:00", X, A2, wei=10 ** 17))
    db = store.connect(ledger)
    try:
        mapped = {s["id"]: s["account"] for s in engine._sources(engine._sync(), engine._context(db))}
    finally:
        db.close()
    assert mapped["s-dw"] == "dw" and mapped["s-dw-base"] == "dwb" and mapped["s-w1-base"] == "w1"
    assert engine.run() == {"posted": 1, "covered": 1, "question": 1}
    moved = rows(ledger, "SELECT l.account_id FROM lines l JOIN entries e ON e.id = l.entry_id "
                         "WHERE e.tx_hash = '0xb1' AND l.role = 'principal'")
    assert sorted(r["account_id"] for r in moved) == ["dwb", "w1"]    # owner → the Base account: a contribution
    asked = rows(ledger, "SELECT account_id, kind FROM questions WHERE status = 'open'")
    assert asked == [{"account_id": "dw", "kind": "unknown_inflow"}]   # the Ethereum receipt is the Ethereum account's
    assert balanced(ledger)


def test_a_receipt_found_by_a_discovery_group_reaches_every_member_wallet(world):
    """A group's log discovery keeps every member's logs under the group's own source: a member wallet reads them
    too (only transactions whose logs name it, once each), and waits while the group's discovery runs."""
    ledger, sync, engine, _ = world
    sync.db.execute("INSERT INTO jobs VALUES ('g1', 's-dw', 'discover_tokens', 'completed', ?, 100, 0, NULL, NULL, '2026-04-01', '2026-04-01')",
                    (json.dumps({"token_wallets": [{"source_id": "s-dw", "address": A2, "from_block": 0},
                                                   {"source_id": "s-w1", "address": A1, "from_block": 0}]}),))
    sync.db.commit()
    receipt = token_log(TOKEN, Y, A1, 5_000_000)
    sync.add("s-dw", "0xg1", [("evm_log", receipt)] + evm_records("0xg1", "2026-04-01T10:00:00", Y, TOKEN, logs=[receipt]))
    other = token_log(TOKEN, Y, Z, 7)                                  # another wallet's logs: not this member's
    sync.add("s-dw", "0xg2", [("evm_log", other)] + evm_records("0xg2", "2026-04-01T10:05:00", Y, TOKEN, logs=[other]))
    sync.add("s-w1", "0xg3", evm_records("0xg3", "2026-04-01T11:00:00", A1, X, wei=10 ** 16))
    sync.add("s-dw", "0xg3", [("evm_log", token_log(TOKEN, A1, X, 1))] + evm_records("0xg3", "2026-04-01T11:00:00", A1, X, wei=10 ** 16))
    sync.db.execute("INSERT INTO jobs VALUES ('g2', 's-dw', 'discover_tokens', 'running', '{}', 100, 0, NULL, NULL, '2026-04-02', '2026-04-02')")
    sync.db.commit()
    assert engine.run() == {"source_syncing": 2, "question": 1}       # the group's source and its member's read wait
    sync.db.execute("UPDATE jobs SET status = 'completed'")
    sync.db.commit()
    engine.run()
    mine = {r["tx_hash"]: r for r in rows(ledger, "SELECT * FROM feed_items WHERE account_id = 'w1'")}
    assert set(mine) == {"0xg1", "0xg3"} and mine["0xg1"]["source_id"] == "s-w1@s-dw"
    asked = rows(ledger, "SELECT account_id, kind, payload FROM questions WHERE status = 'open'")
    assert sorted((q["account_id"], json.loads(q["payload"])["tx"]["tx_hash"]) for q in asked) == [("w1", "0xg1"), ("w1", "0xg3")]
    assert not rows(ledger, "SELECT 1 FROM feed_items WHERE account_id = 'dw' AND status NOT IN ('ignored')")
    assert engine.run() == {}                                          # nothing read twice
    assert len(rows(ledger, "SELECT 1 FROM feed_items WHERE account_id = 'w1'")) == 2


def test_two_companies_keep_separate_books(world, tmp_path):
    """Coins between two companies' wallets are not a transfer: each book files its own side, no due from / due to."""
    ledger, sync, engine, _ = world
    A3 = "0x" + "33" * 20
    db = store.connect(ledger)
    db.execute("INSERT INTO accounts (id, entity_id, type, subtype, name, is_financial, custody, origin, created_at) "
               "VALUES ('nw', 'nobody', 'asset', 'crypto_wallet', 'Nobody wallet', 1, 'self', 'manual', '2026-01-01')")
    db.execute("INSERT INTO account_addresses VALUES ('nw', 'ethereum', ?, NULL)", (A3,))
    db.execute("INSERT INTO lots (id, account_id, asset_id, acquired_on, quantity, cost, original_quantity, original_cost, origin, created_at) "
               "VALUES ('d1', 'dw', 'ETH', '2026-01-01', '1', '2000', '1', '2000', 'opening', '2026-01-01')")
    db.commit()
    db.close()
    sync.source("s-nw", A3)
    sync.add("s-dw", "0xc1", evm_records("0xc1", "2026-04-01T10:00:00", A2, A3, wei=10 ** 17))
    sync.add("s-nw", "0xc1", evm_records("0xc1", "2026-04-01T10:00:00", A2, A3, wei=10 ** 17))
    assert engine.run() == {"question": 2}
    asked = {q["account_id"]: q for q in rows(ledger, "SELECT * FROM questions WHERE status = 'open'")}
    assert {a: q["kind"] for a, q in asked.items()} == {"dw": "unknown_outflow", "nw": "unknown_inflow"}
    with pytest.raises(ValueError, match="another company"):
        engine.answer(asked["nw"]["id"], {"action": "my_account", "account_id": "dw"})
    paid = engine.answer(asked["dw"]["id"], {"action": "payment", "new_category": "Services for clients"})
    received = engine.answer(asked["nw"]["id"], {"action": "income", "new_category": "Services"})
    for result, entity in ((paid, "acme"), (received, "nobody")):
        books = rows(ledger, "SELECT DISTINCT a.entity_id FROM lines l JOIN accounts a ON a.id = l.account_id WHERE l.entry_id = ?",
                     result["entry_id"])
        assert books == [{"entity_id": entity}]
    assert not rows(ledger, "SELECT 1 FROM accounts WHERE subtype IN ('due_from', 'due_to')")
    assert balanced(ledger) and engine.run() == {}
    # answers offer no wallet of another company; the owner's own wallets still are
    app = create_app(tmp_path, ledger_path=ledger, ingestion_database=tmp_path / "sync.sqlite", run_worker=False, secrets=memory_secrets())
    client = TestClient(app, client=LOCAL)
    offered = {a["id"] for a in client.get("/api/v1/questions/choices", params={"entity_id": "acme"}).json()["accounts"]}
    assert "nw" not in offered and {"dw", "w1"} <= offered


def test_new_account_of_mine_starts_full_history(world):
    ledger, sync, engine, started = world
    sync.add("s-w1", "0xn1", evm_records("0xn1", "2026-04-01T10:00:00", A1, Z, wei=2 * 10 ** 17))
    engine.run()
    question = rows(ledger, "SELECT id FROM questions")[0]["id"]
    with pytest.raises(ValueError):
        engine.answer(question, {"action": "my_account"})               # neither an account nor a new name
    engine.answer(question, {"action": "my_account", "new_account": "Cold storage"})
    new = rows(ledger, "SELECT * FROM accounts WHERE name = 'Cold storage'")[0]
    assert new["entity_id"] == "personal" and new["custody"] == "self" and new["origin"] == "question"
    assert rows(ledger, "SELECT address FROM account_addresses WHERE account_id = ?", new["id"])[0]["address"] == Z
    assert engine.started_accounts() == [(new["id"], "ethereum", Z)]
    feed = json.loads(rows(ledger, "SELECT value FROM settings WHERE name = 'feed'")[0]["value"])
    assert feed["accounts"][new["id"]] is None                          # its whole history will be read
    entry = rows(ledger, "SELECT * FROM entries WHERE tx_hash = '0xn1'")[0]
    assert entry["kind"] == "transfer" and balanced(ledger)
    assert rows(ledger, "SELECT quantity, cost FROM lots WHERE account_id = ?", new["id"]) == [{"quantity": "0.2", "cost": "600"}]


def test_missing_price_asks_for_a_value(world):
    ledger, sync, engine, _ = world
    sync.add("s-w1-monad", "0xm1", evm_records("0xm1", "2026-04-01T10:00:00", A1, Y, fee_gas=50000))
    assert engine.run() == {"question": 1}
    q = rows(ledger, "SELECT * FROM questions")[0]
    assert q["kind"] == "value_needed" and json.loads(q["payload"])["asset"] == "MON"
    with pytest.raises(KeyError):
        engine.answer("q_missing", {"action": "value"})
    engine.answer(q["id"], {"action": "value", "prices": {"MON": "2"}})
    fee = rows(ledger, "SELECT l.amount FROM lines l JOIN accounts a ON a.id = l.account_id JOIN entries e ON e.id = l.entry_id "
                       "WHERE e.tx_hash = '0xm1' AND a.subtype = 'fees'")
    assert fee == [{"amount": "0.0001"}] and balanced(ledger)            # 0.00005 MON at 2


def test_lot_method_can_change_after_posting(world):
    ledger, sync, engine, _ = world
    sync.add("s-w1", "0xp1", evm_records("0xp1", "2026-04-01T11:00:00", A1, X, wei=10 ** 17, fee_gas=0))
    engine.run()
    q = rows(ledger, "SELECT id FROM questions")[0]["id"]
    entry = engine.answer(q, {"action": "payment", "new_category": "Software"})["entry_id"]
    assert [(r["lot_id"], r["term"]) for r in rows(ledger, "SELECT * FROM reliefs WHERE entry_id = ?", entry)] == [("e2", "short")]
    new = engine.relot(entry, "fifo")
    assert rows(ledger, "SELECT status FROM entries WHERE id = ?", entry)[0]["status"] == "void"
    r = rows(ledger, "SELECT * FROM reliefs WHERE entry_id = ?", new)
    assert [(x["lot_id"], x["cost"], x["term"]) for x in r] == [("e1", "50", "long")]
    assert {l["id"]: l["quantity"] for l in rows(ledger, "SELECT id, quantity FROM lots WHERE id IN ('e1', 'e2')")} == {"e1": "1.9", "e2": "1"}
    assert not rows(ledger, "SELECT 1 FROM reliefs WHERE entry_id = ?", entry) and balanced(ledger)
    specific = engine.relot(new, "specific", [("e2", "0.1")])
    assert [x["lot_id"] for x in rows(ledger, "SELECT * FROM reliefs WHERE entry_id = ?", specific)] == ["e2"]
    with pytest.raises(ValueError):
        engine.relot(specific, "specific", [("e2", "0.05")])            # must add up to the quantity
    with pytest.raises(ValueError):
        engine.relot("nope-entry" if False else rows(ledger, "SELECT id FROM entries WHERE origin = 'manual' LIMIT 1")[0]["id"], "fifo")



def test_a_wallets_account_rule_files_its_spending(world):
    """An account rule on a wallet (Rules page): what it spends to outside addresses posts to the rule's category,
    ahead of other rules; moves between the owner's own wallets stay transfers."""
    ledger, sync, engine, _ = world
    db = store.connect(ledger)
    with db:
        db.execute("INSERT INTO rules (id, scope, kind, params, description, effective_from, created_at) VALUES ('r-w1', 'global', 'bank_account', ?, 'w1', "
                   "'2026-01-01', '2026-01-01')", (json.dumps({"account_id": "w1", "category_id": "fuel", "mode": "auto"}),))
    db.close()
    sync.add("s-w1", "0xs1", evm_records("0xs1", "2026-04-01T10:00:00", A1, X, wei=10 ** 16))
    assert engine.run() == {"posted": 1}
    lines = rows(ledger, "SELECT l.account_id FROM lines l JOIN entries e ON e.id = l.entry_id WHERE e.tx_hash = '0xs1' AND l.role = 'counter'")
    assert "fuel" in {l["account_id"] for l in lines}
    assert not rows(ledger, "SELECT * FROM questions WHERE status = 'open'")
    assert balanced(ledger)

def test_a_wallets_income_rule_files_what_it_receives(world):
    """An account rule with an income category (a marketplace's fee wallet): receipts from outside addresses post to
    that category at the day's value, with a lot; what the wallet sends out is still asked."""
    ledger, sync, engine, _ = world
    db = store.connect(ledger)
    with db:
        db.execute("INSERT INTO rules (id, scope, kind, params, description, effective_from, created_at) VALUES ('r-w1', 'global', 'bank_account', ?, 'w1', "
                   "'2026-01-01', '2026-01-01')", (json.dumps({"account_id": "w1", "category_id": "salary", "mode": "auto"}),))
    db.close()
    sync.add("s-w1", "0xf1", evm_records("0xf1", "2026-04-01T10:00:00", Y, A1, wei=10 ** 17))    # 0.1 ETH at 2,500 received
    sync.add("s-w1", "0xf2", evm_records("0xf2", "2026-04-01T11:00:00", A1, X, wei=10 ** 16))    # sent out: no spending rule
    assert engine.run() == {"posted": 1, "question": 1}
    lines = rows(ledger, "SELECT l.amount, l.account_id FROM lines l JOIN entries e ON e.id = l.entry_id WHERE e.tx_hash = '0xf1' AND l.role IN ('value', 'counter')")
    assert {(l["account_id"], l["amount"]) for l in lines} == {("w1", "250"), ("salary", "-250")}
    assert rows(ledger, "SELECT quantity, cost FROM lots WHERE account_id = 'w1' AND origin = 'income' AND asset_id = 'ETH'") == [{"quantity": "0.1", "cost": "250"}]
    assert balanced(ledger)

def test_dry_run_writes_nothing(world):
    ledger, sync, engine, _ = world
    sync.add("s-w1", "0xd1", evm_records("0xd1", "2026-04-01T11:00:00", A1, X, wei=10 ** 17))
    before = rows(ledger, "SELECT count(*) n FROM questions")[0]["n"]
    assert engine.run(dry_run=True) == {"would_question": 1}
    assert rows(ledger, "SELECT count(*) n FROM questions")[0]["n"] == before
    assert not rows(ledger, "SELECT * FROM feed_cursors")



def test_a_run_that_changes_nothing_leaves_the_ledger_revision_alone(world):
    """Sources the feed does not read keep their cursors behind; a run that finds nothing is not logged (cached book
    views stay valid) and is not repeated until the sync store or the ledger changes."""
    ledger, sync, engine, _ = world
    sync.source("s-other", X)                                       # an address the ledger has no account for
    sync.add("s-other", "0xo1", evm_records("0xo1", "2026-04-01T11:00:00", X, A2, wei=10 ** 15))
    revision = rows(ledger, "SELECT max(id) n FROM audit_log")[0]["n"]
    assert engine.run() == {}
    assert rows(ledger, "SELECT max(id) n FROM audit_log")[0]["n"] == revision
    engine._context = lambda db: pytest.fail("an idle run is skipped")
    assert engine.run() == {}
    del engine._context
    sync.add("s-w1", "0xo2", evm_records("0xo2", "2026-04-01T12:00:00", A1, A2, wei=10 ** 15))
    assert engine.run() == {"posted": 1}
    assert rows(ledger, "SELECT count(*) n FROM audit_log WHERE action = 'feed_run'")[0]["n"] == 1

# ---- prices and schedule ----------------------------------------------------------------------------
def test_price_feed_stores_hourly_prices_fills_gaps_and_refuses_outliers(tmp_path):
    ledger = make_ledger(tmp_path / "finsoft.sqlite")
    calls = []

    def handle(request):
        calls.append(request.url.path)
        assert request.url.host == "coins.llama.fi"
        if request.url.path.startswith("/prices/current/"):
            return httpx.Response(200, json={"coins": {"coingecko:bitcoin": {"price": 71000.5}, "coingecko:ethereum": {"price": 99999}}})
        return httpx.Response(200, json={"coins": {"coingecko:bitcoin": {"price": 70500}}})
    feed = PriceFeed(ledger, httpx.MockTransport(handle), now=lambda: datetime(2026, 4, 3, 15, 42, tzinfo=timezone.utc))
    result = feed.run()
    assert [r["asset"] for r in result["refused"]] == ["ETH"]                 # 99,999 vs last 2,500: a wrong id
    prices = rows(ledger, "SELECT at, price, source, grade FROM prices WHERE asset_id = 'BTC' AND source LIKE 'DefiLlama%' ORDER BY at")
    assert prices[-1] == {"at": "2026-04-03T15:00:00Z", "price": "71000.5", "source": "DefiLlama (coingecko:bitcoin)", "grade": "market"}
    assert [p["at"] for p in prices[:-1]] == ["2026-04-01T23:59:59Z", "2026-04-02T23:59:59Z"]
    assert "MATIC" in result["missing"] or "MATIC" not in [r["asset"] for r in result["refused"]]


def test_schedule_runs_each_task_when_due(tmp_path):
    ledger = make_ledger(tmp_path / "finsoft.sqlite")
    ran = []

    class Fake:
        def run(self):
            ran.append("x")
            return {}
    clock = [datetime(2026, 4, 1, 0, 0, tzinfo=timezone.utc)]
    s = Scheduler(ledger, Fake(), Fake(), None, clock=lambda: clock[0], tz=timezone.utc)
    s.queue_history = lambda: ran.append("history") or {"queued": 0}
    assert set(s.run_due()) == {"history", "prices", "feed", "banks", "exchanges"}   # never run: everything once
    assert s.run_due() == {}
    clock[0] = datetime(2026, 4, 1, 1, 5, tzinfo=timezone.utc)
    assert s.run_due() == {}                                                 # prices every 4 hours; nothing gave the feed work
    s.wake()                                                                 # a sync finished, or the books were changed
    assert set(s.run_due()) == {"feed"} and s.run_due() == {}
    s.wake()
    assert s.run_due() == {}                                                 # at most once a minute …
    clock[0] = datetime(2026, 4, 1, 1, 6, tzinfo=timezone.utc)
    assert set(s.run_due()) == {"feed"}                                      # … and then it is not forgotten
    clock[0] = datetime(2026, 4, 1, 4, 1, tzinfo=timezone.utc)
    assert set(s.run_due()) == {"prices", "feed"}
    clock[0] = datetime(2026, 4, 1, 5, 0, tzinfo=timezone.utc)                # transactions once a day at 5 AM
    due = s.run_due()
    assert set(due) == {"history", "banks", "exchanges", "feed"} and due["banks"] == {"skipped": "no bank feed"}
    clock[0] = datetime(2026, 4, 2, 4, 59, tzinfo=timezone.utc)
    assert "history" not in s.run_due()
    clock[0] = datetime(2026, 4, 2, 5, 1, tzinfo=timezone.utc)
    assert {"history", "banks"} <= set(s.run_due())
    clock[0] = datetime(2026, 4, 8, 5, 0, tzinfo=timezone.utc)                # the full round weekly at 5 AM
    assert "history_full" in s.run_due()


def test_an_idle_schedule_opens_no_database(tmp_path, monkeypatch):
    class Fake:
        def run(self):
            return {}
    clock = [datetime(2026, 4, 1, 6, 0, tzinfo=timezone.utc)]
    s = Scheduler(make_ledger(tmp_path / "finsoft.sqlite"), Fake(), Fake(), None, clock=lambda: clock[0], tz=timezone.utc)
    s.queue_history = lambda: {"queued": 0}
    s.run_due()
    monkeypatch.setattr("finsoft.feeds.scheduler.store.connect", lambda *a, **k: pytest.fail("the idle schedule opened the ledger"))
    clock[0] = datetime(2026, 4, 1, 9, 0, tzinfo=timezone.utc)
    assert s.run_due() == {}


def test_a_feed_that_fails_or_is_woken_while_it_runs_runs_again(tmp_path):
    clock = [datetime(2026, 4, 1, 6, 0, tzinfo=timezone.utc)]
    runs = []

    class Engine:
        def run(self):
            runs.append(1)
            if len(runs) == 1:
                raise RuntimeError("locked")
            if len(runs) == 2:
                s.wake()                                                     # a sync finished after the feed read the store
            return {}

    class Prices:
        def run(self):
            return {}
    s = Scheduler(make_ledger(tmp_path / "finsoft.sqlite"), Engine(), Prices(), None, clock=lambda: clock[0], tz=timezone.utc)
    s.queue_history = lambda: {"queued": 0}
    assert "feed" not in s.run_due()
    assert set(s.run_due()) == {"feed"}                                      # the failure is retried at the next tick
    clock[0] = datetime(2026, 4, 1, 6, 1, tzinfo=timezone.utc)
    assert set(s.run_due()) == {"feed"} and len(runs) == 3
    clock[0] = datetime(2026, 4, 1, 6, 2, tzinfo=timezone.utc)
    assert s.run_due() == {}


def test_a_separate_worker_looks_every_minute(tmp_path):
    """The app is another process there: nothing can wake the worker's feed."""
    class Fake:
        def run(self):
            return {}
    clock = [datetime(2026, 4, 1, 6, 0, tzinfo=timezone.utc)]
    s = Scheduler(make_ledger(tmp_path / "finsoft.sqlite"), Fake(), Fake(), None, clock=lambda: clock[0], tz=timezone.utc)
    s.queue_history = lambda: {"queued": 0}
    s.poll = True
    s.run_due()
    clock[0] = datetime(2026, 4, 1, 6, 1, tzinfo=timezone.utc)
    assert set(s.run_due()) == {"feed"}


def test_changes_through_the_app_wake_the_feed(world, tmp_path):
    ledger, _, _, _ = world
    app = create_app(tmp_path, ledger_path=ledger, ingestion_database=tmp_path / "sync.sqlite", run_worker=False, secrets=memory_secrets())
    client = TestClient(app, client=LOCAL)
    wanted = app.state.scheduler.wanted
    wanted.clear()
    token = client.get("/api/v1/session").json()["token"]
    assert not wanted.is_set()                                               # reading changes nothing
    client.post("/api/v1/feeds/run", headers={"X-Finsoft-Token": token, "Origin": "http://testserver"})
    assert wanted.is_set()
    wanted.clear()
    app.state.ingestion.on_finished()                                        # what a sync lane calls when a job is over
    assert wanted.is_set()


# ---- HTTP -------------------------------------------------------------------------------------------
def test_questions_and_lots_over_http(world, tmp_path):
    ledger, sync, engine, _ = world
    sync.add("s-w1", "0xh1", evm_records("0xh1", "2026-04-01T11:00:00", A1, X, wei=10 ** 17))
    app = create_app(tmp_path, ledger_path=ledger, ingestion_database=tmp_path / "sync.sqlite", run_worker=False, secrets=memory_secrets())
    client = TestClient(app, client=LOCAL)
    headers = {"X-Finsoft-Token": client.get("/api/v1/session").json()["token"], "Origin": "http://testserver"}
    assert client.post("/api/v1/feeds/run").status_code == 403
    assert client.post("/api/v1/feeds/run", headers=headers).json()["feed"] == {"question": 1}
    assert client.get("/api/v1/questions/count").json() == {"open": 1}
    # scoped to a book: its owners' accounts only
    assert client.get("/api/v1/questions/count", params={"book": "personal"}).json() == {"open": 1}
    assert client.get("/api/v1/questions/count", params={"book": "acme"}).json() == {"open": 0}
    assert client.get("/api/v1/questions", params={"book": "acme"}).json()["questions"] == []
    assert len(client.get("/api/v1/questions", params={"book": "personal"}).json()["questions"]) == 1
    assert client.get("/api/v1/questions/count", params={"book": "nope"}).status_code == 404
    q = client.get("/api/v1/questions").json()["questions"][0]
    assert q["kind"] == "unknown_outflow" and q["account"]["name"] == "Ledger" and q["account"]["book"] == "personal"
    assert "payment" in q["options"] and q["movements"][0]["label"]
    choices = client.get("/api/v1/questions/choices", params={"entity_id": "personal"}).json()
    assert any(a["id"] == "dw" for a in choices["accounts"]) and any(c["name"] == "Groceries" for c in choices["categories"])
    assert client.post(f"/api/v1/questions/{q['id']}/answer", json={"action": "bogus"}, headers=headers).status_code == 422
    done = client.post(f"/api/v1/questions/{q['id']}/answer", json={"action": "gambling"}, headers=headers).json()
    assert client.get("/api/v1/questions/count").json() == {"open": 0}
    lots = client.get(f"/api/v1/ledger/entries/{done['entry_id']}/lots").json()
    assert lots["can_change"] and lots["standing"] == "lowest_gain" and lots["reliefs"][0]["kind"] == "gambling deposit"
    changed = client.put(f"/api/v1/ledger/entries/{done['entry_id']}/lots", json={"method": "fifo"}, headers=headers).json()
    assert client.get(f"/api/v1/ledger/entries/{changed['entry_id']}/lots").json()["reliefs"][0]["lot_id"] == "e1"
    register = client.get("/api/v1/ledger/accounts/w1/transactions").json()
    assert any(t["lots"] for t in register["transactions"])
    status = client.get("/api/v1/feeds/status").json()
    assert status["items"]["posted"] == 1 and status["open_questions"] == 0


def test_transactions_wait_for_their_details_and_unreadable_chains_are_not_questions(world):
    ledger, sync, engine, _ = world
    sync.source("s-cosmos", "cosmos1me", "cosmos", "cosmos")
    db = store.connect(ledger)
    db.execute("INSERT INTO account_addresses VALUES ('w2', 'cosmos', 'cosmos1me', NULL)")
    db.commit()
    db.close()
    # only the transaction's hash is synced so far: it waits
    sync.add("s-w1", "0xw1", [("evm_index_token", {"token_type": "ERC-721", "timestamp": "2026-04-01T10:00:00Z"})])
    sync.add("s-cosmos", "C1", [("cosmos_transaction", {"timestamp": "2026-04-01T10:00:00Z"})])
    counts = engine.run()
    assert counts == {"incomplete": 1, "unsupported": 1} and not rows(ledger, "SELECT * FROM questions")
    # its details arrive: read again and classified
    sync.add("s-w1", "0xw1", evm_records("0xw1", "2026-04-01T10:00:00", A1, X, wei=10 ** 17))
    assert engine.run() == {"question": 1}
    assert rows(ledger, "SELECT status FROM feed_items WHERE tx_hash = '0xw1'")[0]["status"] == "question"


def test_dust_of_a_known_asset_is_income(world):
    ledger, sync, engine, _ = world
    # 0.0001 ETH at 2,500 = $0.25 from an unknown sender: income; 0.1 ETH ($250) is still a question
    sync.add("s-w1", "0xd1", evm_records("0xd1", "2026-04-01T10:00:00", Y, A1, wei=10 ** 14))
    sync.add("s-w1", "0xd2", evm_records("0xd2", "2026-04-01T11:00:00", Y, A1, wei=10 ** 17))
    assert engine.run() == {"posted": 1, "question": 1}
    lines = rows(ledger, "SELECT l.amount, a.name FROM lines l JOIN accounts a ON a.id = l.account_id JOIN entries e ON e.id = l.entry_id "
                         "WHERE e.tx_hash = '0xd1' AND l.role IN ('value', 'counter')")
    assert {(l["name"], l["amount"]) for l in lines} == {("Ledger", "0.25"), ("Dust received", "-0.25")}
    assert rows(ledger, "SELECT quantity, cost FROM lots WHERE account_id = 'w1' AND origin = 'income' AND asset_id = 'ETH'") == [{"quantity": "0.0001", "cost": "0.25"}]
    assert balanced(ledger)


def test_open_questions_settle_when_a_rule_applies(world):
    ledger, sync, engine, _ = world
    sync.add("s-w1", "0xr1", evm_records("0xr1", "2026-04-01T10:00:00", Y, A1, wei=10 ** 14))
    db = store.connect(ledger)
    db.execute("""INSERT INTO settings VALUES ('dust_income_usd', '"0"')""")       # no dust rule yet
    db.commit()
    db.close()
    assert engine.run() == {"question": 1}
    db = store.connect(ledger)
    db.execute("DELETE FROM settings WHERE name = 'dust_income_usd'")              # the owner's rule arrives
    db.execute("INSERT INTO rules VALUES ('r-x', 'global', 'note', '{}', 'any rule change', '2026-04-02', '9999-01-01')")
    db.commit()
    db.close()
    assert engine.run() == {"settled_by_rule": 1}
    q = rows(ledger, "SELECT status, entry_id FROM questions")[0]
    assert q["status"] == "answered" and q["entry_id"] and balanced(ledger)


def test_a_wallet_added_by_address_gets_its_account_and_full_history(world):
    ledger, sync, engine, started = world
    mixed = "0x" + "Ab" * 20
    account, not_started = engine.add_wallet("personal", "  Hot   wallet ", mixed, ["ethereum", "base", "ethereum"])
    assert not_started == []
    new = rows(ledger, "SELECT * FROM accounts WHERE id = ?", account)[0]
    assert (new["name"], new["entity_id"], new["subtype"], new["custody"], new["is_financial"], new["origin"]) == (
        "Hot wallet", "personal", "crypto_wallet", "self", 1, "manual")
    assert {(r["network"], r["address"]) for r in rows(ledger, "SELECT * FROM account_addresses WHERE account_id = ?", account)} == {
        ("ethereum", mixed.lower()), ("base", mixed.lower())}
    assert started == [(account, "ethereum", mixed.lower()), (account, "base", mixed.lower())]
    feed = json.loads(rows(ledger, "SELECT value FROM settings WHERE name = 'feed'")[0]["value"])
    assert feed["accounts"][account] is None and feed["start"] == "2026-03-31T00:00:00Z"   # whole history; the rest kept
    assert rows(ledger, "SELECT actor FROM audit_log WHERE action = 'account_add' AND subject = ?", account) == [{"actor": "owner"}]
    assert not rows(ledger, "SELECT 1 FROM entries WHERE origin LIKE 'feed:%'")             # nothing posted by adding


@pytest.mark.parametrize("args, error", [
    (("personal", "", A2.replace("22", "33"), ["ethereum"]), "Name the wallet"),
    (("personal", "Ledger", "0x" + "33" * 20, ["ethereum"]), "name is taken"),
    (("personal", "Dup", A1.upper().replace("0X", "0x"), ["polygon"]), "already the wallet Ledger"),   # same key on any EVM chain
    (("personal", "Bad", "0x1234", ["ethereum"]), "not a valid ethereum address"),
    (("personal", "Mixed", "0x" + "33" * 20, ["ethereum", "solana"]), "one kind of chain"),
    (("personal", "Nope", "0x" + "33" * 20, ["avalanche"]), "cannot sync wallets on avalanche"),
    (("personal", "None", "0x" + "33" * 20, []), "at least one chain"),
])
def test_adding_a_wallet_refuses_what_it_cannot_sync_and_writes_nothing(world, args, error):
    ledger, _, engine, started = world
    before = rows(ledger, "SELECT count(*) n FROM accounts")
    with pytest.raises(ValueError, match=error):
        engine.add_wallet(*args)
    assert rows(ledger, "SELECT count(*) n FROM accounts") == before and started == []


def test_a_wallet_is_added_from_a_books_sources_over_http(world, tmp_path):
    ledger, sync, _, _ = world
    app = create_app(tmp_path, ledger_path=ledger, ingestion_database=tmp_path / "sync.sqlite", run_worker=False, secrets=memory_secrets())
    client = TestClient(app, client=LOCAL)
    headers = {"X-Finsoft-Token": client.get("/api/v1/session").json()["token"], "Origin": "http://testserver"}
    listed = client.get("/api/v1/feeds/wallets", params={"book": "acme"}).json()
    assert listed["owners"] == [{"id": "acme", "name": "Acme"}]
    assert {"id": "bitcoin", "family": "bitcoin"} in listed["networks"] and {"id": "base", "family": "evm"} in listed["networks"]
    body = {"book": "acme", "name": "Treasury", "address": "bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq", "networks": ["bitcoin"]}
    assert client.post("/api/v1/feeds/wallets", json=body).status_code == 403                    # authorized like every write
    assert client.post("/api/v1/feeds/wallets", json={**body, "entity_id": "personal"}, headers=headers).status_code == 422
    added = client.post("/api/v1/feeds/wallets", json=body, headers=headers).json()               # the book's one owner
    assert added["not_started"] == [] and rows(ledger, "SELECT entity_id FROM accounts WHERE id = ?", added["account_id"]) == [
        {"entity_id": "acme"}]
    store_ = sqlite3.connect(tmp_path / "sync.sqlite")
    source = store_.execute("SELECT id, label, provider FROM sources WHERE label = 'Treasury · bitcoin'").fetchone()
    assert source[2] == "utxo" and store_.execute("SELECT mode FROM jobs WHERE source_id = ?", (source[0],)).fetchone() == ("backfill",)
    store_.close()
    assert client.post("/api/v1/feeds/wallets", json={**body, "name": "Again"}, headers=headers).status_code == 422   # address taken
    # a book with two owners must say whose wallet it is
    two = {"book": "personal", "name": "Spare", "address": "0x" + "44" * 20, "networks": ["ethereum"]}
    assert "whose wallet" in client.post("/api/v1/feeds/wallets", json=two, headers=headers).json()["detail"]
    assert client.post("/api/v1/feeds/wallets", json={**two, "book": "nope"}, headers=headers).status_code == 404


def test_a_payment_with_no_category_goes_to_the_catch_all(tmp_path):
    import sqlite3
    from finsoft.feeds.engine import FeedEngine as Engine
    from finsoft.ledger.store import Editor
    from ledger_fixture import make_ledger
    ledger = make_ledger(tmp_path / "l.sqlite")
    db = sqlite3.connect(ledger)
    assert Engine._catch_all(db, "personal") is None                    # none marked: Crypto payments, as before
    Editor(ledger).set_catch_all("auto", True)
    assert Engine._catch_all(db, "personal") == "auto" and Engine._catch_all(db, "acme") is None


def test_details_stored_under_another_source_of_the_chain_complete_a_known_transaction(world):
    """A nonce search names a wallet's own transaction; its details arrived with another wallet's log discovery."""
    ledger, sync, engine, _ = world
    sync.add("s-w1", "0xn1", [("evm_transaction_reference", {"tx_hash": "0xn1"})])
    assert engine.run() == {"incomplete": 1}
    body = evm_records("0xn1", "2026-04-01T10:00:00", A1, X, wei=10 ** 16)
    sync.add("s-w1-monad", "0xn1", body)                               # another chain's transaction is not this one
    sync.add("s-dw", "0xn1", body[:1])                                 # without the receipt the fee would be missing
    engine.run()
    assert [r["status"] for r in rows(ledger, "SELECT status FROM feed_items WHERE network = 'ethereum' AND account_id = 'w1'")] == ["incomplete"]
    sync.add("s-dw", "0xn1", body[1:])
    engine.run()
    item = rows(ledger, "SELECT * FROM feed_items WHERE network = 'ethereum' AND account_id = 'w1'")
    assert [(i["status"], i["source_id"], i["occurred_at"]) for i in item] == [("question", "s-w1", "2026-04-01T10:00:00Z")]
    moves = json.loads(item[0]["payload"])["movements"]
    assert {(m["role"], m["quantity"]) for m in moves} == {("fee", "-0.000021"), ("principal", "-0.01")}
    sync.add("s-w1", "0xn2", [("evm_transaction_reference", {"tx_hash": "0xn2"})])       # details already there: read at once
    sync.add("s-dw", "0xn2", evm_records("0xn2", "2026-04-01T11:00:00", A1, X, wei=10 ** 16))
    engine.run()
    assert len(rows(ledger, "SELECT 1 FROM feed_items WHERE status = 'question' AND network = 'ethereum' AND account_id = 'w1'")) == 2


def test_a_waiting_transaction_from_before_the_start_is_settled_once(world):
    """Its details arrive and hold nothing of value: it stops waiting, instead of being read again on every run."""
    ledger, sync, engine, _ = world
    sync.add("s-w1", "0xo1", [("evm_log", token_log(SPAM, Y, A1, 5))])
    assert engine.run() == {"incomplete": 1}
    sync.add("s-w1", "0xo1", evm_records("0xo1", "2026-01-15T10:00:00", Y, SPAM, logs=[token_log(SPAM, Y, A1, 5)]))
    assert engine.run() == {"ignored": 1}
    assert engine.run() == {}
    assert not rows(ledger, "SELECT 1 FROM questions WHERE status = 'open'")


def test_long_decimals_post_exactly(world):
    """Costs and quantities with more digits than Python's default 28 neither unbalance an entry nor leave a residue."""
    ledger, sync, engine, _ = world
    db = store.connect(ledger)
    db.execute("DELETE FROM lots WHERE account_id = 'w1' AND asset_id = 'ETH'")
    lots = [(f"x{i}", "2021-01-01" if i % 2 else "2026-01-01", f"0.0{i}{'3' * 30}", f"{10 * i}.{str(i) * 31}") for i in range(1, 10)]
    db.executemany("INSERT INTO lots (id, account_id, asset_id, acquired_on, quantity, cost, original_quantity, original_cost, origin, created_at) "
                   "VALUES (?, 'w1', 'ETH', ?, ?, ?, ?, ?, 'opening', '2026-01-01')", [(i, day, n, c, n, c) for i, day, n, c in lots])
    held = sum_exact(n for _, _, n, _ in lots)
    db.commit()
    db.close()
    sync.add("s-w1", "0xp1", evm_records("0xp1", "2026-04-01T10:00:00", A1, X, wei=3 * 10 ** 17))
    assert engine.run() == {"question": 1}
    question = rows(ledger, "SELECT id FROM questions WHERE status = 'open'")[0]["id"]
    entry = engine.answer(question, {"action": "payment", "new_category": "Test costs"})["entry_id"]
    assert sum_exact(r["amount"] for r in rows(ledger, "SELECT amount FROM lines WHERE entry_id = ?", entry)) == 0
    left = rows(ledger, "SELECT quantity FROM lots WHERE account_id = 'w1' AND asset_id = 'ETH'")
    assert sum_exact(r["quantity"] for r in left) == sum_exact([held, "-0.300021"])     # less gas, to the last digit


@store.exact
def sum_exact(values):
    return sum((Decimal(v) for v in values), Decimal(0))


def test_waiting_log_discoveries_go_on_when_something_wakes_the_schedule(tmp_path):
    """A sync that is over wakes the schedule: discoveries that waited for it go on then; a failure does not stop the feed."""
    from finsoft.feeds.scheduler import Scheduler
    calls = []

    class Fake:
        def run(self, full=False):
            return {}

        def continue_tokens(self):
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError("no")
    clock = [datetime(2026, 4, 1, 6, 0, tzinfo=timezone.utc)]
    s = Scheduler(make_ledger(tmp_path / "finsoft.sqlite"), Fake(), Fake(), None, clock=lambda: clock[0], tz=timezone.utc, checks=Fake())
    s.run_due()
    clock[0] += timedelta(minutes=2)
    s.run_due()
    assert len(calls) == 1                         # nothing woke it
    for minutes in (1, 2):
        s.wake()
        clock[0] += timedelta(minutes=2)
        assert set(s.run_due()) == {"feed"}
    assert len(calls) == 3 and "tokens" not in s.status["errors"]
