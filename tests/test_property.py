"""Property values: a recorded value posts a revaluation entry (the property against the owner's Property revaluation
account) for the difference from the balance that day, so the register shows it and the balance is the value. Readings
keep their provenance; back-dated, replaced or accepted readings repost the revaluations from their day."""

import base64
import json
import sqlite3
from decimal import Decimal

import pytest

from finsoft.books.service import BooksService
from finsoft.evidence import EvidenceStore
from finsoft.ledger import store
from finsoft.ledger.read import LedgerFile
from finsoft.property.service import PropertyError, PropertyService
from ledger_fixture import AS_OF, make_ledger
from test_books import NET_WORTH, find

ACTOR = "mcp:Test agent"
PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32).decode()


@pytest.fixture
def ledger(tmp_path):
    return make_ledger(tmp_path / "ledger.sqlite")


@pytest.fixture
def service(tmp_path, ledger):
    return PropertyService(ledger, EvidenceStore(tmp_path / "data"), today=lambda: AS_OF)


def books(ledger):
    return BooksService(LedgerFile(ledger), today=lambda: AS_OF)


def revaluations(ledger):
    db = sqlite3.connect(ledger)
    return [(r[0], Decimal(r[1]), r[2]) for r in db.execute(
        "SELECT e.occurred_on, l.amount, e.payee FROM entries e JOIN lines l ON l.entry_id = e.id WHERE e.kind = 'revaluation' "
        "AND e.status = 'posted' AND l.account_id = 'house' ORDER BY e.occurred_on")]


def balance(ledger):
    return find(books(ledger).tree("personal"), "house")[2]["balance"]


def test_list_property_accounts(service):
    houses = service.list(["personal"])
    assert [(p["id"], p["kind"], p["cost"], p["value"], p["value_source"]) for p in houses] == [
        ("house", "real_estate", "500000.00", "500000.00", "the books")]
    assert houses[0]["loans"] == [{"id": "mortgage", "name": "Mortgage", "balance": "-200000.00"}]
    assert service.list(["acme"]) == []
    with pytest.raises(PropertyError):
        service.list(["acme"], book="personal")                     # not approved for that book


def test_gold_is_a_property_that_takes_values(tmp_path, ledger):
    """An account of kind gold (coins, bars) is listed as property of kind gold and a recorded value revalues it."""
    from finsoft.accounting.service import AccountingService
    coins = AccountingService(ledger).create_account(["personal"], "personal", "Gold coins", "gold", ACTOR)
    db = store.connect(ledger)
    store.Ledger(db, "test").post(store.Entry("2026-01-05", "opening", "manual", [
        store.Line(coins["id"], "9000", "USD", "9000"), store.Line("open_p", "-9000")]))
    db.commit()
    db.close()
    service = PropertyService(ledger, EvidenceStore(tmp_path / "data"), today=lambda: AS_OF)
    gold = next(p for p in service.list(["personal"]) if p["id"] == coins["id"])
    assert (gold["kind"], gold["cost"], gold["value"]) == ("gold", "9000.00", "9000.00")
    result = service.set_value(["personal"], coins["id"], "9900", "Dealer", ACTOR, as_of="2026-02-01")
    assert result["status"] == "applied"
    gold = next(p for p in service.list(["personal"]) if p["id"] == coins["id"])
    assert (gold["cost"], gold["value"]) == ("9000.00", "9900.00")

