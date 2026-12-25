"""Change checks: only wallets whose cheap signal moved get a (light) sync."""

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from finsoft.feeds.engine import FeedEngine
from finsoft.feeds.signals import ChangeCheck, TRANSFER, _pad
from finsoft.ingestion.repository import IngestionRepository
from finsoft.ingestion.service import IngestionService
from finsoft.ledger import store
from ledger_fixture import make_ledger
from test_feeds import Sync

A1, A2 = "0x" + "11" * 20, "0x" + "22" * 20
SOL, BTC = "So1anaWa11et1111111111111111111111111111111", "bc1qtestaddress000000000000000000000000000"


class Chains:
    def __init__(self):
        self.head, self.balances, self.logs, self.sig, self.btc, self.calls = 1000, {A1: "0x1", A2: "0x2"}, [], "sig1", 3, []

    def handle(self, request):
        self.calls.append(request.url.host)
        if request.url.host == "blockstream.info":
            return httpx.Response(200, json={"chain_stats": {"tx_count": self.btc}, "mempool_stats": {"tx_count": 0}})
        body = json.loads(request.content)
        batch = body if isinstance(body, list) else [body]
        out = []
        for call in batch:
            m, p = call["method"], call["params"]
            result = (hex(self.head) if m == "eth_blockNumber" else self.balances[p[0]] if m == "eth_getBalance"
                      else [l for l in self.logs if int(p[0]["fromBlock"], 16) <= l["block"] <= int(p[0]["toBlock"], 16)] if m == "eth_getLogs"
                      else [{"signature": self.sig}] if m == "getSignaturesForAddress" else None)
            out.append({"jsonrpc": "2.0", "id": call["id"], "result": result})
        return httpx.Response(200, json=out if isinstance(body, list) else out[0])


class Keys:
    def get(self, reference):
        return {"api_key": "synthetic-infura-key-0001"}


@pytest.fixture
def world(tmp_path):
    ledger = make_ledger(tmp_path / "finsoft.sqlite")
    db = store.connect(ledger)
    db.execute("DELETE FROM account_addresses")
    db.executemany("INSERT INTO account_addresses VALUES (?,?,?,NULL)", [
        ("w1", "ethereum", A1), ("dw", "ethereum", A2), ("w2", "solana", SOL), ("w1", "bitcoin", BTC)])
    db.commit()
    ledger_writer = store.Ledger(db, "test")
    for account, network in (("w1", "ethereum"), ("dw", "ethereum"), ("w2", "solana"), ("w1", "bitcoin")):
        # recent activity on each wallet's chain (in and out, positions unchanged)
        ledger_writer.post(store.Entry("2026-03-01", "transfer", "manual", [
            store.Line(account, 0, "ETH", "0.1", network=network), store.Line(account, 0, "ETH", "-0.1", network=network)]))
    db.commit()
    db.close()
    sync = Sync(tmp_path / "sync.sqlite")
    sync.source("e1", A1)
    sync.source("e2", A2)
    sync.source("s1", SOL, "solana", "solana")
    sync.source("b1", BTC, "bitcoin", "utxo")
    chains = Chains()
    service = IngestionService(IngestionRepository(tmp_path / "sync.sqlite"), Keys(), httpx.MockTransport(chains.handle))
    engine = FeedEngine(ledger, tmp_path / "sync.sqlite")
    clock = [datetime(2026, 4, 2, 12, 0, tzinfo=timezone.utc)]
    check = ChangeCheck(engine, service, transport=httpx.MockTransport(chains.handle), clock=lambda: clock[0], infura_rate=10 ** 9)
    return ledger, service, chains, check, clock


def finish_jobs(service):
    with service.repository.connection(True) as db:
        db.execute("UPDATE jobs SET status = 'completed'")


