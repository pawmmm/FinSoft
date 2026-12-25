"""Changing a transaction's category or account in the register: a category to another category, a transfer through
Transfers in transit to a category (its other side is voided), a category to an account; refused for lots and other owners, allowed in filed
years; every change in the audit log; over HTTP."""

import sqlite3

import pytest
from fastapi.testclient import TestClient

from finsoft.api import create_app
from finsoft.ledger import store
from finsoft.ledger.store import Editor, Entry, Ledger, LedgerError, Line
from finsoft.security.secrets import memory_secrets
from ledger_fixture import make_ledger


def rows(path, sql, *args):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in db.execute(sql, args)]
    finally:
        db.close()


def post(path, day, lines, **kw):
    db = store.connect(path)
    try:
        with db:
            return Ledger(db, "test").post(Entry(day, kw.pop("kind", "transfer"), "manual", lines, **kw))
    finally:
        db.close()


def usd(account, amount):
    return Line(account, amount, "USD", amount, "cash")


def test_change_counter(tmp_path):
    ledger = make_ledger(tmp_path / "finsoft.sqlite")
    # a transfer "from savings" that savings never sent: checking +15 / in transit, savings −15 / in transit
    mine = post(ledger, "2026-03-20", [usd("chk", "15"), Line("transit", "-15", role="counter")], link_id="L1")
    other = post(ledger, "2026-03-20", [usd("brk", "-15"), Line("transit", "15", role="counter")], link_id="L1")
    editor = Editor(ledger)
    out = editor.change_counter(mine, "chk", "groceries")
    assert out["voided"] == [other]
    assert [(l["account_id"], l["amount"], l["asset_id"]) for l in rows(ledger, "SELECT * FROM lines WHERE entry_id = ? ORDER BY position", mine)] == \
        [("chk", "15", "USD"), ("groceries", "-15", None)]
    assert rows(ledger, "SELECT status FROM entries WHERE id = ?", other)[0]["status"] == "void"
    assert rows(ledger, "SELECT kind, link_id FROM entries WHERE id = ?", mine)[0] == {"kind": "deposit", "link_id": None}

    pay = post(ledger, "2026-03-21", [usd("chk", "-50"), Line("groceries", "50", role="counter")], kind="payment")
    editor.change_counter(pay, "chk", "auto")                                      # category → category
    editor.change_counter(pay, "chk", "visa")                                      # category → an account: a card payment
    assert [(l["account_id"], l["amount"], l["asset_id"], l["quantity"]) for l in rows(ledger, "SELECT * FROM lines WHERE entry_id = ? ORDER BY position", pay)] == \
        [("chk", "-50", "USD", "-50"), ("visa", "50", "USD", "50")]
    log = rows(ledger, "SELECT detail FROM audit_log WHERE action = 'change_counter' ORDER BY id")
    assert len(log) == 3 and '"to_name": "Visa"' in log[-1]["detail"]

    split = post(ledger, "2026-03-22", [usd("chk", "-30"), Line("groceries", "20"), Line("auto", "10")], kind="payment")
    with pytest.raises(LedgerError, match="split"):
        editor.change_counter(split, "chk", "fuel")
    with pytest.raises(LedgerError, match="same owner"):
        editor.change_counter(pay, "chk", "dw")                                    # another owner's account
    db = sqlite3.connect(ledger)
    with db:
        db.execute("INSERT INTO periods VALUES ('personal', '2026-03-31', 'filed')")
    db.close()
    editor.change_counter(pay, "chk", "groceries")                                # a filed year: allowed, and marked
    assert '"filed_year": true' in rows(ledger, "SELECT detail FROM audit_log WHERE action = 'change_counter' ORDER BY id DESC")[0]["detail"]