def test_a_value_is_a_revaluation_entry(tmp_path, service, ledger):
    result = service.set_value(["personal"], "house", "540000", "Estimator", ACTOR, as_of="2026-02-01", low="520000", high="560000",
                               url="https://estimates.example/house", evidence_text="Estimate: $540,000", evidence_image=PNG)
    assert result["status"] == "applied" and result["previous_value"] == "500000.00" and result["change_percent"] == "8.0"
    assert revaluations(ledger) == [("2026-02-01", Decimal("40000"), "Estimator")]
    db = sqlite3.connect(ledger)
    entry = db.execute("SELECT memo, note, origin FROM entries WHERE kind = 'revaluation'").fetchone()
    assert entry == ("Estimate: $540,000.00 (range $520,000.00–$560,000.00)", "https://estimates.example/house", "valuation")
    counter = db.execute("SELECT a.name, a.type, l.amount FROM lines l JOIN accounts a ON a.id = l.account_id JOIN entries e ON e.id = l.entry_id "
                         "WHERE e.kind = 'revaluation' AND a.id != 'house'").fetchone()
    assert counter == ("Property revaluation", "equity", "-40000")
    tree = books(ledger).tree("personal")
    assert find(tree, "house")[2]["balance"] == "540000.00" and Decimal(tree["net_worth"]) == NET_WORTH + 40000
    months = books(ledger).run("personal", lambda ctx: {d: v.value for d, v in zip(ctx.months, ctx.monthly["house"])})
    assert months["2026-01-31"] == Decimal("500000") and months["2026-02-28"] == Decimal("540000")
    snap = books(ledger).snapshot("personal", "house")
    assert snap["account"]["valuable"] and "valuations" not in snap
    kept = json.loads(db.execute("SELECT evidence FROM account_valuations").fetchone()[0])
    assert all((tmp_path / "data" / e["path"]).exists() for e in kept)
    listed = service.list(["personal"])[0]
    assert (listed["cost"], listed["value"], listed["value_as_of"], listed["value_source"]) == ("500000.00", "540000.00", "2026-02-01", "Estimator")
    # the same reading again changes nothing
    assert service.set_value(["personal"], "house", "540000.00", "Estimator", ACTOR, as_of="2026-02-01", low="520000", high="560000",
                             url="https://estimates.example/house")["status"] == "unchanged"
    assert len(revaluations(ledger)) == 1
    assert db.execute("SELECT actor FROM audit_log WHERE action = 'valuation'").fetchone()[0] == ACTOR


def test_readings_hold_from_their_day_whatever_the_order(service, ledger):
    service.set_value(["personal"], "house", "560000", "Estimator", ACTOR, as_of="2026-03-01")
    service.set_value(["personal"], "house", "520000", "Estimator", ACTOR, as_of="2026-02-01")       # back-dated
    assert revaluations(ledger) == [("2026-02-01", Decimal("20000"), "Estimator"), ("2026-03-01", Decimal("40000"), "Estimator")]
    service.set_value(["personal"], "house", "530000", "Estimator", ACTOR, as_of="2026-02-01")       # a corrected reading
    assert revaluations(ledger) == [("2026-02-01", Decimal("30000"), "Estimator"), ("2026-03-01", Decimal("30000"), "Estimator")]
    assert balance(ledger) == "560000.00"
    db = sqlite3.connect(ledger)
    assert db.execute("SELECT count(*) FROM entries WHERE kind = 'revaluation' AND status = 'void'").fetchone()[0] == 3


def test_a_large_change_waits_for_the_owner(service, ledger):
    service.set_value(["personal"], "house", "540000", "Estimator", ACTOR, as_of="2026-02-01")
    result = service.set_value(["personal"], "house", "800000", "Estimator", ACTOR, as_of="2026-03-01")
    assert result["status"] == "waiting_for_owner" and result["change_percent"] == "48.1"
    assert balance(ledger) == "540000.00" and len(revaluations(ledger)) == 1                # not yet
    db = sqlite3.connect(ledger)
    qid, kind, payload = db.execute("SELECT id, kind, payload FROM questions WHERE status = 'open'").fetchone()
    assert kind == "property_value" and json.loads(payload)["valuation"]["previous"]["value"] == "540000.00"
    service.set_value(["personal"], "house", "820000", "Estimator", ACTOR, as_of="2026-03-01")      # replaces it (and its question)
    assert db.execute("SELECT status FROM questions WHERE id = ?", (qid,)).fetchone()[0] == "dismissed"
    qid = db.execute("SELECT id FROM questions WHERE status = 'open'").fetchone()[0]
    with pytest.raises(Exception):
        service.answer(qid, {"action": "maybe"})
    service.answer(qid, {"action": "accept"}, actor="owner")
    assert balance(ledger) == "820000.00" and revaluations(ledger)[-1] == ("2026-03-01", Decimal("280000"), "Estimator")
    service.set_value(["personal"], "house", "300000", "Lowballer", ACTOR, as_of="2026-03-15")
    qid = db.execute("SELECT id FROM questions WHERE status = 'open'").fetchone()[0]
    service.answer(qid, {"action": "reject"})
    assert balance(ledger) == "820000.00"
    assert [r[0] for r in db.execute("SELECT status FROM account_valuations ORDER BY as_of")] == ["active", "active", "rejected"]