def test_only_changed_wallets_sync(world):
    ledger, service, chains, check, clock = world
    first = check.run()
    assert first["checked"] == 4 and first["queued"] == 4 and not first["errors"]       # never checked: sync once
    jobs = {j["source_id"]: j for s in ("e1", "e2", "s1", "b1") for j in service.repository.jobs(s)}
    assert {j["mode"] for j in jobs.values()} == {"routine"}
    assert "state" not in [x["name"] for x in jobs["e1"]["streams"]]                     # light sync
    # while their syncs run nothing more is queued and their stored checks stay as they were
    stored = sqlite3.connect(ledger).execute("SELECT key, checked_at FROM sync_signals WHERE key LIKE 'source:%'").fetchall()
    clock[0] += timedelta(minutes=5)
    second = check.run()
    assert second["queued"] == 0 and second["unchanged"] == 4
    assert sqlite3.connect(ledger).execute("SELECT key, checked_at FROM sync_signals WHERE key LIKE 'source:%'").fetchall() == stored
    finish_jobs(service)
    clock[0] += timedelta(hours=6)
    baseline = check.run()                                # right after a sync: the baseline, nothing to sync
    assert baseline["unchanged"] == 4 and baseline["queued"] == 0
    clock[0] += timedelta(hours=6)
    quiet = check.run()
    assert quiet["unchanged"] == 4 and quiet["queued"] == 0
    # a balance change, an incoming token, a new Solana signature; Bitcoin unchanged
    chains.head = 1500
    chains.balances[A1] = "0x5"
    chains.logs = [{"block": 1200, "topics": [TRANSFER, _pad("0x" + "99" * 20), _pad(A2)]}]
    chains.sig = "sig2"
    clock[0] += timedelta(hours=6)
    moved = check.run()
    assert sorted(moved["changed"]) == ["e1", "e2", "s1"] and moved["unchanged"] == 1 and moved["queued"] == 3


def test_a_wallet_read_from_logs_continues_its_log_discovery(world):
    """A wallet whose token history comes from logs (no free address index on its chain): when its check moves, its
    group's log discovery is queued again (once a round), or resumed when a backfill is paused; others get none."""
    from finsoft.ingestion.service import JobInput
    ledger, service, chains, check, clock = world
    service.create_job("e2", JobInput(mode="discover_tokens"))
    check.run()
    finish_jobs(service)
    clock[0] += timedelta(hours=12)
    first = check.run()                                   # a log discovery is not a sync of the wallet: its first one
    assert first["changed"] == ["e2"] and first["queued"] == 1
    finish_jobs(service)
    clock[0] += timedelta(hours=1)
    check.run()                                           # the baseline after that sync (its log discovery goes on)
    finish_jobs(service)
    chains.head = 1500
    chains.logs = [{"block": 1200, "topics": [TRANSFER, _pad("0x" + "99" * 20), _pad(A2)]}]
    clock[0] += timedelta(hours=6)
    moved = check.run()                                   # its routine sync first; the log discovery waits for it
    assert moved["changed"] == ["e2"] and moved["queued"] == 1 and moved["not_queued"] == 1
    finish_jobs(service)
    clock[0] += timedelta(minutes=30)
    later = check.run()
    assert later["tokens_queued"] == 1 and later["queued"] == 0
    tokens = [j for j in service.repository.jobs("e2") if j["mode"] == "discover_tokens"]
    assert len(tokens) == 3 and tokens[0]["status"] == "queued"           # the first, the baseline round's, this one
    assert [w["source_id"] for w in tokens[0]["plan"]["token_wallets"]] == ["e2"]
    assert not [j for j in service.repository.jobs("e1") if j["mode"] == "discover_tokens"]
    with service.repository.connection(True) as db:     # a backfill stopped by its request budget is resumed instead
        db.execute("UPDATE jobs SET status = 'paused', error_code = 'request_budget' WHERE id = ?", (tokens[0]["id"],))
        db.execute("UPDATE jobs SET status = 'completed' WHERE mode != 'discover_tokens'")
    chains.head = 1600
    chains.logs = [{"block": 1550, "topics": [TRANSFER, _pad("0x" + "99" * 20), _pad(A2)]}]
    clock[0] += timedelta(hours=6)
    again = check.run()
    assert again["changed"] == ["e2"] and again["queued"] == 1 and again["not_queued"] == 1    # the routine sync goes first
    assert service.repository.job(tokens[0]["id"])["status"] == "held"
    with service.repository.connection(True) as db:
        db.execute("UPDATE jobs SET status = 'completed' WHERE mode != 'discover_tokens'")
    assert check.continue_tokens() == {"tokens_resumed": 1}
    assert service.repository.job(tokens[0]["id"])["status"] == "queued"


