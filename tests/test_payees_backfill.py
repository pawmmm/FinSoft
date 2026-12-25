"""The history clean-up of payees (scripts/payees_backfill.py): grouping past entries' payee texts by their cleaned
words, a batch naming groups (a payee, or a description moved to the memo, or left), a dry run that changes nothing,
amounts untouched, entries that have a payee left alone, the audit log, and running a batch twice."""

import csv
import importlib.util
import json
from pathlib import Path

import pytest

from finsoft.ledger import store
from finsoft.ledger.store import Entry, Ledger, Line
from ledger_fixture import make_ledger

SPEC = importlib.util.spec_from_file_location("payees_backfill", Path(__file__).resolve().parents[1] / "scripts" / "payees_backfill.py")
backfill = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(backfill)


@pytest.fixture
def data(tmp_path):
    path = make_ledger(tmp_path / "finsoft.sqlite")
    db = store.connect(path)
    L = Ledger(db, "fixture")
    for n, (payee, memo) in enumerate([("Shop-mart #0012", None), ("SHOP-MART #0034", "socks"), ("Shopmart", None),
                                       ("Sm Supercenter #056", None), ("Groceries", None), ("Groceries", "milk"), ("Odd Shop", None)]):
        L.post(Entry(f"2026-03-{n + 1:02d}", "payment", "manual", [Line("chk", "-10", "USD", "-10"), Line("groceries", "10")],
                     payee=payee, memo=memo))
    db.commit()
    db.close()
    return tmp_path


def rows(data, sql, *args):
    db = store.connect(data / "finsoft.sqlite", readonly=True)
    try:
        return [dict(r) for r in db.execute(sql, args)]
    finally:
        db.close()


def write(path, *rows_):
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["key", "action", "payee"])
        w.writerows(rows_)
    return path


def test_propose_groups_by_cleaned_words(data):
    backfill.propose(data)
    groups = {r["key"]: r for r in csv.DictReader(open(data / "payees-backfill" / "groups.csv"))}
    assert groups["shop mart"]["entries"] == "2" and groups["shopmart"]["entries"] == "1"
    assert groups["groceries"]["entries"] == "2" and groups["sm supercenter"]["suggested"] == "Sm Supercenter"


def test_apply_a_batch(data):
    totals = rows(data, "SELECT sum(CAST(amount AS REAL)) t, count(*) n FROM lines")[0]
    batch = write(data / "b.csv", ["shop mart", "payee", "Shopmart"], ["shopmart", "payee", "Shopmart"],
                  ["sm supercenter", "payee", "Shopmart"], ["groceries", "memo", ""], ["odd shop", "skip", ""])
    assert backfill.apply(data, batch, dry_run=True) == {"payee": 4, "memo": 2, "skip": 1}
    assert rows(data, "SELECT count(*) n FROM entries WHERE payee_id IS NOT NULL")[0]["n"] == 0         # a dry run changes nothing
    assert backfill.apply(data, batch) == {"payee": 4, "memo": 2, "skip": 1}
    named = rows(data, "SELECT payee, memo, description FROM entries WHERE payee_id IS NOT NULL ORDER BY occurred_on")
    assert named == [{"payee": "Shopmart", "memo": None, "description": "Shop-mart #0012"},
                     {"payee": "Shopmart", "memo": "socks", "description": "SHOP-MART #0034"},
                     {"payee": "Shopmart", "memo": None, "description": "Shopmart"},
                     {"payee": "Shopmart", "memo": None, "description": "Sm Supercenter #056"}]
    moved = rows(data, "SELECT payee, memo, description FROM entries WHERE description = 'Groceries' ORDER BY occurred_on")
    assert moved == [{"payee": None, "memo": "Groceries", "description": "Groceries"},          # the text becomes the memo
                     {"payee": None, "memo": "milk", "description": "Groceries"}]               # an existing memo stays
    assert rows(data, "SELECT payee FROM entries WHERE occurred_on = '2026-03-07'")[0]["payee"] == "Odd Shop"
    assert rows(data, "SELECT sum(CAST(amount AS REAL)) t, count(*) n FROM lines")[0] == totals  # no amount changed
    logs = [json.loads(r["detail"]) for r in rows(data, "SELECT detail FROM audit_log WHERE action = 'payee_backfill' ORDER BY id")]
    assert sorted(len(l["entries"]) for l in logs) == [1, 1, 2, 2] and {l["action"] for l in logs} == {"payee", "memo"}
    assert backfill.apply(data, batch) == {"skip": 1}                                         # again: nothing left to name