def test_description_and_memo_can_change(tmp_path):
    ledger = make_ledger(tmp_path / "finsoft.sqlite")
    pay = post(ledger, "2026-03-21", [usd("chk", "-50"), Line("groceries", "50", role="counter")], kind="payment", payee="STORE 0042",
               memo="card 1234")
    db = sqlite3.connect(ledger)
    with db:
        db.execute("INSERT INTO periods VALUES ('personal', '2026-03-31', 'filed')")
    db.close()
    editor = Editor(ledger)
    editor.set_text(pay, payee="  Corner   Store ")                                 # filed years too; spaces tidied
    assert rows(ledger, "SELECT payee, memo FROM entries WHERE id = ?", pay)[0] == {"payee": "Corner Store", "memo": "card 1234"}
    editor.set_text(pay, memo="")                                                    # cleared
    assert rows(ledger, "SELECT memo FROM entries WHERE id = ?", pay)[0]["memo"] is None
    log = rows(ledger, "SELECT detail FROM audit_log WHERE action = 'edit_text' ORDER BY id")
    assert len(log) == 2 and '"from": "STORE 0042"' in log[0]["detail"]
    with pytest.raises(LedgerError):
        editor.set_text(pay)
    with pytest.raises(LedgerError):
        editor.set_text(pay, payee="x" * 201)
    app = create_app(tmp_path, ledger_path=ledger, ingestion_database=tmp_path / "sync.sqlite", run_worker=False, secrets=memory_secrets())
    client = TestClient(app, client=("127.0.0.1", 50000))
    headers = {"X-Finsoft-Token": client.get("/api/v1/session").json()["token"], "Origin": "http://testserver"}
    assert client.put(f"/api/v1/ledger/entries/{pay}/text", json={"memo": "weekly shop"}, headers=headers).status_code == 200
    entry = next(t for t in client.get("/api/v1/ledger/accounts/chk/transactions").json()["transactions"] if t["id"] == pay)
    assert (entry["payee"], entry["memo"], entry["editable"], entry["filed"]) == ("Corner Store", "weekly shop", True, True)
    assert entry["legs"][0]["parts"][0]["amount"] == "-50"                           # as the account sees it


def test_change_counter_over_http(tmp_path):
    ledger = make_ledger(tmp_path / "finsoft.sqlite")
    pay = post(ledger, "2026-03-21", [usd("chk", "-50"), Line("groceries", "50", role="counter")], kind="payment")
    app = create_app(tmp_path, ledger_path=ledger, ingestion_database=tmp_path / "sync.sqlite", run_worker=False, secrets=memory_secrets())
    client = TestClient(app, client=("127.0.0.1", 50000))
    headers = {"X-Finsoft-Token": client.get("/api/v1/session").json()["token"], "Origin": "http://testserver"}
    entry = next(t for t in client.get("/api/v1/ledger/accounts/chk/transactions").json()["transactions"] if t["id"] == pay)
    assert entry["editable"] is True
    r = client.put(f"/api/v1/ledger/entries/{pay}/counter", json={"account_id": "chk", "target_id": "auto"}, headers=headers)
    assert r.status_code == 200 and r.json()["to"] == "auto"
    entry = next(t for t in client.get("/api/v1/ledger/accounts/chk/transactions").json()["transactions"] if t["id"] == pay)
    assert entry["legs"][0]["category"] == "Auto"
    assert client.put(f"/api/v1/ledger/entries/{pay}/counter", json={"account_id": "chk", "target_id": "nope"}, headers=headers).status_code == 404


def test_splits_in_the_register(tmp_path):
    """A mortgage payment recorded line by line (principal through Transfers in transit to the loan, interest, tax,
    insurance): each line shows its own category or transfer, and one line can be changed alone."""
    from finsoft.ledger.read import LedgerFile
    from finsoft.ledger.views import register
    ledger = make_ledger(tmp_path / "finsoft.sqlite")
    db = store.connect(ledger)
    with db:
        for cid, name in (("interest", "Interest Mortgage"), ("tax", "Property"), ("ins", "Insurance")):
            db.execute("INSERT INTO accounts (id, entity_id, type, subtype, name, origin, created_at) VALUES (?, 'personal', 'expense', "
                       "'category', ?, 'manual', '2026-01-01')", (cid, name))
    db.close()
    pay = post(ledger, "2026-08-15", [usd("chk", "-2000"), usd("chk", "-600.55"), Line("interest", "600.55"), usd("chk", "-800"),
                                      Line("tax", "800"), usd("chk", "-1100"), Line("ins", "1100"), Line("transit", "2000")],
               kind="split", link_id="M1")
    post(ledger, "2026-08-15", [usd("mortgage", "2000"), Line("transit", "-2000")], link_id="M1")
    t = next(x for x in register(LedgerFile(ledger), "chk")["transactions"] if x["id"] == pay)
    shown = [(leg["amount_usd"], leg["category"], leg["transfer_account"]) for leg in t["legs"]]
    assert shown == [("-2000", None, "Mortgage"), ("-600.55", "Interest Mortgage", None), ("-800", "Property", None),
                     ("-1100", "Insurance", None)]
    insurance = t["legs"][3]["parts"][0]["line_id"]
    Editor(ledger).change_counter(pay, "chk", "auto", line_id=insurance)
    t = next(x for x in register(LedgerFile(ledger), "chk")["transactions"] if x["id"] == pay)
    assert [leg["category"] for leg in t["legs"]] == [None, "Interest Mortgage", "Property", "Auto"]
    assert rows(ledger, "SELECT count(*) n FROM entries WHERE link_id = 'M1' AND status = 'posted'")[0]["n"] == 2   # the loan side stays