def test_tiers_and_full_rounds(world):
    ledger, service, chains, check, clock = world
    check.run()
    finish_jobs(service)
    store.Editor(ledger).set_setting("sync_tiers", {"w1": "off", "w2": "weekly"})
    clock[0] += timedelta(hours=6)
    r = check.run()
    assert r["skipped_off"] == 2 and r["checked"] == 1 and r["not_due"] == 1   # w1 (two chains) off; the weekly wallet was checked 6 h ago
    clock[0] += timedelta(hours=20)
    r = check.run()
    assert r["checked"] == 1 and r["not_due"] == 1                         # a day later the weekly one is still not due
    clock[0] += timedelta(days=6)
    r = check.run()
    assert r["checked"] == 2 and r["not_due"] == 0                         # a week later it is
    full = check.run(full=True)
    assert full["queued"] == 2 and "e1" not in full["changed"]             # every wallet not off


def test_errors_keep_the_old_check(world):
    ledger, service, chains, check, clock = world

    def broken(request):
        return httpx.Response(503)
    check.transport = httpx.MockTransport(broken)
    r = check.run()
    assert set(r["errors"]) == {"evm/ethereum", "solana/solana", "esplora/bitcoin"} and r["queued"] == 0




def test_multicall_balance_encoding_round_trip():
    from finsoft.feeds.signals import MULTICALL3, decode_balances, encode_balances
    data = encode_balances(MULTICALL3, [A1, A2])
    assert data.startswith("0x82ad56cb") and (len(data) - 10) // 64 == 2 + 2 + 2 * 6
    assert data.count("4d2301cc" + "0" * 24 + A1[2:]) == 1
    # (bool, bytes)[] with balances 5 and 0 and one failed call
    word = lambda v: format(v, "064x")
    def result(entries):
        n = len(entries)
        head = word(32) + word(n)
        body, offsets = "", []
        for ok, value in entries:
            offsets.append(32 * n + len(body) // 2)
            body += word(int(ok)) + word(64) + (word(32) + word(value) if ok else word(0))
        return "0x" + head + "".join(word(o) for o in offsets) + body
    assert decode_balances(result([(True, 5), (True, 0)]), 2) == ["0x5", "0x0"]
    assert decode_balances(result([(True, 5), (False, 0)]), 2) == ["0x5", None]


def test_exchange_deposit_addresses_are_not_synced(world):
    """An exchange is followed through its institution (Plaid), not by syncing its deposit addresses on chain."""
    ledger, service, chains, check, clock = world
    db = store.connect(ledger)
    with db:
        db.execute("UPDATE account_addresses SET account_id = 'ex' WHERE network = 'bitcoin'")
    db.close()
    wallets, _ = check._wallets()
    assert {w["account"] for w in wallets} == {"w1", "dw", "w2"} and "ex" not in {w["account"] for w in wallets}


def test_a_paid_index_is_not_synced_where_a_keyless_explorer_reads_the_address(world):
    """A Litecoin address read by both Crypto APIs and the keyless explorer syncs only through the explorer; a
    paid-only address still syncs through its paid source."""
    ledger, service, chains, check, clock = world
    ltc, zec = "ltc1qsyntheticaddress0000000000000000000000", "t1Synthetic00000000000000000000000"
    db = store.connect(ledger)
    with db:
        db.executemany("INSERT INTO account_addresses VALUES (?,?,?,NULL)", [("w1", "litecoin", ltc), ("w2", "zcash", zec)])
    db.close()
    sync = sqlite3.connect(check.engine.sync_path)
    for source_id, address, network, provider in (("l-paid", ltc, "litecoin", "cryptoapis"), ("l-free", ltc, "litecoin", "utxo"),
                                                  ("z-paid", zec, "zcash", "cryptoapis")):
        sync.execute("INSERT INTO credentials (id, provider, label, configured) VALUES (?,?,?,1)", ("c-" + source_id, provider, "k"))
        sync.execute("INSERT INTO sources VALUES (?,?,?,?,?,?,?)", (source_id, f"wallet · {network}", provider, None, "c-" + source_id,
                                                                   json.dumps({"network": network, "address": address}), "2026-01-01"))
    sync.commit()
    sync.close()
    ids = {w["id"] for w in check._wallets()[0]}
    assert "l-free" in ids and "l-paid" not in ids and "z-paid" in ids


def test_zcash_transparent_addresses_read_through_the_keyless_explorer():
    from finsoft.feeds.history import check_address, history_source
    from finsoft.ingestion.public_http import endpoint
    assert history_source("zcash", "t1" + "a" * 33)[0] == "utxo"
    check_address("zcash", "t1" + "a" * 33)
    with pytest.raises(ValueError):
        check_address("zcash", "zs1" + "a" * 75)              # shielded addresses have no public history
    assert endpoint("blockchair", "/zcash/dashboards/address/t1" + "a" * 33, None)[0].startswith("https://api.blockchair.com/zcash/")


def test_a_wallet_on_a_log_chain_in_no_discovery_group_gets_its_own_going_forward(world):
    """Base has no free address index: a wallet there that is in no discovery group gets one of its own, from the
    block the chain's check had reached (forward only), never for a wallet switched off or already in a group. A
    wallet held by another sync starts at a later round from the block kept for it, so nothing is skipped; the
    round that starts a discovery leaves its routine sync to the next round."""
    from finsoft.ingestion.service import JobInput
    ledger, service, chains, check, clock = world
    A3, A4, A5, A6 = ("0x" + b * 20 for b in ("33", "44", "55", "66"))
    db = store.connect(ledger)
    db.executemany("INSERT INTO account_addresses VALUES (?,?,?,NULL)",
                   [("w1", "base", A3), ("dw", "base", A4), ("w2", "base", A5), ("dw", "base", A6)])
    db.execute("INSERT INTO settings VALUES ('sync_tiers', ?)", (json.dumps({"w1": "daily", "dw": "daily", "w2": "off"}),))
    db.commit()
    db.close()
    sync = Sync(service.repository.path)
    for source, address in (("e3", A3), ("e4", A4), ("e5", A5), ("e6", A6)):
        sync.source(source, address, "base")
        chains.balances[address] = "0x0"
    service.create_job("e4", JobInput(mode="discover_tokens"))          # already in a group
    finish_jobs(service)
    service.create_job("e6", JobInput(mode="routine"))                  # held by another sync this round
    first = check.run()
    assert first["tokens_started"] == 1 and first["tokens_waiting"] == 1
    tokens = lambda s: [j for j in service.repository.jobs(s) if j["mode"] == "discover_tokens"]
    own = tokens("e3")
    assert len(own) == 1 and [w["source_id"] for w in own[0]["plan"]["token_wallets"]] == ["e3"]
    assert own[0]["plan"]["ranges"]["token_history"][0] == 1000          # this round's head: the chain was never checked
    assert [j["mode"] for j in service.repository.jobs("e3")] == ["discover_tokens"]   # its routine sync waits a round
    assert not service.repository.jobs("e5") and len(tokens("e4")) == 1
    kept = dict(sqlite3.connect(ledger).execute("SELECT key, value FROM sync_signals WHERE key LIKE 'tokens_start:%'"))
    assert {k: json.loads(v) for k, v in kept.items()} == {"tokens_start:e6": {"block": 1000}}
    finish_jobs(service)
    chains.head = 1500
    clock[0] += timedelta(hours=6)
    second = check.run()
    assert second["tokens_started"] == 1 and "tokens_waiting" not in second
    later = tokens("e6")
    assert len(later) == 1 and later[0]["plan"]["ranges"]["token_history"][0] == 1000   # from the kept block: no gap
    assert "routine" in [j["mode"] for j in service.repository.jobs("e3")] and len(tokens("e3")) == 1
    assert not sqlite3.connect(ledger).execute("SELECT 1 FROM sync_signals WHERE key LIKE 'tokens_start:%'").fetchall()


def stop_job(service, job_id, status, code=None, message=None):
    with service.repository.connection(True) as db:
        db.execute("UPDATE jobs SET status = ?, error_code = ?, message = ? WHERE id = ?", (status, code, message, job_id))


def settle(world):
    """Every wallet synced once and its check a baseline."""
    ledger, service, chains, check, clock = world
    check.run()
    finish_jobs(service)
    clock[0] += timedelta(hours=6)
    check.run()
    finish_jobs(service)
    clock[0] += timedelta(hours=6)


def open_jobs(service, source_id):
    return [(j["mode"], j["status"]) for j in service.repository.jobs(source_id) if j["status"] not in ("completed", "cancelled")]


def test_a_stopped_history_search_does_not_keep_the_wallet_from_its_routine_sync(world):
    """The search is set aside, the routine sync runs, and the search goes on as soon as that sync is over."""
    from finsoft.ingestion.service import JobInput
    ledger, service, chains, check, clock = world
    settle(world)
    search = service.create_job("e1", JobInput(mode="discover_tokens"))
    stop_job(service, search["id"], "blocked", "provider_busy")
    chains.head, chains.balances[A1] = 1500, "0x5"
    moved = check.run()
    assert moved["changed"] == ["e1"] and moved["queued"] == 1
    assert sorted(open_jobs(service, "e1")) == [("discover_tokens", "held"), ("routine", "queued")]
    assert check.continue_tokens() == {} and ("discover_tokens", "held") in open_jobs(service, "e1")     # still syncing
    finish = next(j for j in service.repository.jobs("e1") if j["mode"] == "routine" and j["status"] == "queued")
    stop_job(service, finish["id"], "completed")
    assert check.continue_tokens() == {"tokens_resumed": 1}
    assert open_jobs(service, "e1") == [("discover_tokens", "queued")]
    assert check.continue_tokens() == {}                                          # once


def test_a_change_whose_sync_failed_is_tried_again_every_round(world):
    ledger, service, chains, check, clock = world
    settle(world)
    chains.head, chains.balances[A1] = 1500, "0x5"
    clock[0] = datetime.now(timezone.utc) + timedelta(minutes=1)      # after the syncs above began
    assert check.run()["changed"] == ["e1"]
    job = next(j for j in service.repository.jobs("e1") if j["status"] == "queued")
    stop_job(service, job["id"], "blocked", "provider_busy")
    store.Editor(ledger).set_setting("sync_tiers", {"w1": "weekly", "dw": "weekly", "w2": "weekly"})
    clock[0] += timedelta(hours=24)
    again = check.run()                                   # nothing new on chain, and the wallet is not due by its tier
    assert again["changed"] == ["e1"] and again["resumed"] == 1
    assert service.repository.job(job["id"])["status"] == "queued"
    with service.repository.connection(True) as db:       # it began before the change was seen again: one more reads up to it
        db.execute("UPDATE jobs SET status = 'completed', created_at = ? WHERE id = ?", (clock[0].isoformat(), job["id"]))
    clock[0] += timedelta(hours=24)
    assert check.run()["changed"] == []


def test_a_change_during_an_open_sync_gets_another_sync(world):
    ledger, service, chains, check, clock = world
    settle(world)
    chains.head, chains.balances[A2] = 1500, "0x5"
    clock[0] = datetime.now(timezone.utc) + timedelta(minutes=1)      # after the syncs above began
    assert check.run()["changed"] == ["e2"]               # its sync stays open
    chains.head = 1600                                    # a token arrives meanwhile: only this round's log scan shows it
    chains.logs = [{"block": 1550, "topics": [TRANSFER, _pad("0x" + "99" * 20), _pad(A2)]}]
    clock[0] += timedelta(hours=24)
    during = check.run()
    assert during["changed"] == ["e2"] and during["already_syncing"] == 1
    finish_jobs(service)
    clock[0] += timedelta(hours=24)
    assert check.run()["queued"] == 1


@pytest.mark.parametrize("status,code,message,outcome", [
    ("paused", "request_budget", "budget", "resumed"), ("blocked", "index_behind", "behind", "resumed"),
    ("blocked", "wrong_network", "catching up", "resumed"), ("paused", None, "The app restarted. Resume from the saved page.", "resumed"),
    ("paused", None, None, "not_queued"), ("blocked", "reorg", "changed", "queued")])
def test_a_routine_sync_that_stopped_by_itself_goes_on(world, status, code, message, outcome):
    """Resumed with a routine sync's request ceiling; replaced when its saved block changed; left when the owner paused it."""
    from finsoft.feeds.signals import ROUTINE_REQUESTS
    from finsoft.ingestion.service import JobInput
    ledger, service, chains, check, clock = world
    job = service.create_job("b1", JobInput(mode="routine"))
    stop_job(service, job["id"], status, code, message)
    assert check._queue("b1") == outcome
    now_ = service.repository.job(job["id"])
    if outcome == "resumed":
        assert now_["status"] == "queued" and now_["request_limit"] == ROUTINE_REQUESTS
    elif outcome == "queued":
        assert now_["status"] == "cancelled" and open_jobs(service, "b1") == [("routine", "queued")]
    else:
        assert now_["status"] == "paused"


def test_a_source_with_another_address_is_not_matched_to_an_account_by_its_name(world):
    """A source whose address was taken off the account (a contract registered as a wallet in error) stays off: only a
    key's source, or one of an account with no address recorded, goes by name."""
    ledger, service, chains, check, clock = world
    db = store.connect(ledger)
    name = db.execute("SELECT name FROM accounts WHERE id = 'w1'").fetchone()[0]
    db.close()
    Sync(service.repository.path).source("other", "0x" + "77" * 20)
    with service.repository.connection(True) as sync:
        sync.execute("UPDATE sources SET label = ? WHERE id = 'other'", (f"{name} · ethereum",))
    assert "other" not in {w["id"] for w in check._wallets()[0]}
    db = store.connect(ledger)
    with db:
        db.execute("DELETE FROM account_addresses WHERE account_id = 'w1' AND network = 'ethereum'")
    db.close()
    assert "other" in {w["id"] for w in check._wallets()[0]}


def test_a_first_log_discovery_begins_where_the_feed_does(world):
    """The feed books nothing from before its start: a search still in older blocks is started again from the newest
    block pinned before it; a search past it goes on; an account read from its beginning gets its whole history."""
    from finsoft.ingestion.service import JobInput
    ledger, service, chains, check, clock = world

    def feed(accounts):
        db = store.connect(ledger)
        with db:
            db.execute("INSERT INTO settings VALUES ('feed', ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                       (json.dumps({"start": "2026-03-31T00:00:00.000000Z", "accounts": accounts}),))
        db.close()

    def pin(block, at):
        job = service.create_job("e2", JobInput(mode="routine"))
        with service.repository.connection(True) as db:
            db.execute("UPDATE jobs SET status = 'completed', updated_at = ?, plan_json = json_set(plan_json, '$.anchor', json(?)) WHERE id = ?",
                       (at, json.dumps({"block_number": block}), job["id"]))

    def stopped(block):
        job = service.create_job("e1", JobInput(mode="discover_tokens", request_limit=500))
        stop_job(service, job["id"], "paused", "request_budget", "budget")
        with service.repository.connection(True) as db:
            db.execute("UPDATE job_streams SET cursor_json = ? WHERE job_id = ? AND name = 'token_history'",
                       (json.dumps({"block": block, "span": 10}), job["id"]))
        return job["id"]
    pin(600, "2026-03-01T00:00:00+00:00")
    pin(700, "2026-03-30T23:00:00+00:00")
    pin(900, "2026-04-01T00:00:00+00:00")                 # after the feed's start: not a block known to be before it
    feed({})
    old = stopped(100)
    assert check._queue_tokens("e1", set()) == "tokens_queued"
    new = service.repository.token_jobs("e1")[0]
    assert service.repository.job(old)["status"] == "cancelled" and new["status"] == "queued" and new["request_limit"] == 500
    assert new["plan"]["ranges"]["token_history"][0] == 700
    stop_job(service, new["id"], "cancelled")             # one cancelled before it finished: again from there, not from zero
    assert check._queue_tokens("e1", set()) == "tokens_queued"
    again = service.repository.token_jobs("e1")[0]
    assert again["plan"]["ranges"]["token_history"][0] == 700
    stop_job(service, again["id"], "cancelled")
    past = stopped(800)
    assert check._queue_tokens("e1", set()) == "tokens_resumed" and service.repository.job(past)["status"] == "queued"
    stop_job(service, past, "cancelled")
    feed({"w1": None})
    whole = stopped(100)
    assert check._queue_tokens("e1", set()) == "tokens_resumed" and service.repository.job(whole)["status"] == "queued"