@pytest.mark.parametrize("change, message", [
    (dict(account_id="chk"), "No property account"),
    (dict(allowed=["acme"]), "No property account"),
    (dict(value="-5"), "more than 0"),
    (dict(value="1.234"), "two decimals"),
    (dict(value="lots"), "number"),
    (dict(low="600000"), "within its range"),
    (dict(as_of="2026-04-01"), "future"),
    (dict(as_of="2025-01-01"), "holds nothing"),
    (dict(as_of="2026-02-30"), "real day"),
    (dict(url="ftp://x"), "link must be"),
    (dict(source=""), "source"),
    (dict(method="guess"), "method"),
    (dict(evidence_image="bm90IGFuIGltYWdl"), "PNG, JPEG"),
])
def test_values_are_checked(service, change, message):
    args = dict(allowed=["personal"], account_id="house", value="550000", source="Estimator", as_of="2026-02-01", method="estimate")
    args.update(change)
    with pytest.raises(ValueError, match=message):
        service.set_value(args.pop("allowed"), args.pop("account_id"), args.pop("value"), args.pop("source"), ACTOR, **args)


def test_a_filed_year_keeps_its_values(service, ledger):
    db = sqlite3.connect(ledger)
    db.execute("INSERT INTO periods VALUES ('personal', '2025-12-31', 'filed')")
    db.commit()
    with pytest.raises(PropertyError, match="filed year"):
        service.set_value(["personal"], "house", "520000", "Estimator", ACTOR, as_of="2025-12-31")


def test_the_owner_sets_a_value_on_the_account_page(tmp_path, ledger):
    from fastapi.testclient import TestClient
    from finsoft.api import create_app
    from finsoft.security.secrets import memory_secrets
    app = create_app(tmp_path, ledger_path=ledger, ingestion_database=tmp_path / "i.sqlite", run_worker=False, secrets=memory_secrets())
    client = TestClient(app, client=("127.0.0.1", 50000))
    headers = {"X-Finsoft-Token": client.get("/api/v1/session").json()["token"], "Origin": "http://testserver"}
    url = "/api/v1/books/personal/accounts/house/value"
    assert client.post(url, json={"value": "650000"}).status_code == 403                    # the app's token is required
    done = client.post(url, json={"value": "650000", "as_of": "2026-03-01"}, headers=headers)
    assert done.status_code == 200 and done.json()["status"] == "applied"                   # 30% up: the owner's own value is not held
    snap = client.get("/api/v1/books/personal/accounts/house/snapshot").json()
    assert snap["value"] == "650000.00"
    assert revaluations(ledger) == [("2026-03-01", Decimal("150000"), "Owner")]
    assert client.post(url, json={"value": "-1"}, headers=headers).status_code == 422
    assert client.post("/api/v1/books/personal/accounts/chk/value", json={"value": "10"}, headers=headers).status_code == 422
    db = sqlite3.connect(ledger)
    assert db.execute("SELECT origin FROM account_valuations").fetchone()[0] == "manual"
    assert db.execute("SELECT actor FROM audit_log WHERE action = 'valuation'").fetchone()[0] == "owner"