def test_a_row_can_set_a_memo(data):
    batch = data / "b.csv"
    with open(batch, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["key", "action", "payee", "memo"])
        w.writerow(["shop mart", "payee", "Shopmart", "Store run"])
    backfill.apply(data, batch)
    assert rows(data, "SELECT memo FROM entries WHERE payee_id IS NOT NULL ORDER BY occurred_on") == [{"memo": "Store run"}, {"memo": "socks"}]


def test_a_batch_is_checked_before_anything_changes(data):
    with pytest.raises(SystemExit, match="action must be"):
        backfill.apply(data, write(data / "b.csv", ["shopmart", "rename", "Shopmart"]))
    with pytest.raises(SystemExit, match="payee name is needed"):
        backfill.apply(data, write(data / "b.csv", ["shopmart", "payee", ""]))
    assert rows(data, "SELECT count(*) n FROM audit_log WHERE action = 'payee_backfill'")[0]["n"] == 0


def test_an_ai_first_pass_suggests_without_changing_the_books(data):
    from finsoft.security.secrets import memory_secrets
    key = "sk-test-" + "0123456789abcdefghijklmnop"                      # a test value only
    secrets = memory_secrets({("org.finsoft.server", "openai.key"): key}).app
    sent = []

    def transport(url, body, headers):
        sent.append((body, headers))
        request = json.loads(body["input"])
        items = [{"id": g["id"], "action": "memo" if "Groceries" in g["texts"] else "payee",
                  "payee": None if "Groceries" in g["texts"] else "Shopmart", "confidence": 0.9, "unsure_reason": None}
                 for g in request["groups"]]
        return 200, {"status": "completed", "output": [{"type": "message", "content": [{"type": "output_text",
                     "text": json.dumps({"items": items})}]}], "usage": {"input_tokens": 500, "output_tokens": 100}}

    backfill.propose(data)
    write(data / "payees-backfill" / "batch-001.csv", ["odd shop", "skip", ""])      # decided already: not sent
    before = rows(data, "SELECT count(*) n FROM entries WHERE payee_id IS NOT NULL")[0]["n"]
    out = backfill.suggest(data, size=2, workers=2, transport=transport, secrets=secrets)
    got = {r["key"]: r for r in csv.DictReader(open(out))}
    assert {"shop mart", "shopmart", "sm supercenter", "groceries"} <= set(got) and "odd shop" not in got
    assert (got["groceries"]["action"], got["groceries"]["payee"]) == ("memo", "")
    assert got["sm supercenter"]["payee"] == "Shopmart"
    request = json.loads(sent[0][0]["input"])
    assert set(request) == {"known_payees", "groups"} and request["groups"][0]["books"] == ["personal"]
    assert "10" not in json.dumps(request["groups"])                              # no amounts are sent
    assert sent[0][1] == {"Authorization": f"Bearer {key}"} and sent[0][0]["store"] is False
    assert rows(data, "SELECT count(*) n FROM entries WHERE payee_id IS NOT NULL")[0]["n"] == before
    assert {r["outcome"] for r in rows(data, "SELECT outcome FROM ai_usage")} == {"ok"} and len(sent) == len(rows(data, "SELECT id FROM ai_usage"))
