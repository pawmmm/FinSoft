"""Banks and cards through Plaid, against a fake Plaid (no network): connecting, mapping, syncing with
cursors, matching the books, transfers between connected accounts, rules from history and answers,
pending/removed/changed transactions, opening balances of new accounts, and the HTTP routes."""

import json
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from fastapi.testclient import TestClient

from finsoft.api import create_app
from finsoft.feeds.plaid.client import KEYS, SERVICE, token_name
from finsoft.feeds.plaid.feed import BankFeed, fits, keys_of, norm, shares
from finsoft.ledger.store import Payees
from finsoft.security.secrets import memory_secrets
from ledger_fixture import make_ledger

LOCAL = ("127.0.0.1", 50000)
CLOCK = lambda: datetime(2026, 4, 5, 12, tzinfo=timezone.utc)
KEYS_JSON = json.dumps({"client_id": "client12345", "secret": "secret12345", "environment": "sandbox"})


def tx(tid, account, day, amount, name, merchant=None, category="GENERAL_MERCHANDISE", detailed=None, pending=False, entity=None):
    return {"transaction_id": tid, "account_id": account, "date": day, "authorized_date": day, "amount": amount,
            "iso_currency_code": "USD", "name": name, "merchant_name": merchant, "merchant_entity_id": entity, "pending": pending,
            "pending_transaction_id": None, "original_description": name.upper(),
            "personal_finance_category": {"primary": category, "detailed": detailed or category + "_OTHER"}}


def account(aid, name, type_, subtype, current, mask="0000"):
    return {"account_id": aid, "name": name, "official_name": None, "mask": mask, "type": type_, "subtype": subtype,
            "balances": {"current": current, "available": None, "limit": None, "iso_currency_code": "USD"}}


class FakePlaid:
    """Plaid's endpoints as FinSoft uses them; ``pages`` are the /transactions/sync pages still to serve."""

    def __init__(self):
        self.accounts = [account("p-chk", "Plaid Checking", "depository", "checking", 1000),
                         account("p-visa", "Visa Signature", "credit", "credit card", 420.5, "4242"),
                         account("p-sav", "High Yield Savings", "depository", "savings", 1500, "9999"),
                         account("p-biz", "Business Checking", "depository", "checking", 5000, "4343")]
        self.pages, self.calls, self.fail = [], [], {}
        self.item = ("item-1", "access-sandbox-secret")
        self.loan_accounts, self.liabilities = [], {}
        self.inv_accounts, self.inv_holdings, self.securities, self.inv_txs = [], [], [], []
        self.item_status = {}                          # /item/get "status": when Plaid last fetched from the institution

    def __call__(self, url, body):
        path = url.split(".plaid.com", 1)[1]
        self.calls.append((path, {k: v for k, v in body.items() if k not in ("client_id", "secret")}))
        assert body["client_id"] == "client12345" and body["secret"] == "secret12345" and url.startswith("https://sandbox.plaid.com")
        if path in self.fail:
            return 400, {"error_code": self.fail.pop(path), "error_message": "no", "error_type": "ITEM_ERROR"}
        if path == "/link/token/create":
            return 200, {"link_token": "link-sandbox-abc"}
        if path == "/item/public_token/exchange":
            return 200, {"item_id": self.item[0], "access_token": self.item[1]}
        if path == "/investments/holdings/get":
            assert body["access_token"] == "access-sandbox-inv"
            return 200, {"accounts": self.inv_accounts, "holdings": self.inv_holdings, "securities": self.securities, "item": {}}
        if path == "/investments/transactions/get":
            assert body["access_token"] == "access-sandbox-inv"
            txs = [t for t in self.inv_txs if body["start_date"] <= t["date"] <= body["end_date"]]
            off, n = body["options"]["offset"], body["options"]["count"]
            return 200, {"accounts": self.inv_accounts, "investment_transactions": txs[off:off + n], "securities": self.securities,
                         "total_investment_transactions": len(txs)}
        if path == "/liabilities/get":
            assert body["access_token"] == "access-sandbox-loan"
            return 200, {"accounts": self.loan_accounts, "liabilities": self.liabilities, "item": {"institution_id": "ins_9"}}
        if path == "/accounts/get":
            return 200, {"accounts": self.accounts, "item": {"institution_id": "ins_1"}}
        if path == "/item/get":
            return 200, {"item": {"item_id": self.item[0], "error": None}, "status": self.item_status}
        if path == "/item/remove":
            return 200, {}
        if path == "/transactions/sync":
            assert body["access_token"] == "access-sandbox-secret"
            if not self.pages:
                return 200, {"added": [], "modified": [], "removed": [], "next_cursor": body.get("cursor") or "c0", "has_more": False,
                             "transactions_update_status": "HISTORICAL_UPDATE_COMPLETE", "accounts": []}
            page = self.pages.pop(0)
            if page == "mutation":
                return 400, {"error_code": "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION", "error_message": "again"}
            return 200, {"added": [], "modified": [], "removed": [], "accounts": [], "has_more": False,
                         "transactions_update_status": "HISTORICAL_UPDATE_COMPLETE", **page}
        raise AssertionError(path)


def rows(ledger, sql, *args):
    db = sqlite3.connect(ledger)
    db.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in db.execute(sql, args)]
    finally:
        db.close()


def status_of(ledger, tid):
    return rows(ledger, "SELECT status FROM bank_transactions WHERE id = ?", tid)[0]["status"]


def balanced(ledger):
    return not rows(ledger, """SELECT l.entry_id, a.entity_id, sum(CAST(l.amount AS REAL)) t FROM lines l JOIN accounts a ON a.id = l.account_id
                               JOIN entries e ON e.id = l.entry_id WHERE e.status = 'posted' GROUP BY 1, 2 HAVING abs(t) > 1e-9""")


def setup(tmp_path):
    ledger = make_ledger(tmp_path / "finsoft.sqlite")
    secrets = memory_secrets({(SERVICE, KEYS): KEYS_JSON})
    plaid = FakePlaid()
    feed = BankFeed(ledger, secrets.app, plaid, clock=CLOCK)
    return ledger, secrets, plaid, feed


def test_payee_keys_drop_store_numbers():
    assert norm("FUEL STATION 12345 #12") == "fuel station" and norm("Dd *DELIVERY Sampleplace") == "dd delivery sampleplace"
    assert keys_of({"merchant_entity_id": "m1", "merchant_name": "Market", "name": "MARKET 123"}) == ["merchant:m1", "name:market"]


def test_connect_map_sync_and_classify(tmp_path):
    ledger, secrets, plaid, feed = setup(tmp_path)
    status = feed.add_item("public-sandbox-123", {"institution_id": "ins_1", "name": "Test Bank"})
    assert secrets.app.get(SERVICE, token_name("item-1")) == "access-sandbox-secret"
    accounts = {a["id"]: a for a in status["items"][0]["accounts"]}
    assert accounts["p-chk"]["suggestion"] == "chk" and accounts["p-visa"]["suggestion"] == "visa"
    assert "access-sandbox-secret" not in json.dumps(status)

    plaid.pages = [
        {"added": [tx("t-seen", "p-chk", "2026-03-10", 250.25, "Kraken", category="TRANSFER_OUT"),        # the books have it (03-11)
                   tx("t-old", "p-chk", "2026-02-01", 9.99, "Old thing"),                                  # before the feed start
                   tx("t-market", "p-chk", "2026-04-01", 45.10, "MARKET 0042", "Market"),                 # history: groceries
                   tx("t-out", "p-chk", "2026-04-02", 500, "Transfer to savings", category="TRANSFER_OUT", detailed="TRANSFER_OUT_SAVINGS")],
         "next_cursor": "c1", "has_more": True},
        "mutation",                                                                                          # restart from the first cursor
        {"added": [tx("t-seen", "p-chk", "2026-03-10", 250.25, "Kraken", category="TRANSFER_OUT"),
                   tx("t-old", "p-chk", "2026-02-01", 9.99, "Old thing"),
                   tx("t-market", "p-chk", "2026-04-01", 45.10, "MARKET 0042", "Market"),
                   tx("t-out", "p-chk", "2026-04-02", 500, "Transfer to savings", category="TRANSFER_OUT", detailed="TRANSFER_OUT_SAVINGS"),
                   tx("t-late", "p-chk", "2026-03-05", 19.99, "LATE CHARGE CO", "Late Charge Co")],     # just before the start
         "next_cursor": "c1", "has_more": True},
        {"added": [tx("t-in", "p-sav", "2026-04-03", -500, "Transfer from checking", category="TRANSFER_IN"),
                   tx("t-pay", "p-chk", "2026-04-03", 300, "Payment to Visa", category="LOAN_PAYMENTS",
                      detailed="LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"),
                   tx("t-cafe", "p-visa", "2026-04-02", 80, "NEW CAFE 1", "New Cafe", "FOOD_AND_DRINK", "FOOD_AND_DRINK_COFFEE", entity="m-cafe"),
                   tx("t-cafe2", "p-visa", "2026-04-03", 12, "NEW CAFE 1", "New Cafe", "FOOD_AND_DRINK", "FOOD_AND_DRINK_COFFEE", entity="m-cafe"),
                   tx("t-pend", "p-visa", "2026-04-04", 20, "PENDING THING", pending=True)],
         "next_cursor": "c2", "has_more": False}]
    out = feed.run()
    assert out["added"] == 10 and out["unmapped"] == 10                    # nothing posts before accounts are mapped
    assert rows(ledger, "SELECT cursor FROM bank_items")[0]["cursor"] == "c2"
    assert [c for c in plaid.calls if c[0] == "/transactions/sync"][2][1].get("cursor") is None   # restarted from the start

    feed.map_account("p-chk", "chk")
    feed.map_account("p-visa", "visa")
    feed.map_account("p-sav", new={"name": "Savings", "entity_id": "personal"})
    assert rows(ledger, "SELECT start FROM bank_accounts WHERE id = 'p-chk'")[0]["start"] == "2026-03-11"
    out = feed.classify()
    assert status_of(ledger, "t-seen") == "covered" and status_of(ledger, "t-old") == "before_start"
    assert status_of(ledger, "t-late") == "question"                     # missed by the books the feed continues
    assert status_of(ledger, "t-market") == "posted" and status_of(ledger, "t-pend") == "pending"
    assert status_of(ledger, "t-out") == "posted" and status_of(ledger, "t-in") == "posted"     # a transfer: both sides
    assert status_of(ledger, "t-pay") == "waiting"                                              # the card side is not here yet
    assert status_of(ledger, "t-cafe") == "question" and status_of(ledger, "t-cafe2") == "question"
    market = rows(ledger, "SELECT e.* FROM entries e JOIN bank_transactions b ON b.entry_id = e.id WHERE b.id = 't-market'")[0]
    assert market["origin"] == "feed:plaid" and market["payee"] == "Market" and market["external_id"] == "t-market"
    assert sorted((r["account_id"], r["amount"]) for r in rows(ledger, "SELECT * FROM lines WHERE entry_id = ?", market["id"])) == [
        ("chk", "-45.1"), ("groceries", "45.1")]
    links = rows(ledger, "SELECT DISTINCT e.link_id FROM entries e JOIN bank_transactions b ON b.entry_id = e.id WHERE b.id IN ('t-out', 't-in')")
    assert len(links) == 1 and links[0]["link_id"].startswith("bank:")
    opening = rows(ledger, "SELECT * FROM questions WHERE kind = 'bank_opening'")
    assert len(opening) == 1 and json.loads(opening[0]["payload"])["opening"]["amount"] == "1000"   # 1500 less the 500 synced

    # the card side of the payment arrives; the cafe answer becomes a rule that settles its twin
    plaid.pages = [{"added": [tx("t-pay-card", "p-visa", "2026-04-04", -300, "Payment Thank You", category="LOAN_PAYMENTS",
                                 detailed="LOAN_PAYMENTS_CREDIT_CARD_PAYMENT")], "next_cursor": "c3"}]
    feed.run()
    assert status_of(ledger, "t-pay") == "posted" and status_of(ledger, "t-pay-card") == "posted"
    cafe = rows(ledger, "SELECT question_id FROM bank_transactions WHERE id = 't-cafe'")[0]["question_id"]
    result = feed.answer(cafe, {"action": "payment", "new_category": "Dining", "always": True})
    assert result["status"] == "answered" and result["settled"] == 1
    assert status_of(ledger, "t-cafe2") == "posted"
    assert rows(ledger, "SELECT status FROM questions WHERE id = (SELECT question_id FROM bank_transactions WHERE id = 't-cafe2')")[0]["status"] == "answered"
    key = json.loads(rows(ledger, "SELECT params FROM rules WHERE kind = 'bank_payee'")[0]["params"])["key"]   # the payee's rule
    assert key == "payee:" + rows(ledger, "SELECT payee_id FROM payee_aliases WHERE kind = 'merchant' AND pattern = 'm-cafe'")[0]["payee_id"]

    feed.answer(opening[0]["id"], {"action": "opening"})
    sav = next(a for i in feed.status()["items"] for a in i["accounts"] if a["id"] == "p-sav")
    assert sav["ledger_balance"] == "1500" and sav["difference"] == "0"

    # removed and changed by the institution
    plaid.pages = [{"removed": [{"transaction_id": "t-market", "account_id": "p-chk"}],
                    "modified": [tx("t-pend", "p-visa", "2026-04-05", 20, "PENDING THING", pending=False)], "next_cursor": "c4"}]
    feed.run()
    assert status_of(ledger, "t-market") == "removed"
    assert rows(ledger, "SELECT status FROM entries WHERE external_id = 't-market'")[0]["status"] == "void"
    assert status_of(ledger, "t-pend") == "question"                    # posted now: an unknown payee is asked
    assert balanced(ledger)
    assert not rows(ledger, "SELECT * FROM audit_log WHERE detail LIKE '%access-sandbox%' OR detail LIKE '%secret12345%'")


def test_login_required_marks_the_institution(tmp_path):
    ledger, secrets, plaid, feed = setup(tmp_path)
    feed.add_item("public-sandbox-123", {"name": "Test Bank"})
    plaid.fail["/transactions/sync"] = "ITEM_LOGIN_REQUIRED"
    assert feed.run()["failed"] == 1
    item = feed.status()["items"][0]
    assert item["status"] == "login_required" and "ITEM_LOGIN_REQUIRED" in item["error"]
    assert feed.link_token("item-1")["link_token"] == "link-sandbox-abc"
    assert plaid.calls[-1][1]["access_token"] == "access-sandbox-secret" and "products" not in plaid.calls[-1][1]   # update mode
    assert feed.remove_item("item-1")["status"] == "removed" and secrets.app.get(SERVICE, token_name("item-1")) == ""


def test_sync_records_when_plaid_last_fetched_from_the_bank(tmp_path):
    ledger, secrets, plaid, feed = setup(tmp_path)
    feed.add_item("public-sandbox-123", {"name": "Test Bank"})
    plaid.pages = [{"added": [tx("t-a", "p-chk", "2026-04-01", 5, "A"), tx("t-b", "p-chk", "2026-04-03", 6, "B"),
                              tx("t-c", "p-visa", "2026-04-02", 7, "C")], "next_cursor": "c1"}]
    plaid.item_status = {"transactions": {"last_successful_update": "2026-04-04T03:06:02Z", "last_failed_update": None}}
    feed.run()
    item = feed.status()["items"][0]
    assert item["bank_updated_at"] == "2026-04-04T03:06:02Z" and item["last_sync_at"]
    newest = {a["id"]: a["newest"] for a in item["accounts"]}
    assert newest["p-chk"] == "2026-04-03" and newest["p-visa"] == "2026-04-02" and newest["p-sav"] is None

    # removed transactions do not count; a failed status call keeps the last known time and does not fail the sync
    plaid.pages = [{"removed": [{"transaction_id": "t-b", "account_id": "p-chk"}], "next_cursor": "c2"}]
    plaid.fail["/item/get"] = "INTERNAL_SERVER_ERROR"
    out = feed.run()
    assert not out.get("failed")
    item = feed.status()["items"][0]
    assert item["status"] == "ok" and item["bank_updated_at"] == "2026-04-04T03:06:02Z" and item["bank_failed_at"] is None
    assert next(a for a in item["accounts"] if a["id"] == "p-chk")["newest"] == "2026-04-01"

    # Plaid's own attempt at the bank failing later than its last fetch is recorded (the sync itself is fine: it
    # receives what Plaid has), and kept when Plaid's status cannot be read
    plaid.item_status = {"transactions": {"last_successful_update": "2026-04-04T03:06:02Z", "last_failed_update": "2026-04-05T09:00:00Z"}}
    assert not feed.run().get("failed")
    item = feed.status()["items"][0]
    assert item["status"] == "ok" and (item["bank_updated_at"], item["bank_failed_at"]) == ("2026-04-04T03:06:02Z", "2026-04-05T09:00:00Z")
    plaid.fail["/item/get"] = "INTERNAL_SERVER_ERROR"
    feed.run()
    assert feed.status()["items"][0]["bank_failed_at"] == "2026-04-05T09:00:00Z"


def test_not_configured_does_nothing(tmp_path):
    ledger = make_ledger(tmp_path / "finsoft.sqlite")
    assert BankFeed(ledger, memory_secrets().app).run() == {"skipped": "Plaid is not set up"}


def test_banks_over_http(tmp_path):
    ledger = make_ledger(tmp_path / "finsoft.sqlite")
    plaid = FakePlaid()
    app = create_app(tmp_path, ledger_path=ledger, ingestion_database=tmp_path / "sync.sqlite", run_worker=False,
                     secrets=memory_secrets(), plaid_transport=plaid)
    client = TestClient(app, client=LOCAL)
    headers = {"X-Finsoft-Token": client.get("/api/v1/session").json()["token"], "Origin": "http://testserver"}
    csp = client.get("/api/v1/banks").headers["Content-Security-Policy"]
    assert "script-src 'self' https://cdn.plaid.com" in csp and "frame-src https://cdn.plaid.com" in csp
    assert client.get("/api/v1/banks").json() == {"configured": False, "environment": None, "items": []}
    assert client.post("/api/v1/banks/link-token", json={}, headers=headers).status_code == 422
    assert client.put("/api/v1/banks/keys", json={"client_id": "client12345", "secret": "secret12345", "environment": "sandbox"}).status_code == 403
    assert client.put("/api/v1/banks/keys", json={"client_id": "bad id", "secret": "secret12345", "environment": "sandbox"},
                      headers=headers).status_code == 422
    assert client.put("/api/v1/banks/keys", json={"client_id": "client12345", "secret": "secret12345", "environment": "sandbox"},
                      headers=headers).json()["configured"]
    assert client.post("/api/v1/banks/link-token", json={}, headers=headers).json()["link_token"] == "link-sandbox-abc"
    assert plaid.calls[-1][1]["user"] == {"client_user_id": "finsoft-owner"}
    today = datetime.now(timezone.utc).date().isoformat()
    plaid.pages = [{"added": [tx("t-new", "p-chk", today, 33.3, "STRANGE SHOP", "Strange Shop")], "next_cursor": "c1"}]
    status = client.post("/api/v1/banks/items", json={"public_token": "public-sandbox-123", "institution": {"name": "Test Bank"}},
                         headers=headers).json()
    assert status["items"][0]["institution"] == "Test Bank"
    body = client.get("/api/v1/banks").text
    assert "access-sandbox-secret" not in body and "secret12345" not in body
    assert client.put("/api/v1/banks/accounts/p-chk", json={"account_id": "chk"}, headers=headers).status_code == 200
    q = next(q for q in client.get("/api/v1/questions").json()["questions"] if q["kind"] == "bank_outflow")
    assert q["network"] == "bank" and q["bank"]["merchant"] == "Strange Shop" and q["options"] == ["payment", "my_account", "ignore"]
    accounts = client.get("/api/v1/questions/choices", params={"entity_id": "personal", "kind": "bank"}).json()["accounts"]
    assert any(a["id"] == "visa" for a in accounts)
    done = client.post(f"/api/v1/questions/{q['id']}/answer", json={"action": "payment", "category_id": "groceries"}, headers=headers).json()
    assert done["status"] == "answered" and done["entry_id"]
    assert client.post("/api/v1/banks/items/item-1/remove", headers=headers).json()["status"] == "removed"


def test_transfers_learned_from_the_books_depend_on_the_side(tmp_path):
    from finsoft.ledger import store
    from finsoft.ledger.store import Entry, Ledger, Line
    ledger, secrets, plaid, feed = setup(tmp_path)
    db = store.connect(ledger)
    post = Ledger(db, "fixture").post
    for n, day in enumerate(("2026-03-01", "2026-03-15")):         # checking → brokerage through the in-transit account
        post(Entry(day, "transfer", "seed:test", [Line("chk", "-100", "USD", "-100"), Line("transit", "100")],
                   payee="Brokerage Xfer", link_id=f"x{n}", external_id=f"a{n}"))
        post(Entry(day, "transfer", "seed:test", [Line("brk", "100", "USD", "100"), Line("transit", "-100")],
                   payee="Brokerage Xfer", link_id=f"x{n}", external_id=f"b{n}"))
    db.commit()
    db.close()
    feed.add_item("public-sandbox-123", {"name": "Test Bank"})
    feed.map_account("p-chk", "chk")
    plaid.pages = [{"added": [tx("t-x", "p-chk", "2026-04-01", 100, "BROKERAGE XFER 77", category="TRANSFER_OUT")], "next_cursor": "c1"}]
    feed.run()
    assert status_of(ledger, "t-x") == "posted"
    entry = rows(ledger, "SELECT entry_id FROM bank_transactions WHERE id = 't-x'")[0]["entry_id"]
    assert sorted((r["account_id"], r["amount"]) for r in rows(ledger, "SELECT * FROM lines WHERE entry_id = ?", entry)) == [
        ("brk", "100"), ("chk", "-100")]
    assert balanced(ledger)


def connected(tmp_path, *mapping):
    ledger, secrets, plaid, feed = setup(tmp_path)
    feed.add_item("public-sandbox-123", {"name": "Test Bank"})
    for bank_account, account in mapping:
        feed.map_account(bank_account, account)
    return ledger, plaid, feed


def test_ignored_accounts_are_not_part_of_the_books(tmp_path):
    ledger, plaid, feed = connected(tmp_path, ("p-chk", "chk"))
    plaid.pages = [{"added": [tx("t-biz", "p-sav", "2026-04-01", 10, "BUSINESS THING"),
                              tx("t-biz2", "p-sav", "2026-04-02", 5, "OTHER BUSINESS")], "next_cursor": "c1"}]
    feed.run()
    assert status_of(ledger, "t-biz") == "unmapped"
    feed.map_account("p-sav", ignored=True)
    feed.classify()
    assert status_of(ledger, "t-biz") == "ignored" and status_of(ledger, "t-biz2") == "ignored"
    sav = next(a for a in feed.status()["items"][0]["accounts"] if a["id"] == "p-sav")
    assert sav["ignored"] == 1
    feed.map_account("p-sav", ignored=False)
    feed.classify()
    assert status_of(ledger, "t-biz") == "unmapped"


def test_splits_generic_wording_and_cash(tmp_path):
    ledger, plaid, feed = connected(tmp_path, ("p-chk", "chk"))
    plaid.pages = [{"added": [tx("t-split", "p-chk", "2026-04-01", 100, "WAREHOUSE CLUB 1234", "Warehouse Club"),
                              tx("t-check", "p-chk", "2026-04-02", 50, "CHECK"),
                              tx("t-atm", "p-chk", "2026-04-04", 60, "ATM WITHDRAWAL 0042", category="TRANSFER_OUT",
                                 detailed="TRANSFER_OUT_WITHDRAWAL")], "next_cursor": "c1"}]
    feed.run()
    assert status_of(ledger, "t-atm") == "question"            # cash, not a transfer waiting for a connected account
    q = lambda tid: rows(ledger, "SELECT question_id FROM bank_transactions WHERE id = ?", tid)[0]["question_id"]
    payload = json.loads(rows(ledger, "SELECT payload FROM questions WHERE id = ?", q("t-check"))[0]["payload"])
    assert payload["bank"]["can_always"] is False and payload["bank"]["description"] == "CHECK"
    bad = {"action": "payment", "splits": [{"category_id": "groceries", "amount": "70"}, {"category_id": "fuel", "amount": "20"}]}
    try:
        feed.answer(q("t-split"), bad)
        raise AssertionError("splits must add up")
    except ValueError as error:
        assert "add up to 90" in str(error)
    done = feed.answer(q("t-split"), {"action": "payment", "memo": "weekly shop", "always": True, "splits": [
        {"category_id": "groceries", "amount": "70", "memo": "food"}, {"category_id": "fuel", "amount": "20"},
        {"account_id": "brk", "amount": "10", "memo": "cash back"}]})
    lines = sorted((r["account_id"], r["amount"], r["memo"]) for r in rows(ledger, "SELECT * FROM lines WHERE entry_id = ?", done["entry_id"]))
    assert lines == [("brk", "10", "cash back"), ("chk", "-100", None), ("fuel", "20", None), ("groceries", "70", "food")]
    assert rows(ledger, "SELECT memo FROM entries WHERE id = ?", done["entry_id"])[0]["memo"] == "weekly shop"
    assert not rows(ledger, "SELECT * FROM rules WHERE kind = 'bank_payee'")          # a split is never a rule
    feed.answer(q("t-check"), {"action": "payment", "category_id": "groceries", "always": True})
    assert not rows(ledger, "SELECT * FROM rules WHERE kind = 'bank_payee'")          # "CHECK" is no payee
    assert balanced(ledger)


def test_transfers_across_banks_pair_and_answers_are_not_counted_twice(tmp_path):
    ledger, plaid, feed = connected(tmp_path, ("p-chk", "chk"))
    # a card payment answered while only checking was connected: posted straight to the card
    plaid.pages = [{"added": [tx("t-pay", "p-chk", "2026-03-20", 300, "CARD CO ONLINE PMT", category="LOAN_PAYMENTS",
                                 detailed="LOAN_PAYMENTS_CREDIT_CARD_PAYMENT")], "next_cursor": "c1"}]
    feed.run()
    qid = rows(ledger, "SELECT question_id FROM bank_transactions WHERE id = 't-pay'")[0]["question_id"]
    feed.answer(qid, {"action": "my_account", "account_id": "visa"})
    # the card is connected later (another institution in real life): its side of that payment is already in the books
    feed.map_account("p-visa", "visa")
    feed.map_account("p-sav", new={"name": "Savings", "entity_id": "personal"})
    plaid.pages = [{"added": [tx("t-pay-card", "p-visa", "2026-03-21", -300, "PAYMENT THANK YOU", category="LOAN_PAYMENTS",
                                 detailed="LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"),
                              tx("t-out", "p-chk", "2026-04-01", 250, "ONLINE TRANSFER TO SAV", category="TRANSFER_OUT"),
                              tx("t-in", "p-sav", "2026-04-02", -250, "TRANSFER FROM OTHER BANK", category="TRANSFER_IN")], "next_cursor": "c2"}]
    feed.run()
    assert status_of(ledger, "t-pay-card") == "covered"
    assert status_of(ledger, "t-out") == "posted" and status_of(ledger, "t-in") == "posted"
    visa = rows(ledger, "SELECT sum(CAST(l.amount AS REAL)) s FROM lines l JOIN entries e ON e.id = l.entry_id WHERE l.account_id = 'visa' "
                        "AND e.status = 'posted' AND e.occurred_on >= '2026-03-01'")[0]["s"]
    assert visa == 300                                         # the payment once, not twice
    assert balanced(ledger)


def test_money_between_two_companies_is_not_paired(tmp_path):
    """Two companies keep separate books: their bank accounts' opposite amounts are not a transfer (no due from /
    due to); each side is asked in its own book, and an answer cannot name the other company's account."""
    ledger, plaid, feed = connected(tmp_path)
    feed.map_account("p-biz", new={"name": "Acme checking", "entity_id": "acme"})
    feed.map_account("p-sav", new={"name": "Nobody checking", "entity_id": "nobody"})
    plaid.pages = [{"added": [tx("t-out", "p-biz", "2026-03-25", 250, "ONLINE TRANSFER TO NOBODY", category="TRANSFER_OUT"),
                              tx("t-in", "p-sav", "2026-03-26", -250, "TRANSFER FROM ACME", category="TRANSFER_IN")],
                    "next_cursor": "c1"}]
    feed.run()
    assert status_of(ledger, "t-out") == "question" and status_of(ledger, "t-in") == "question"
    names = {r["id"]: r["entity_id"] for r in rows(ledger, "SELECT id, entity_id FROM accounts")}
    nobody = next(a for a, e in names.items() if e == "nobody" and a not in ("open_n",)
                  and rows(ledger, "SELECT 1 FROM bank_accounts WHERE account_id = ?", a))
    qid = rows(ledger, "SELECT question_id FROM bank_transactions WHERE id = 't-out'")[0]["question_id"]
    with pytest.raises(ValueError, match="another company"):
        feed.answer(qid, {"action": "my_account", "account_id": nobody})
    feed.answer(qid, {"action": "payment", "new_category": "Client services"})
    assert status_of(ledger, "t-out") == "posted" and status_of(ledger, "t-in") == "question"
    assert not rows(ledger, "SELECT 1 FROM accounts WHERE subtype IN ('due_from', 'due_to')")
    assert balanced(ledger)


def test_match_rules_list_remove_and_learning_switch(tmp_path):
    ledger, plaid, feed = connected(tmp_path, ("p-chk", "chk"))
    plaid.pages = [{"added": [tx("t-a", "p-chk", "2026-04-01", 9, "NEW PLACE", "New Place", entity="m-np")], "next_cursor": "c1"}]
    feed.run()
    qid = rows(ledger, "SELECT question_id FROM bank_transactions WHERE id = 't-a'")[0]["question_id"]
    feed.answer(qid, {"action": "payment", "category_id": "fuel", "always": True})
    out = feed.rules()
    rule = next(r for r in out["rules"] if r["kind"] == "bank_payee")
    assert rule["target"] == "Auto:Fuel" and rule["match"] == "Payee New Place" and rule["removable"]
    assert any(l["payee"] == "market" and l["target"] == "Groceries" and l["automatic"] for l in out["learned"])
    assert feed.set_learning(False) == {"learn_from_history": False}
    assert not any(l["automatic"] for l in feed.rules()["learned"])
    feed.remove_rule(rule["id"])
    assert not rows(ledger, "SELECT * FROM rules WHERE kind = 'bank_payee'")
    assert rows(ledger, "SELECT action FROM audit_log WHERE subject = ?", rule["id"])[0]["action"] == "rule_remove"
    company = next(r for r in feed.rules()["rules"] if not r["removable"]) if any(not r["removable"] for r in feed.rules()["rules"]) else None
    if company:
        try:
            feed.remove_rule(company["id"])
            raise AssertionError("setup rules stay")
        except ValueError:
            pass



def test_learned_payees_can_be_turned_off_retargeted_and_reset(tmp_path):
    """The owner edits what the books' history teaches (Rules page): off stops it, a category replaces the history's,
    suggestion asks instead of filing; reset goes back to the history. Each edit is logged."""
    ledger, plaid, feed = connected(tmp_path, ("p-chk", "chk"))
    learned = lambda: {l["payee"]: l for l in feed.rules()["learned"]}
    assert learned()["market"]["automatic"] and learned()["market"]["target"] == "Groceries"
    feed.edit_learned("Market", mode="off")
    assert learned()["market"]["removed"] and not learned()["market"]["automatic"]
    plaid.pages = [{"added": [tx("t-m1", "p-chk", "2026-04-03", 30, "MARKET 0077", "Market")], "next_cursor": "c1"}]
    feed.run()
    assert status_of(ledger, "t-m1") == "question"                                    # off: asked, nothing suggested
    question = rows(ledger, "SELECT q.payload FROM questions q JOIN bank_transactions b ON b.question_id = q.id WHERE b.id = 't-m1'")[0]
    assert "Groceries" not in question["payload"]
    feed.edit_learned("market", mode="auto", target_id="fuel")                         # file it automatically to Auto:Fuel
    feed.classify()                                                                    # (the Rules page's edit runs this)
    assert (learned()["market"]["target"], learned()["market"]["automatic"], learned()["market"]["edited"]) == ("Auto:Fuel", True, True)
    assert status_of(ledger, "t-m1") == "posted"                                       # the open question is settled by the edit
    lines = rows(ledger, "SELECT l.account_id FROM lines l JOIN entries e ON e.id = l.entry_id JOIN bank_transactions b ON b.entry_id = e.id "
                         "WHERE b.id = 't-m1'")
    assert {l["account_id"] for l in lines} == {"chk", "fuel"}
    feed.edit_learned("market", mode="suggest")
    plaid.pages = [{"added": [tx("t-m2", "p-chk", "2026-04-04", 12, "MARKET 0099", "Market")], "next_cursor": "c2"}]
    feed.run()
    assert status_of(ledger, "t-m2") == "question"                                     # a suggestion: asked
    feed.edit_learned("market", reset=True)
    assert learned()["market"]["target"] == "Groceries" and not learned()["market"]["edited"]
    assert [r["action"] for r in rows(ledger, "SELECT action FROM audit_log WHERE subject = 'market' ORDER BY id")] == ["learned_edit"] * 4
    with pytest.raises(ValueError):
        feed.edit_learned("market", mode="sometimes")


def test_account_rules_come_first_and_large_charges_are_asked(tmp_path):
    """An account rule files every charge and refund on an account to one category, ahead of payee rules and the
    books' history; card payments still pair. The exception: a charge above the owner's amount is always asked."""
    ledger, plaid, feed = connected(tmp_path, ("p-chk", "chk"), ("p-visa", "visa"))
    feed.set_account_rule("visa", "groceries", "auto")
    with pytest.raises(ValueError):
        feed.set_account_rule("visa", "chk")                                          # an account is no category
    plaid.pages = [{"added": [tx("t-shoe", "p-visa", "2026-04-01", 50, "SHOE STORE"),
                              tx("t-back", "p-visa", "2026-04-02", -10, "SHOE STORE"),                      # a refund
                              tx("t-paid", "p-visa", "2026-04-03", -200, "PAYMENT THANK YOU", category="LOAN_PAYMENTS",
                                 detailed="LOAN_PAYMENTS_CREDIT_CARD_PAYMENT")], "next_cursor": "c1"}]
    feed.run()
    assert status_of(ledger, "t-shoe") == "posted" and status_of(ledger, "t-back") == "posted"
    lines = rows(ledger, "SELECT l.account_id, l.amount FROM lines l JOIN bank_transactions b ON b.entry_id = l.entry_id "
                         "WHERE b.id IN ('t-shoe', 't-back') ORDER BY b.id, l.account_id")
    assert [(l["account_id"], l["amount"]) for l in lines] == [("groceries", "-10"), ("visa", "10"), ("groceries", "50"), ("visa", "-50")]
    assert status_of(ledger, "t-paid") != "posted" or rows(ledger, "SELECT count(*) n FROM lines l JOIN bank_transactions b ON "
                                                            "b.entry_id = l.entry_id WHERE b.id = 't-paid' AND l.account_id = 'groceries'")[0]["n"] == 0
    listed = feed.rules()
    assert [(r["account"], r["category"], r["mode"]) for r in listed["account_rules"]] == [("Visa", "Groceries", "auto")]
    assert all(r["kind"] != "bank_account" for r in listed["rules"])
    # the exception: above $40 a charge is asked, with the rule's category as the suggestion
    feed.set_review_above("40")
    plaid.pages = [{"added": [tx("t-big", "p-visa", "2026-04-05", 45, "SHOE STORE"),
                              tx("t-small", "p-visa", "2026-04-06", 30, "SHOE STORE")], "next_cursor": "c2"}]
    feed.run()
    assert status_of(ledger, "t-big") == "question" and status_of(ledger, "t-small") == "posted"
    assert feed.rules()["review_above"] == "40"
    with pytest.raises(ValueError):
        feed.set_review_above("-5")
    # suggestion: asked; setting the rule again replaces it; removing it is logged
    feed.set_account_rule("visa", "fuel", "suggest")
    plaid.pages = [{"added": [tx("t-sug", "p-visa", "2026-04-07", 12, "SHOE STORE")], "next_cursor": "c3"}]
    feed.run()
    assert status_of(ledger, "t-sug") == "question"
    rule = feed.rules()["account_rules"][0]
    assert (rule["category"], rule["mode"]) == ("Auto:Fuel", "suggest") and len(feed.rules()["account_rules"]) == 1
    feed.remove_rule(rule["id"])
    assert feed.rules()["account_rules"] == []
    assert [r["action"] for r in rows(ledger, "SELECT action FROM audit_log WHERE subject = ? ORDER BY id", rule["id"])] == \
        ["rule_set", "rule_set", "rule_remove"]


def test_rules_and_sources_belong_to_a_book(tmp_path):
    """Match rules, what the history teaches, the switch and the large-charge amount are per book; an institution's
    accounts not mapped yet or ignored show only in the book it was connected from."""
    ledger, plaid, feed = connected(tmp_path, ("p-chk", "chk"))
    feed.set_account_rule("chk", "groceries")
    personal, acme = feed.rules(book="personal"), feed.rules(book="acme")
    assert any(l["payee"] == "market" for l in personal["learned"]) and not acme["learned"]
    assert personal["account_rules"] and not acme["account_rules"]
    feed.set_review_above("100", book="personal")
    feed.set_learning(False, book="acme")
    assert feed.rules(book="personal")["review_above"] == "100" and feed.rules(book="acme")["review_above"] is None
    assert feed.rules(book="personal")["learn_from_history"] and not feed.rules(book="acme")["learn_from_history"]
    feed.edit_learned("target", mode="off", entity_id="personal")                     # a payee named like an edit's field
    assert feed.rules(book="acme")["learned"] == []
    feed.edit_learned("market", mode="off", entity_id="personal")
    assert next(l for l in feed.rules(book="personal")["learned"] if l["payee"] == "market")["removed"]
    # the institution was connected without a book: its book is the one its mapped account is in
    db = sqlite3.connect(ledger)
    with db:
        db.execute("UPDATE bank_items SET book_id = 'personal'")
    db.close()
    feed.map_account("p-sav", ignored=True)
    on_personal = [a["id"] for i in feed.status(book="personal")["items"] for a in i["accounts"]]
    assert "p-chk" in on_personal and "p-sav" in on_personal
    assert feed.status(book="acme")["items"] == []                                    # nothing of Acme's here

def post_entry(ledger, day, lines, payee=None, kind="payment", link=None, description=None):
    from finsoft.ledger import store
    from finsoft.ledger.store import Entry, Ledger, Line
    db = store.connect(ledger)
    try:
        with db:
            return Ledger(db, "test").post(Entry(day, kind, "manual", [Line(a, v, "USD", v, "cash") if fin else Line(a, v)
                                                                      for a, v, fin in lines], payee=payee, link_id=link,
                                                 description=description))
    finally:
        db.close()


def category(feed, name):
    db = feed._open()
    try:
        with db:
            return feed._account(db, "personal", "expense", "category", name)
    finally:
        db.close()


def test_interest_from_the_bank_is_filed_as_interest_not_as_the_banks_transfers(tmp_path):
    """Interest paid resolves to the institution, whose name the books also used for transfers. The institution's own
    interest is never a transfer: it is filed as the books filed that wording, also when they kept no payee for it."""
    ledger, secrets, plaid, feed = setup(tmp_path)
    feed.add_item("public-sandbox-123", {"name": "Test Bank"})
    feed.map_account("p-chk", "chk")
    db = feed._open()
    with db:
        interest = feed._account(db, "personal", "income", "category", "Interest income")
    db.close()
    for day in ("2026-02-05", "2026-03-05", "2026-03-06"):      # money moved to the brokerage, payee the bank's name
        post_entry(ledger, day, [("chk", "-500", True), ("brk", "500", True)], payee="Test Bank", kind="transfer")
    for day, amount in (("2026-02-28", "3.10"), ("2026-03-31", "3.25")):   # imported interest: no payee, the bank's wording
        post_entry(ledger, day, [("chk", amount, True), (interest, "-" + amount, False)], kind="deposit", description="Interest Paid")
    plaid.pages = [{"added": [tx("t-int", "p-chk", "2026-04-02", -3.40, "Interest Paid", category="INCOME",
                                 detailed="INCOME_INTEREST_EARNED")], "next_cursor": "c1"}]
    feed.run()
    assert status_of(ledger, "t-int") == "posted"
    got = rows(ledger, "SELECT l.account_id, l.amount FROM lines l JOIN entries e ON e.id = l.entry_id WHERE e.external_id = 't-int' "
                       "ORDER BY l.account_id")
    assert {(r["account_id"], r["amount"]) for r in got} == {("chk", "3.4"), (interest, "-3.4")}
    assert balanced(ledger)


def test_wording_without_a_payee_is_not_learned_for_other_counterparties(tmp_path):
    """Books with no payee teach only an institution's own fees and interest: any other wording is an unknown
    counterparty, always asked."""
    ledger, secrets, plaid, feed = setup(tmp_path)
    feed.add_item("public-sandbox-123", {"name": "Test Bank"})
    feed.map_account("p-chk", "chk")
    for day in ("2026-02-05", "2026-03-05", "2026-03-06"):
        post_entry(ledger, day, [("chk", "-12", True), ("groceries", "12", False)], description="OBSCURE LTD")
    plaid.pages = [{"added": [tx("t-v", "p-chk", "2026-04-02", 12, "OBSCURE LTD")], "next_cursor": "c1"}]
    feed.run()
    assert status_of(ledger, "t-v") == "question"


def test_a_split_in_the_books_covers_the_bank_amount(tmp_path):
    """The books record one bank withdrawal as several lines on the account (a split): the bank's single
    amount matches their total — also for a question already asked and for one kept as before the start."""
    ledger, secrets, plaid, feed = setup(tmp_path)
    feed.add_item("public-sandbox-123", {"name": "Test Bank"})
    tax = category(feed, "Property tax")
    post_entry(ledger, "2026-03-20", [("chk", "-100", True), ("chk", "-50.5", True), ("groceries", "100", False), (tax, "50.5", False)])
    plaid.pages = [{"added": [tx("t-split", "p-chk", "2026-03-21", 150.5, "LENDER PMT", category="LOAN_PAYMENTS",
                                 detailed="LOAN_PAYMENTS_OTHER_PAYMENT")], "next_cursor": "c1"}]
    feed.run()
    feed.map_account("p-chk", "chk")
    feed.classify()
    assert status_of(ledger, "t-split") == "covered"

    db = sqlite3.connect(ledger)                           # as an earlier version left it: asked, though the books have it
    with db:
        db.execute("UPDATE bank_transactions SET status = 'question', question_id = 'q-old', entry_id = NULL WHERE id = 't-split'")
        db.execute("INSERT INTO questions (id, kind, status, summary, payload, origin, external_id, created_at) "
                   "VALUES ('q-old', 'bank_outflow', 'open', 's', '{}', 'bank', 't-split', '2026-04-01')")
    db.close()
    feed.classify()
    assert status_of(ledger, "t-split") == "covered"
    assert rows(ledger, "SELECT status FROM questions WHERE id = 'q-old'")[0]["status"] == "dismissed"


def loan_data(paid_on, ytd_principal, ytd_interest, balance):
    return ([account("p-mort", "Home Loan", "loan", "mortgage", balance, "5555"),
             account("p-stud", "Student Loan", "loan", "student", 15000, "6666")],
            {"mortgage": [{"account_id": "p-mort", "interest_rate": {"percentage": 6.5, "type": "fixed"}, "escrow_balance": 1200,
                           "last_payment_date": paid_on, "last_payment_amount": 1500, "next_monthly_payment": 1500,
                           "next_payment_due_date": "2026-05-01", "ytd_principal_paid": ytd_principal, "ytd_interest_paid": ytd_interest,
                           "maturity_date": "2050-01-01"}],
             "student": [{"account_id": "p-stud", "interest_rate_percentage": 4.1, "last_payment_date": None, "last_payment_amount": None,
                          "minimum_payment_amount": 210, "ytd_principal_paid": 0, "ytd_interest_paid": 0}]})


def test_mortgage_through_liabilities(tmp_path):
    ledger, secrets, plaid, feed = setup(tmp_path)
    feed.add_item("public-sandbox-123", {"name": "Test Bank"})
    feed.map_account("p-chk", "chk")
    interest, tax = category(feed, "Mortgage interest"), category(feed, "Property tax")
    post_entry(ledger, "2026-03-02", [("chk", "-1500", True), ("mortgage", "400", True), (interest, "700", False), (tax, "400", False)],
               payee="Home Lender")                                                        # how the books split last month's payment

    feed.link_token(product="liabilities")
    body = plaid.calls[-1][1]
    assert body["products"] == ["liabilities"] and body["account_filters"] == {"loan": {"account_subtypes": ["mortgage", "student"]}}
    plaid.item = ("item-loan", "access-sandbox-loan")
    plaid.loan_accounts, plaid.liabilities = loan_data("2026-03-02", 800, 1400, 199000)
    status = feed.add_item("public-sandbox-456", {"name": "Home Lender"}, product="liabilities")
    loan_item = status["items"][0]
    assert loan_item["product"] == "liabilities"
    mort = {a["id"]: a for a in loan_item["accounts"]}["p-mort"]
    assert mort["suggestion"] == "mortgage" and mort["loan"]["rate"] == 6.5 and mort["loan"]["next_payment"] == 1500

    plaid.pages = [{"added": [tx("t-mort", "p-chk", "2026-04-02", 1500, "HOME LENDER PMT 0402", category="LOAN_PAYMENTS",
                                 detailed="LOAN_PAYMENTS_MORTGAGE_PAYMENT")], "next_cursor": "c1"}]
    feed.map_account("p-mort", "mortgage")
    feed.map_account("p-stud", new={"name": "Student loan", "entity_id": "personal"})
    out = feed.run()
    assert out["loans"] == 2 and out["waiting"] == 1                                       # the lender has not recorded it yet
    assert status_of(ledger, "t-mort") == "waiting"
    assert not [c for c in plaid.calls if c[0] == "/transactions/sync" and c[1]["access_token"] == "access-sandbox-loan"]
    assert not rows(ledger, "SELECT 1 FROM questions WHERE kind = 'bank_balance'")              # not while a payment is on its way
    opening = rows(ledger, "SELECT payload FROM questions WHERE kind = 'bank_opening'")
    assert len(opening) == 1 and json.loads(opening[0]["payload"])["opening"]["amount"] == "-15000"

    plaid.loan_accounts, plaid.liabilities = loan_data("2026-04-03", 1210, 2090, 198590)     # the lender recorded it
    feed.run()                                                                              # fully explained: posted, not asked
    assert status_of(ledger, "t-mort") == "posted"
    assert rows(ledger, "SELECT reason FROM bank_transactions WHERE id = 't-mort'")[0]["reason"] == "a loan payment split by the lender's figures"
    assert not rows(ledger, "SELECT 1 FROM questions WHERE external_id = 't-mort'")

    client = TestClient(create_app(tmp_path, ledger_path=ledger, ingestion_database=tmp_path / "sync.sqlite", run_worker=False,
                                   secrets=secrets, plaid_transport=plaid), client=LOCAL)
    headers = {"X-Finsoft-Token": client.get("/api/v1/session").json()["token"], "Origin": "http://testserver"}
    assert client.post("/api/v1/banks/link-token", json={"product": "liabilities"}, headers=headers).status_code == 200
    assert plaid.calls[-1][1]["products"] == ["liabilities"]
    assert client.post("/api/v1/banks/link-token", json={"product": "payroll"}, headers=headers).status_code == 422
    lines = rows(ledger, "SELECT l.account_id, l.amount FROM lines l JOIN entries e ON e.id = l.entry_id WHERE e.external_id = 't-mort'")
    assert sorted((l["account_id"], l["amount"]) for l in lines) == sorted([("chk", "-1500"), ("mortgage", "410"), (interest, "690"), (tax, "400")])
    assert balanced(ledger)

    feed.classify()                                                                         # books -199190, the lender 198590 owed
    q = rows(ledger, "SELECT id, payload FROM questions WHERE kind = 'bank_balance'")
    assert len(q) == 1 and json.loads(q[0]["payload"])["balance"] == {"books": "-199190", "lender": "-198590", "difference": "600",
                                                                      "day": json.loads(q[0]["payload"])["balance"]["day"], "category_id": interest}
    feed.answer(q[0]["id"], {"action": "adjust", "category_id": interest})
    mort = next(a for i in feed.status()["items"] for a in i["accounts"] if a["id"] == "p-mort")
    assert mort["difference"] == "0" and mort["ledger_balance"] == "-198590"
    feed.classify()
    assert len(rows(ledger, "SELECT 1 FROM questions WHERE kind = 'bank_balance'")) == 1  # asked once
    assert balanced(ledger)


@pytest.mark.parametrize("steps", [
    [("2026-03-02", 1210, 2090, 198590), ("2026-04-03", 1210, 2090, 198590)],      # the figures first, then the payment date
    [("2026-04-03", 800, 1400, 199000), ("2026-04-03", 1210, 2090, 198590)],       # the payment date first, then the figures
], ids=["figures-first", "date-first"])
def test_lender_updates_figures_and_date_separately(tmp_path, steps):
    """A lender that moves the balance and year-to-date figures and the last payment date in separate updates:
    the payment's principal and interest still come from the snapshots before and after the figures moved."""
    ledger, secrets, plaid, feed = setup(tmp_path)
    feed.add_item("public-sandbox-123", {"name": "Test Bank"})
    feed.map_account("p-chk", "chk")
    interest, tax = category(feed, "Mortgage interest"), category(feed, "Property tax")
    post_entry(ledger, "2026-03-02", [("chk", "-1500", True), ("mortgage", "400", True), (interest, "700", False), (tax, "400", False)],
               payee="Home Lender")
    plaid.item = ("item-loan", "access-sandbox-loan")
    plaid.loan_accounts, plaid.liabilities = loan_data("2026-03-02", 800, 1400, 199000)
    feed.add_item("public-sandbox-456", {"name": "Home Lender"}, product="liabilities")
    feed.map_account("p-mort", "mortgage")
    plaid.pages = [{"added": [tx("t-mort", "p-chk", "2026-04-02", 1500, "HOME LENDER PMT", category="LOAN_PAYMENTS",
                                 detailed="LOAN_PAYMENTS_MORTGAGE_PAYMENT")], "next_cursor": "c1"}]
    feed.run()
    assert status_of(ledger, "t-mort") == "waiting"
    plaid.loan_accounts, plaid.liabilities = loan_data(*steps[0])
    feed.run()
    assert status_of(ledger, "t-mort") == "waiting"                                     # half of the lender's update: not yet
    plaid.loan_accounts, plaid.liabilities = loan_data(*steps[1])
    feed.run()
    assert status_of(ledger, "t-mort") == "posted"
    lines = rows(ledger, "SELECT l.account_id, l.amount FROM lines l JOIN entries e ON e.id = l.entry_id WHERE e.external_id = 't-mort'")
    assert sorted((l["account_id"], l["amount"]) for l in lines) == sorted([("chk", "-1500"), ("mortgage", "410"), (interest, "690"), (tax, "400")])
    assert balanced(ledger)


def test_an_asked_loan_payment_is_asked_again_with_new_figures(tmp_path):
    """A loan payment asked with the lender's figures is asked again (not kept) when FinSoft now reads other figures for it."""
    ledger, secrets, plaid, feed = setup(tmp_path)
    feed.add_item("public-sandbox-123", {"name": "Test Bank"})
    feed.map_account("p-chk", "chk")
    interest, tax = category(feed, "Mortgage interest"), category(feed, "Property tax")
    post_entry(ledger, "2026-03-02", [("chk", "-1500", True), ("mortgage", "400", True), (interest, "700", False), (tax, "400", False)],
               payee="Home Lender")
    plaid.item = ("item-loan", "access-sandbox-loan")
    plaid.loan_accounts, plaid.liabilities = loan_data("2026-03-02", 800, 1400, 199000)
    feed.add_item("public-sandbox-456", {"name": "Home Lender"}, product="liabilities")
    feed.map_account("p-mort", "mortgage")
    plaid.pages = [{"added": [tx("t-mort", "p-chk", "2026-04-02", 1500, "HOME LENDER PMT", category="LOAN_PAYMENTS",
                                 detailed="LOAN_PAYMENTS_MORTGAGE_PAYMENT")], "next_cursor": "c1"}]
    plaid.loan_accounts, plaid.liabilities = loan_data("2026-04-03", 1200, 2090, 198600)    # escrow 410, not 400: asked
    feed.run()
    db = sqlite3.connect(ledger)                           # as an earlier version left it: asked with other figures
    with db:
        (payload,) = db.execute("SELECT payload FROM questions WHERE external_id = 't-mort'").fetchone()
        payload = json.loads(payload)
        payload["loan"].update(principal="0", interest="0", escrow="1500")
        db.execute("UPDATE questions SET payload = ? WHERE external_id = 't-mort'", (json.dumps(payload),))
    db.close()
    feed.classify()
    payload = json.loads(rows(ledger, "SELECT payload FROM questions WHERE external_id = 't-mort'")[0]["payload"])
    assert (payload["loan"]["principal"], payload["loan"]["interest"], payload["loan"]["escrow"]) == ("400", "690", "410")
    assert payload["suggestion"]["splits"][:2] == [{"account_id": "mortgage", "amount": "400", "memo": "Principal"},
                                                   {"category_id": interest, "amount": "690", "memo": "Interest"}]
    assert status_of(ledger, "t-mort") == "question"


def test_loan_payment_without_the_lenders_figures_is_asked_after_a_week(tmp_path):
    ledger, secrets, plaid, feed = setup(tmp_path)
    feed.add_item("public-sandbox-123", {"name": "Test Bank"})
    feed.map_account("p-chk", "chk")
    plaid.item = ("item-loan", "access-sandbox-loan")
    plaid.loan_accounts, plaid.liabilities = loan_data("2026-03-02", 800, 1400, 199000)
    feed.add_item("public-sandbox-456", {"name": "Home Lender"}, product="liabilities")
    feed.map_account("p-mort", "mortgage")
    plaid.pages = [{"added": [tx("t-mort", "p-chk", "2026-03-25", 1500, "PAYMENT 77")], "next_cursor": "c1"}]   # matched by amount
    feed.run()
    payload = json.loads(rows(ledger, "SELECT payload FROM questions WHERE external_id = 't-mort'")[0]["payload"])
    assert payload["loan"]["source"] is None and payload["suggestion"]["splits"][0] == {"account_id": "mortgage", "amount": None, "memo": "Principal"}


def test_last_split_through_transfers_in_transit(tmp_path):
    """Books that recorded the principal as a transfer (checking → Transfers in transit, and in transit → the loan
    in a linked entry): the suggestion still puts the principal on the loan, the interest and escrow as before."""
    ledger, secrets, plaid, feed = setup(tmp_path)
    feed.add_item("public-sandbox-123", {"name": "Test Bank"})
    feed.map_account("p-chk", "chk")
    interest, tax, insurance = category(feed, "Interest Mortgage"), category(feed, "Property"), category(feed, "Insurance")
    post_entry(ledger, "2026-03-02", [("chk", "-1500", True), ("transit", "400", False), (interest, "600", False), (tax, "300", False),
                                      (insurance, "200", False)], payee="Lender", link="L1")
    post_entry(ledger, "2026-03-02", [("mortgage", "400", True), ("transit", "-400", False)], payee="Lender", kind="transfer", link="L1")
    plaid.item = ("item-loan", "access-sandbox-loan")
    plaid.loan_accounts, plaid.liabilities = loan_data("2026-03-02", 800, 1400, 199000)
    feed.add_item("public-sandbox-456", {"name": "Home Lender"}, product="liabilities")
    feed.map_account("p-mort", "mortgage")
    plaid.loan_accounts, plaid.liabilities = loan_data("2026-04-03", 1210, 1940, 198590)       # principal 410, interest 540: escrow 550
    plaid.pages = [{"added": [tx("t-mort", "p-chk", "2026-04-02", 1500, "RENT PAYMENT", category="RENT_AND_UTILITIES",
                                 detailed="RENT_AND_UTILITIES_RENT")], "next_cursor": "c1"}]                # matched by the amount
    feed.run()                                                                              # escrow changed (550, not 500): asked
    payload = json.loads(rows(ledger, "SELECT payload FROM questions WHERE external_id = 't-mort'")[0]["payload"])
    assert payload["suggestion"]["splits"] == [
        {"account_id": "mortgage", "amount": "410", "memo": "Principal"}, {"category_id": interest, "amount": "540", "memo": "Interest"},
        {"category_id": tax, "amount": "300", "memo": None}, {"category_id": insurance, "amount": "200", "memo": None}]


def test_answer_payee_and_memo(tmp_path):
    """The payee defaults to Plaid's name and the memo to the bank's description; an emptied memo stays empty."""
    ledger, secrets, plaid, feed = setup(tmp_path)
    feed.add_item("public-sandbox-123", {"name": "Test Bank"})
    feed.map_account("p-chk", "chk")
    plaid.pages = [{"added": [tx("t-a", "p-chk", "2026-04-01", 5.25, "Coffee Spot", "Coffee Spot"),
                              tx("t-b", "p-chk", "2026-04-02", 6.50, "Tea Shop", "Tea Shop")], "next_cursor": "c1"}]
    feed.run()
    qs = {r["external_id"]: r["id"] for r in rows(ledger, "SELECT id, external_id FROM questions")}
    feed.answer(qs["t-a"], {"action": "payment", "category_id": "groceries"})
    feed.answer(qs["t-b"], {"action": "payment", "category_id": "groceries", "payee": "My tea place", "memo": ""})
    got = {r["external_id"]: (r["payee"], r["memo"]) for r in rows(ledger, "SELECT external_id, payee, memo FROM entries WHERE external_id LIKE 't-%'")}
    assert got == {"t-a": ("Coffee Spot", "COFFEE SPOT"), "t-b": ("My tea place", None)}


def test_a_bill_pay_card_passes_the_loan_payment_through(tmp_path):
    """A bill-pay card: the lender is paid from checking, and the card shows a "payment" credit and a charge to
    the lender of the same amount. The card's two halves are a pass-through (nothing posts on the card); the
    checking withdrawal is the loan payment."""
    ledger, secrets, plaid, feed = setup(tmp_path)
    feed.add_item("public-sandbox-123", {"name": "Test Bank"})
    feed.map_account("p-chk", "chk")
    feed.map_account("p-visa", "visa")
    plaid.item = ("item-loan", "access-sandbox-loan")
    plaid.loan_accounts, plaid.liabilities = loan_data("2026-03-02", 800, 1400, 199000)
    feed.add_item("public-sandbox-456", {"name": "Home Lender"}, product="liabilities")
    feed.map_account("p-mort", "mortgage")
    plaid.pages = [{"added": [
        tx("t-chk", "p-chk", "2026-04-02", 1500, "CARD HOUSING", category="RENT_AND_UTILITIES", detailed="RENT_AND_UTILITIES_RENT"),
        tx("t-in", "p-visa", "2026-04-02", -1500, "Payment - Housing", category="TRANSFER_OUT", detailed="TRANSFER_OUT_ACCOUNT_TRANSFER"),
        tx("t-out", "p-visa", "2026-04-02", 1500, "Card Rewards", category="OTHER", detailed="OTHER_OTHER")], "next_cursor": "c1"}]
    feed.run()
    assert status_of(ledger, "t-in") == "ignored" and status_of(ledger, "t-out") == "ignored"
    assert rows(ledger, "SELECT reason FROM bank_transactions WHERE id = 't-out'")[0]["reason"].startswith("passes a loan payment through")
    assert status_of(ledger, "t-chk") == "waiting"                          # the loan payment, until the lender records it
    assert not rows(ledger, "SELECT 1 FROM entries WHERE external_id LIKE 't-%'")
    assert balanced(ledger)



def test_a_pass_through_credit_labelled_income(tmp_path):
    """Some issuers label the bill-pay credit income (rental income) and the charge rent: still a pass-through,
    whether the credit was already asked about or not."""
    ledger, secrets, plaid, feed = setup(tmp_path)
    feed.add_item("public-sandbox-123", {"name": "Test Bank"})
    feed.map_account("p-visa", "visa")
    plaid.item = ("item-loan", "access-sandbox-loan")
    plaid.loan_accounts, plaid.liabilities = loan_data("2026-03-02", 800, 1400, 199000)
    feed.add_item("public-sandbox-456", {"name": "Home Lender"}, product="liabilities")
    feed.map_account("p-mort", "mortgage")
    plaid.pages = [{"added": [tx("t-in", "p-visa", "2026-04-02", -1500, "Payment - Housing", category="INCOME", detailed="INCOME_RENTAL")],
                    "next_cursor": "c1"}]
    feed.run()
    assert status_of(ledger, "t-in") == "question"                          # alone, it is asked
    plaid.pages = [{"added": [tx("t-out", "p-visa", "2026-04-02", 1500, "Card Rewards", category="RENT_AND_UTILITIES",
                                 detailed="RENT_AND_UTILITIES_RENT")], "next_cursor": "c2"}]
    feed.run()
    assert status_of(ledger, "t-in") == "ignored" and status_of(ledger, "t-out") == "ignored"
    assert rows(ledger, "SELECT status FROM questions WHERE external_id = 't-in'")[0]["status"] == "dismissed"
    assert not rows(ledger, "SELECT 1 FROM entries WHERE external_id LIKE 't-%'")


def test_a_pass_through_credit_labelled_like_the_charge(tmp_path):
    """Some issuers label the bill-pay credit the same as the charge (both rent): still a pass-through, not a
    refund on the card and not a loan payment from the card; the checking withdrawal stays the loan payment."""
    ledger, secrets, plaid, feed = setup(tmp_path)
    feed.add_item("public-sandbox-123", {"name": "Test Bank"})
    feed.map_account("p-chk", "chk")
    feed.map_account("p-visa", "visa")
    plaid.item = ("item-loan", "access-sandbox-loan")
    plaid.loan_accounts, plaid.liabilities = loan_data("2026-03-02", 800, 1400, 199000)
    feed.add_item("public-sandbox-456", {"name": "Home Lender"}, product="liabilities")
    feed.map_account("p-mort", "mortgage")
    rent = {"category": "RENT_AND_UTILITIES", "detailed": "RENT_AND_UTILITIES_RENT"}
    plaid.pages = [{"added": [tx("t-in", "p-visa", "2026-04-02", -1500, "Payment - Housing", **rent),
                              tx("t-out", "p-visa", "2026-04-02", 1500, "Card Rewards", **rent),
                              tx("t-chk", "p-chk", "2026-04-03", 1500, "CARD HOUSING", **rent)], "next_cursor": "c1"}]
    feed.run()
    assert status_of(ledger, "t-in") == "ignored" and status_of(ledger, "t-out") == "ignored"
    assert status_of(ledger, "t-chk") == "waiting"                          # the loan payment, until the lender records it
    assert not rows(ledger, "SELECT 1 FROM questions WHERE external_id IN ('t-in', 't-out') AND status = 'open'")
    assert not rows(ledger, "SELECT 1 FROM entries WHERE external_id LIKE 't-%'")


def security(sid, ticker, name, cash=False):
    return {"security_id": sid, "ticker_symbol": ticker, "name": name, "cusip": None, "isin": None, "type": "cash" if cash else "equity",
            "is_cash_equivalent": cash, "close_price": None, "close_price_as_of": None}


def inv(tid, account, day, kind, sub, sec, quantity, amount, name):
    return {"investment_transaction_id": tid, "account_id": account, "security_id": sec, "date": day, "type": kind, "subtype": sub,
            "quantity": quantity, "amount": amount, "price": None, "fees": 0, "name": name, "iso_currency_code": "USD"}


def holding(account, sec, quantity, price, value, cost=None):
    return {"account_id": account, "security_id": sec, "quantity": quantity, "institution_price": price, "institution_price_as_of": "2026-04-04",
            "institution_value": value, "cost_basis": cost, "iso_currency_code": "USD"}


def brokerage(plaid):
    plaid.securities = [security("s-acme", "ACME", "Acme Corp"), security("s-newco", "NEWCO", "New Co"), security("s-xgld", "XGLD", "Gold Trust"),
                        security("s-gdx", "GDX", "Gold Miners"), security("s-cash", None, "Cash sweep", cash=True)]
    plaid.inv_accounts = [account("p-brk", "Individual Brokerage", "investment", "brokerage", 1262.8, "1111"),
                          account("p-roth", "Roth IRA", "investment", "roth", 106, "2222")]
    plaid.inv_holdings = [holding("p-brk", "s-acme", 3, 12, 36, 21), holding("p-brk", "s-newco", 2, 26, 52, 50),
                          holding("p-brk", "s-xgld", 5, 60, 300, 250), holding("p-brk", "s-gdx", 2, 160, 320),
                          holding("p-brk", "s-cash", 554.8, 1, 554.8), holding("p-roth", "s-gdx", 3, 32, 96, 90), holding("p-roth", "s-cash", 10, 1, 10)]
    plaid.inv_txs = [
        inv("i-old", "p-brk", "2025-12-01", "buy", "buy", "s-gdx", 1, 30, "BOUGHT GDX"),                       # before the start
        inv("i-xgld", "p-brk", "2026-03-09", "buy", "buy", "s-xgld", 2, 100, "BOUGHT XGLD"),                   # the books have it
        inv("i-buy", "p-brk", "2026-03-20", "buy", "buy", "s-acme", 5, 35, "BOUGHT ACME"),
        inv("i-sell", "p-brk", "2026-03-25", "sell", "sell", "s-acme", -12, -132, "SOLD ACME"),
        inv("i-div", "p-brk", "2026-03-26", "cash", "dividend", "s-acme", 0, -3.2, "DIVIDEND ACME"),
        inv("i-sweep", "p-brk", "2026-03-26", "buy", "buy", "s-cash", 100, 100, "SWEEP"),
        inv("i-split", "p-brk", "2026-03-27", "transfer", "split", "s-gdx", 1, 0, "GDX SPLIT"),
        inv("i-dep", "p-brk", "2026-04-01", "cash", "deposit", None, 0, -500, "TRANSFER FROM CHECKING"),
        inv("i-newco", "p-brk", "2026-04-02", "buy", "buy", "s-newco", 2, 50, "BOUGHT NEWCO")]


def test_brokerage_through_plaid_investments(tmp_path):
    ledger, secrets, plaid, feed = setup(tmp_path)
    feed.add_item("public-sandbox-123", {"name": "Test Bank"})
    feed.map_account("p-chk", "chk")
    db = sqlite3.connect(ledger)
    with db:                                                       # an ACME lot from before
        db.execute("INSERT INTO lots (id, account_id, asset_id, acquired_on, quantity, cost, original_quantity, original_cost, origin, created_at) "
                   "VALUES ('lb1', 'brk', 'security:1', '2025-01-05', '10', '100', '10', '100', 'opening', '2026-01-05')")
    db.close()
    from finsoft.ledger import store
    from finsoft.ledger.store import Entry, Ledger, Line
    db = store.connect(ledger)
    with db:                                                       # a purchase the books already have
        Ledger(db, "test").post(Entry("2026-03-10", "Bought", "manual", [Line("brk", "100", "security:5", "2", "principal"),
                                                                       Line("brk", "-100", "USD", "-100", "cash")]))
    db.close()

    feed.link_token(product="investments")
    assert plaid.calls[-1][1]["products"] == ["investments"]
    assert plaid.calls[-1][1]["account_filters"] == {"investment": {"account_subtypes": ["all"]}}
    plaid.item = ("item-inv", "access-sandbox-inv")
    brokerage(plaid)
    plaid.pages = [{"added": [tx("t-xfer", "p-chk", "2026-04-01", 500, "TRANSFER TO BROKERAGE", category="TRANSFER_OUT",
                                 detailed="TRANSFER_OUT_INVESTMENT_AND_RETIREMENT_FUNDS")], "next_cursor": "c1"}]
    status = feed.add_item("public-sandbox-789", {"name": "Broker"}, product="investments")
    brk = {a["id"]: a for a in status["items"][0]["accounts"]}["p-brk"]
    assert brk["suggestion"] == "brk"
    feed.map_account("p-brk", "brk")
    feed.map_account("p-roth", new={"name": "Roth IRA", "entity_id": "personal"})
    assert rows(ledger, "SELECT custody FROM accounts WHERE id = 'brk'")[0]["custody"] == "broker"
    feed.run()

    st = {r["id"]: (r["status"], r["reason"]) for r in rows(ledger, "SELECT id, status, reason FROM bank_trades")}
    assert st["i-old"][0] == "before_start" and st["i-xgld"][0] == "covered" and st["i-sweep"][0] == "ignored", st
    assert st["i-buy"][0] == "posted" and st["i-sell"][0] == "posted" and st["i-split"][0] == "unsupported", st
    assert st["i-newco"][0] == "waiting"                                                     # NEWCO is not one of the books' securities
    assert status_of(ledger, "i-div") == "posted" and status_of(ledger, "i-dep") == "posted" and status_of(ledger, "t-xfer") == "posted"
    assert rows(ledger, "SELECT matched_id FROM bank_transactions WHERE id = 'i-dep'")[0]["matched_id"] == "t-xfer"
    div = rows(ledger, "SELECT l.account_id, l.amount FROM lines l JOIN entries e ON e.id = l.entry_id WHERE e.external_id = 'i-div' ORDER BY l.position")
    assert [(d["account_id"], d["amount"]) for d in div] == [("brk", "3.2"), ("divs", "-3.2")]

    sale = rows(ledger, "SELECT l.account_id, l.amount, l.quantity FROM lines l JOIN entries e ON e.id = l.entry_id "
                        "WHERE e.external_id = 'i-sell' ORDER BY l.position")
    names = {r["id"]: r["name"] for r in rows(ledger, "SELECT id, name FROM accounts")}
    assert [(names[r["account_id"]], r["amount"], r["quantity"]) for r in sale] == [
        ("Brokerage", "-114", "-12"), ("Realized gain/loss — long term", "-10", None), ("Realized gain/loss — short term", "-8", None),
        ("Brokerage", "132", "132")]
    reliefs = rows(ledger, "SELECT quantity, cost, proceeds, term, method FROM reliefs ORDER BY acquired_on")
    assert [(r["quantity"], r["cost"], r["proceeds"], r["term"]) for r in reliefs] == [("10", "100", "110", "long"), ("2", "14", "22", "short")]
    assert reliefs[0]["method"] == "first in, first out"
    assert rows(ledger, "SELECT quantity, cost FROM lots WHERE account_id = 'brk' AND asset_id = 'security:1' AND CAST(quantity AS REAL) > 0") == \
        [{"quantity": "3", "cost": "21"}]
    assert rows(ledger, "SELECT price FROM prices WHERE asset_id = 'security:1' AND source LIKE 'Plaid%'")[0]["price"] == "12"

    question = rows(ledger, "SELECT id, payload FROM questions WHERE kind = 'investment_security'")
    assert len(question) == 1 and json.loads(question[0]["payload"])["security"]["ticker"] == "NEWCO"
    feed.answer(question[0]["id"], {"action": "new"})
    assert rows(ledger, "SELECT status FROM bank_trades WHERE id = 'i-newco'")[0]["status"] == "posted"

    opening = rows(ledger, "SELECT id, payload FROM questions WHERE kind = 'investment_opening'")
    assert len(opening) == 1
    assert json.loads(opening[0]["payload"])["investment_opening"]["positions"] == [
        {"asset_id": "security:6", "security": "GDX", "quantity": "3", "cost": "90", "value": "96"}]
    feed.answer(opening[0]["id"], {"action": "opening"})

    accounts = {a["id"]: a for i in feed.status()["items"] for a in i["accounts"]}
    brk = accounts["p-brk"]["holdings"]
    assert brk["cash_matches"] and brk["books_cash"] == "554.8", brk
    by = {p["security"]: p for p in brk["positions"]}
    assert by["ACME"]["matches"] and by["NEWCO"]["matches"] and by["XGLD"]["matches"] and by["ACME"]["lots_cost"] == "21"
    assert not by["GDX"]["matches"] and by["GDX"]["books_quantity"] == "1" and by["GDX"]["broker_quantity"] == "2"   # the split: by hand
    assert brk["differ"] == 1 and accounts["p-brk"]["difference"] == "160"                  # one GDX share at the broker's price
    roth = accounts["p-roth"]
    assert roth["holdings"]["differ"] == 0 and roth["difference"] == "0"
    assert balanced(ledger)
    before = rows(ledger, "SELECT count(*) n FROM entries WHERE status = 'posted'")[0]["n"]
    feed.run()                                                                               # the last 30 days again: nothing twice
    assert rows(ledger, "SELECT count(*) n FROM entries WHERE status = 'posted'")[0]["n"] == before


def test_brokerage_history_not_ready_yet(tmp_path):
    ledger, secrets, plaid, feed = setup(tmp_path)
    plaid.item = ("item-inv", "access-sandbox-inv")
    brokerage(plaid)
    feed.add_item("public-sandbox-789", {"name": "Broker"}, product="investments")
    plaid.fail["/investments/transactions/get"] = "PRODUCT_NOT_READY"
    assert feed.run()["items"] == 1                                                          # holdings read; history next time
    item = rows(ledger, "SELECT cursor, update_status, status FROM bank_items")[0]
    assert item == {"cursor": None, "update_status": "PRODUCT_NOT_READY", "status": "ok"}
    assert rows(ledger, "SELECT count(*) n FROM bank_holdings")[0]["n"] == 7
    feed.run()
    assert rows(ledger, "SELECT cursor FROM bank_items")[0]["cursor"] == "inv:2026-04-05"
    assert rows(ledger, "SELECT count(*) n FROM bank_trades")[0]["n"] == 7


def test_retirement_brokerage_keeps_gains_and_income_out_of_taxable_categories(tmp_path):
    ledger, secrets, plaid, feed = setup(tmp_path)
    plaid.item = ("item-inv", "access-sandbox-inv")
    plaid.securities = [security("s-fbtc", "FBTC", "Bitcoin Fund"), security("s-cash", None, "Cash", cash=True)]
    plaid.inv_accounts = [account("p-ira", "Traditional IRA", "investment", "ira", 5400, "3333"),
                          account("p-roth", "Roth IRA", "investment", "roth", 10, "4444")]
    plaid.inv_holdings = [holding("p-ira", "s-fbtc", 90, 60, 5400, 4050), holding("p-roth", "s-cash", 10, 1, 10)]
    plaid.inv_txs = [inv("r-sell", "p-ira", "2026-03-20", "sell", "sell", "s-fbtc", -10, -600, "SOLD FBTC"),
                     inv("r-div", "p-ira", "2026-03-25", "cash", "dividend", "s-fbtc", 0, -7.5, "DIVIDEND FBTC")]
    feed.add_item("public-sandbox-789", {"name": "Broker"}, product="investments")
    feed.map_account("p-ira", "ira")                                       # an existing account marked as a retirement account
    feed.map_account("p-roth", new={"name": "Roth IRA", "entity_id": "personal"})
    assert rows(ledger, "SELECT retirement FROM accounts WHERE origin_ref = 'p-roth'")[0]["retirement"] == 1   # by Plaid's type
    feed.run()
    names = {r["id"]: (r["name"], r["subtype"]) for r in rows(ledger, "SELECT id, name, subtype FROM accounts")}
    sale = rows(ledger, "SELECT l.account_id, l.amount FROM lines l JOIN entries e ON e.id = l.entry_id WHERE e.external_id = 'r-sell' "
                        "ORDER BY l.position")
    assert [(names[r["account_id"]], r["amount"]) for r in sale] == [
        (("Brokerage IRA", "investment"), "-450"), (("Retirement account gains and losses", "retirement_gain"), "-150"),
        (("Brokerage IRA", "investment"), "600")]
    div = rows(ledger, "SELECT l.account_id, l.amount FROM lines l JOIN entries e ON e.id = l.entry_id WHERE e.external_id = 'r-div' "
                       "ORDER BY l.position")
    assert [names[r["account_id"]][0] for r in div] == ["Brokerage IRA", "Retirement accounts income"]
    assert not rows(ledger, "SELECT 1 FROM lines l JOIN accounts a ON a.id = l.account_id WHERE a.subtype = 'realized_gain'")


def test_marking_a_retirement_account_over_http(tmp_path):
    ledger = make_ledger(tmp_path / "finsoft.sqlite")
    app = create_app(tmp_path, ledger_path=ledger, ingestion_database=tmp_path / "sync.sqlite", run_worker=False, secrets=memory_secrets())
    client = TestClient(app, client=LOCAL)
    headers = {"X-Finsoft-Token": client.get("/api/v1/session").json()["token"], "Origin": "http://testserver"}
    assert client.get("/api/v1/ledger/accounts/brk/transactions").json()["account"]["retirement"] == 0
    assert client.put("/api/v1/ledger/accounts/brk/retirement", json={"retirement": True}, headers=headers).json() == {"id": "brk", "retirement": True}
    assert client.get("/api/v1/ledger/accounts/brk/transactions").json()["account"]["retirement"] == 1
    assert client.put("/api/v1/ledger/accounts/groceries/retirement", json={"retirement": True}, headers=headers).status_code == 422
    assert rows(ledger, "SELECT action FROM audit_log WHERE subject = 'brk'")[-1]["action"] == "account_retirement"


def test_securities_only_in_old_history_are_not_asked_about(tmp_path):
    ledger, secrets, plaid, feed = setup(tmp_path)
    plaid.item = ("item-inv", "access-sandbox-inv")
    brokerage(plaid)
    plaid.securities.append(security("s-old", "OLDCO", "Old Co (renamed)"))
    plaid.inv_txs.append(inv("i-oldco", "p-brk", "2025-11-01", "sell", "sell", "s-old", -5, -50, "SOLD OLDCO"))   # long before the start
    plaid.inv_txs.append({**inv("i-cad", "p-brk", "2025-11-02", "sell", "sell", "s-acme", -1, -9, "SOLD ACME (CAD)"), "iso_currency_code": "CAD"})
    feed.add_item("public-sandbox-789", {"name": "Broker"}, product="investments")
    feed.run()                                                          # before mapping: a question would be asked
    feed.map_account("p-brk", "brk")
    feed.run()
    asked = {json.loads(r["payload"])["security"]["ticker"]: r["status"] for r in
             rows(ledger, "SELECT payload, status FROM questions WHERE kind = 'investment_security'")}
    assert asked == {"NEWCO": "open"}                                   # held and traded since the start; OLDCO is not asked
    assert rows(ledger, "SELECT status FROM bank_trades WHERE id = 'i-oldco'")[0]["status"] == "before_start"
    assert rows(ledger, "SELECT status FROM bank_trades WHERE id = 'i-cad'")[0]["status"] == "before_start"   # not "to enter by hand"

    db = sqlite3.connect(ledger)                                        # a question an earlier version asked is withdrawn
    with db:
        db.execute("INSERT INTO questions (id, kind, status, summary, payload, origin, external_id, created_at) VALUES "
                   "('q-old', 'investment_security', 'open', 's', '{}', 'bank', 'security:s-old', '2026-04-01')")
    db.close()
    feed.classify()
    assert rows(ledger, "SELECT status FROM questions WHERE id = 'q-old'")[0]["status"] == "dismissed"


def test_money_fund_dividends_zero_amounts_and_closed_periods(tmp_path):
    """A money market dividend paid in fund shares (no cash amount) is a dividend at the fund's price; a $0 row is
    never a transfer or a question; nothing is posted into a closed period."""
    ledger, secrets, plaid, feed = setup(tmp_path)
    db = sqlite3.connect(ledger)
    with db:
        db.execute("INSERT INTO periods VALUES ('personal', '2025-12-31', 'filed')")
    db.close()
    plaid.item = ("item-inv", "access-sandbox-inv")
    brokerage(plaid)
    mmf = security("s-mmf", "MMFXX", "Money Fund", cash=True)
    mmf["close_price"] = 1
    plaid.securities.append(mmf)
    plaid.inv_txs = [inv("m-div", "p-brk", "2026-03-16", "cash", "withdrawal", "s-mmf", 2.05, 0, "MONEY FUND - DIVIDEND"),
                     inv("m-zero", "p-brk", "2026-03-17", "cash", "withdrawal", None, 0, 0, "NOTICE"),
                     inv("m-old", "p-brk", "2025-12-31", "cash", "dividend", "s-acme", 0, -1.5, "DIVIDEND ACME")]
    feed.add_item("public-sandbox-789", {"name": "Broker"}, product="investments")
    db = sqlite3.connect(ledger)
    with db:                                                            # an account whose feed starts in the closed year
        db.execute("DELETE FROM lines WHERE account_id = 'brk' AND entry_id IN (SELECT id FROM entries WHERE occurred_on > '2025-12-01' "
                   "AND kind = 'dividend')")
    db.close()
    feed.map_account("p-brk", "brk")
    db = sqlite3.connect(ledger)
    with db:
        db.execute("UPDATE bank_accounts SET start = '2025-12-20' WHERE id = 'p-brk'")
    db.close()
    feed.run()
    assert status_of(ledger, "m-div") == "posted"
    lines = rows(ledger, "SELECT l.account_id, l.amount FROM lines l JOIN entries e ON e.id = l.entry_id WHERE e.external_id = 'm-div' ORDER BY l.position")
    assert [(r["account_id"], r["amount"]) for r in lines] == [("brk", "2.05"), ("divs", "-2.05")]
    assert status_of(ledger, "m-zero") == "ignored"
    assert rows(ledger, "SELECT status, reason FROM bank_transactions WHERE id = 'm-old'")[0] == \
        {"status": "before_start", "reason": "in a closed (filed) period: kept for review, never posted"}
    assert not rows(ledger, "SELECT 1 FROM questions WHERE external_id IN ('m-zero', 'm-old')")


def test_crypto_exchange_through_plaid_investments(tmp_path):
    ledger, secrets, plaid, feed = setup(tmp_path)
    plaid.item = ("item-inv", "access-sandbox-inv")
    coin = lambda sid, ticker, name: {**security(sid, ticker, name), "type": "cryptocurrency"}
    plaid.securities = [coin("c-btc", "BTC", "Bitcoin"), coin("c-eth", "ETH", "Ethereum"), security("c-usd", "CUR:USD", "US Dollar", cash=True)]
    plaid.inv_accounts = [account("p-kr", "Kraken", "investment", "crypto exchange", 10000, None)]
    plaid.inv_holdings = []
    plaid.inv_txs = [
        inv("k-buy", "p-kr", "2026-03-20", "buy", "buy", "c-btc", 0.1, 7000, "BUY BTC"),
        inv("k-old-wd", "p-kr", "2026-03-21", "transfer", "withdrawal", "c-btc", -0.3, 0, "WITHDRAW BTC"),
        {**inv("k-stake", "p-kr", "2026-03-22", "cash", "staking", "c-eth", 0.01, 0, "STAKING REWARD ETH"), "price": 2500},
        inv("k-dep", "p-kr", "2026-03-25", "transfer", "deposit", "c-eth", 0.5, 0, "DEPOSIT ETH"),
        inv("k-wd", "p-kr", "2026-04-03", "transfer", "withdrawal", "c-btc", -0.2, 0, "WITHDRAW BTC")]
    from finsoft.ledger import store
    from finsoft.ledger.store import Entry, Ledger, Line
    db = store.connect(ledger)
    with db:                                                            # the wallet's feed posted the ETH deposit to the exchange
        Ledger(db, "test").post(Entry("2026-03-25", "transfer", "manual", [Line("w2", "0", "ETH", "-0.5", "principal", network="ethereum"),
                                                                         Line("ex", "0", "ETH", "0.5", "principal", network="ethereum")]))
    db.close()
    status = feed.add_item("public-sandbox-789", {"name": "Kraken"}, product="investments")
    kr = {a["id"]: a for a in status["items"][0]["accounts"]}["p-kr"]
    assert kr["suggestion"] == "ex"                                     # an exchange account of the books
    feed.map_account("p-kr", "ex")
    db = sqlite3.connect(ledger)
    with db:
        db.execute("UPDATE bank_accounts SET start = '2026-03-15' WHERE id = 'p-kr'")
    db.close()
    feed.run()
    assert rows(ledger, "SELECT asset_id FROM bank_securities WHERE id = 'c-btc'")[0]["asset_id"] == "BTC"   # the coin, by ticker
    st = {r["id"]: r["status"] for r in rows(ledger, "SELECT id, status FROM bank_trades")}
    assert st == {"k-buy": "posted", "k-old-wd": "unsupported", "k-stake": "posted", "k-dep": "covered", "k-wd": "waiting"}
    reward = rows(ledger, "SELECT a.name, l.amount, l.quantity FROM lines l JOIN entries e ON e.id = l.entry_id JOIN accounts a ON a.id = l.account_id "
                          "WHERE e.external_id = 'k-stake' ORDER BY l.position")
    assert [(r["name"], r["amount"], r["quantity"]) for r in reward] == [("Kraken", "25", "0.01"), ("Crypto rewards and staking", "-25", None)]
    assert rows(ledger, "SELECT cost FROM lots WHERE account_id = 'ex' AND asset_id = 'BTC' AND origin = 'purchase'")[0]["cost"] == "7000"
    assert not rows(ledger, "SELECT 1 FROM questions WHERE kind = 'investment_security'")
    assert balanced(ledger)


def test_bank_connections_per_book(tmp_path):
    ledger, secrets, plaid, feed = setup(tmp_path)
    feed.add_item("public-sandbox-123", {"name": "Test Bank"})
    feed.map_account("p-chk", "chk")
    feed.map_account("p-biz", new={"name": "Acme checking", "entity_id": "acme"})        # a company's account on the same sign-in
    names = lambda st: {a["name"] for i in st["items"] for a in i["accounts"]}
    personal = feed.status(book="personal")
    assert "Business Checking" not in names(personal) and personal["items"][0]["elsewhere"] == 1
    assert {"Plaid Checking", "Visa Signature", "High Yield Savings"} <= names(personal)        # mapped here, or not mapped yet
    acme = feed.status(book="acme")
    assert "Business Checking" in names(acme) and "Plaid Checking" not in names(acme)
    feed.map_account("p-visa", "visa")
    feed.map_account("p-sav", ignored=True)
    assert names(feed.status(book="acme")) == {"Business Checking", "High Yield Savings"}     # ignored ones stay visible to restore
    # the same sign-in connected again from the company's book: its personal accounts, mapped from the first
    # connection to the personal book, are not the company's (even when ignored here)
    db = sqlite3.connect(ledger)
    db.row_factory = sqlite3.Row
    with db:
        def copy(table, where, **changes):
            row = dict(db.execute(f"SELECT * FROM {table} WHERE {where}").fetchone()) | changes
            db.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
        copy("bank_items", "1 = 1 LIMIT 1", id="item-2", book_id="acme")
        copy("bank_accounts", "id = 'p-chk'", id="p-chk-2", item_id="item-2", account_id=None)
    db.close()
    acme = feed.status(book="acme")
    assert "Plaid Checking" not in names(acme) and any(i.get("elsewhere") for i in acme["items"])


def test_transfers_match_within_ten_days_and_answers_can_match(tmp_path):
    """A transfer the books dated a week before the bank shows it is the same transaction; any other transaction can
    be matched by the owner with an entry already in the books (same account, same amount, within 45 days)."""
    ledger, secrets, plaid, feed = setup(tmp_path)
    feed.add_item("public-sandbox-123", {"name": "Test Bank"})
    feed.map_account("p-sav", "chk")
    post_entry(ledger, "2026-03-20", [("chk", "250", True), ("transit", "-250", False)], kind="transfer")
    post_entry(ledger, "2026-03-01", [("chk", "-80", True), ("groceries", "80", False)])
    plaid.pages = [{"added": [tx("t-late", "p-sav", "2026-03-27", -250, "TRANSFER IN", category="TRANSFER_IN",
                                 detailed="TRANSFER_IN_ACCOUNT_TRANSFER"),
                              tx("t-shop", "p-sav", "2026-03-25", 80, "SHOP 22", "Shop")], "next_cursor": "c1"}]
    db = sqlite3.connect(ledger)
    with db:
        db.execute("UPDATE bank_accounts SET start = '2026-02-15' WHERE id = 'p-sav'")
    db.close()
    feed.run()
    assert status_of(ledger, "t-late") == "covered"                          # 7 days apart: a transfer
    assert status_of(ledger, "t-shop") == "question"                         # 24 days apart: not matched by itself
    app = create_app(tmp_path, ledger_path=ledger, ingestion_database=tmp_path / "sync.sqlite", run_worker=False,
                     secrets=secrets, plaid_transport=plaid)
    client = TestClient(app, client=LOCAL)
    headers = {"X-Finsoft-Token": client.get("/api/v1/session").json()["token"], "Origin": "http://testserver"}
    q = next(x for x in client.get("/api/v1/questions").json()["questions"] if x["tx_hash"] == "t-shop")
    assert q["matches"][0]["date"] == "2026-03-01" and q["options"][-2:] == ["match", "ignore"]
    assert q["suggestion"] == {"action": "match", "entry_id": q["matches"][0]["entry_id"]}
    bad = client.post(f"/api/v1/questions/{q['id']}/answer", json={"action": "match", "entry_id": "e_nope"}, headers=headers)
    assert bad.status_code == 422
    ok = client.post(f"/api/v1/questions/{q['id']}/answer", json={"action": "match", "entry_id": q["matches"][0]["entry_id"]}, headers=headers)
    assert ok.status_code == 200 and status_of(ledger, "t-shop") == "covered"
    assert rows(ledger, "SELECT count(*) n FROM entries WHERE external_id = 't-shop'")[0]["n"] == 0        # nothing posted twice


def test_retirement_activity_goes_to_the_two_retirement_categories():
    from finsoft.feeds import lots as L
    assert L.category("income", "crypto_income", "Crypto rewards and staking", True) == ("category", "Retirement accounts income")
    assert L.category("expense", "fees", "Network and exchange fees", True) == ("category", "Retirement account expense")
    assert L.category("income", "crypto_income", "Dust received", False) == ("crypto_income", "Dust received")


def test_payee_rules_belong_to_their_owner_and_can_cover_small_amounts_only(tmp_path):
    """A payee rule files its owner's charges and refunds only; with an amount limit, a charge at or above it is asked
    (what the history says is the suggestion). Setting it again replaces it."""
    ledger, plaid, feed = connected(tmp_path, ("p-visa", "visa"))
    feed.map_account("p-biz", new={"name": "Acme Checking", "entity_id": "acme"})
    with pytest.raises(ValueError):
        feed.set_payee_rule("name:check", "groceries")                               # generic wording is no payee
    with pytest.raises(ValueError):
        feed.set_payee_rule("merchant:m-apps", "visa")                               # an account is no category
    with pytest.raises(ValueError):
        feed.set_payee_rule("merchant:m-apps", "groceries", below="0")
    rule = feed.set_payee_rule("merchant:m-apps", "fuel", payee="App Store", below="50")
    assert (rule["entity_id"], rule["below"], rule["action"]) == ("personal", "50", "payment")
    plaid.pages = [{"added": [tx("t-sub", "p-visa", "2026-04-01", 9.99, "APP STORE 1", "App Store", entity="m-apps"),
                              tx("t-back", "p-visa", "2026-04-02", -4.99, "APP STORE 1", "App Store", entity="m-apps"),
                              tx("t-laptop", "p-visa", "2026-04-03", 50, "APP STORE 1", "App Store", entity="m-apps"),
                              tx("t-biz", "p-biz", "2026-04-04", 9.99, "APP STORE 1", "App Store", entity="m-apps")],
                    "next_cursor": "c1"}]
    feed.run()
    assert status_of(ledger, "t-sub") == "posted" and status_of(ledger, "t-back") == "posted"
    assert status_of(ledger, "t-laptop") == "question"                              # at the limit: asked
    assert status_of(ledger, "t-biz") == "question"                                 # Acme's charge: not the personal rule
    filed = rows(ledger, "SELECT b.id, l.amount FROM lines l JOIN bank_transactions b ON b.entry_id = l.entry_id "
                         "WHERE l.account_id = 'fuel' ORDER BY b.id")
    assert [(r["id"], r["amount"]) for r in filed] == [("t-back", "-4.99"), ("t-sub", "9.99")]
    listed = next(r for r in feed.rules(book="personal")["rules"] if r["kind"] == "bank_payee")
    assert listed["match"] == "Plaid merchant m-apps, under $50.00" and listed["target"] == "Auto:Fuel"
    assert not [r for r in feed.rules(book="acme")["rules"] if r["kind"] == "bank_payee"]
    again = feed.set_payee_rule("merchant:m-apps", "groceries", payee="App Store")  # replaced: no limit now
    assert again["id"] == rule["id"] and len(rows(ledger, "SELECT * FROM rules WHERE kind = 'bank_payee'")) == 1
    feed.classify()
    assert status_of(ledger, "t-laptop") == "posted" and status_of(ledger, "t-biz") == "question"
    assert [r["action"] for r in rows(ledger, "SELECT action FROM audit_log WHERE subject = ? ORDER BY id", rule["id"])] == [
        "rule_set", "rule_set"]


def test_an_answer_is_remembered_for_its_plaid_category_not_the_whole_group(tmp_path):
    """Fuel and tolls are both transportation to Plaid: a fuel answer is no suggestion for a toll. A category the
    books have none for is suggested by name, by whole words; an open question follows what was answered since."""
    assert fits("Car", "car") and fits("Cars", "car") and not fits("Pet Care", "car") and not fits("Medicare", "car")
    assert fits("Groceries", "grocer") and fits("Taxes", "tax") and not fits("Taxi", "tax") and not fits("Parents", "rent")
    ledger, plaid, feed = connected(tmp_path, ("p-chk", "chk"))
    care = category(feed, "Pet Care")                       # "car" is not a word of it
    transport = lambda tid, day, name, kind: tx(tid, "p-chk", day, 20, name, name, category="TRANSPORTATION",
                                                detailed="TRANSPORTATION_" + kind)
    plaid.pages = [{"added": [transport("t-gas", "2026-04-01", "Corner Gas", "GAS"), transport("t-toll", "2026-04-02", "Toll Road", "TOLLS"),
                              transport("t-bus", "2026-04-02", "City Bus", "PUBLIC_TRANSIT"),
                              transport("t-toll2", "2026-04-03", "Bridge Authority", "TOLLS")], "next_cursor": "c1"}]
    feed.run()
    q = lambda tid: rows(ledger, "SELECT question_id FROM bank_transactions WHERE id = ?", tid)[0]["question_id"]
    suggested = lambda tid: (json.loads(rows(ledger, "SELECT payload FROM questions WHERE id = ?", q(tid))[0]["payload"])["suggestion"]
                             or {}).get("category_id")
    assert suggested("t-gas") == "fuel"                        # by name
    assert suggested("t-toll") == "auto" and suggested("t-bus") == "auto"      # no tolls category yet: the group's, never Pet Care
    feed.answer(q("t-gas"), {"action": "payment", "category_id": "fuel"})
    hints = json.loads(rows(ledger, "SELECT value FROM settings WHERE name = 'bank_category_hints'")[0]["value"])
    assert hints == {"personal:TRANSPORTATION_GAS": "fuel"}    # nothing for the group
    plaid.pages = [{"added": [transport("t-toll3", "2026-04-04", "Express Lanes", "TOLLS")], "next_cursor": "c2"}]
    feed.run()
    assert suggested("t-toll3") == "auto" and suggested("t-toll") == "auto"    # the fuel answer says nothing about tolls
    tolls = category(feed, "Tolls")
    feed.answer(q("t-toll"), {"action": "payment", "category_id": tolls})
    assert suggested("t-toll2") == "auto"                      # as asked, until the questions are next looked at
    feed.classify()
    assert suggested("t-toll2") == tolls and suggested("t-toll3") == tolls and suggested("t-bus") == "auto"
    assert care not in {suggested(t) for t in ("t-toll2", "t-toll3", "t-bus")} and balanced(ledger)


# ---- money between an owner and their company --------------------------------------------------------------------
def owner_and_company(tmp_path):
    """The owner's checking and the company's checking, both connected; the company has paid the owner rent twice
    (its books file that payee to Rent, money out), and the owner's books file the company's payments as income."""
    ledger, plaid, feed = connected(tmp_path, ("p-chk", "chk"))
    feed.map_account("p-biz", new={"name": "Acme checking", "entity_id": "acme"})
    biz = rows(ledger, "SELECT account_id FROM bank_accounts WHERE id = 'p-biz'")[0]["account_id"]
    db = feed._open()
    with db:
        rent = feed._account(db, "acme", "expense", "category", "Rent")
        rent_income = feed._account(db, "personal", "income", "category", "Rent income")
    db.close()
    for day in ("2026-01-05", "2026-02-05"):
        post_entry(ledger, day, [(biz, "-600", True), (rent, "600", False)], payee="Jane Owner")
        post_entry(ledger, day, [("chk", "600", True), (rent_income, "-600", False)], payee="Acme LLC")
    return ledger, plaid, feed, biz


def owner_out(day="2026-03-30", amount=5000):
    return tx("t-out", "p-chk", day, amount, "Acme LLC", category="TRANSFER_OUT", detailed="TRANSFER_OUT_ACCOUNT_TRANSFER")


def company_in(day="2026-03-30", amount=5000):
    return tx("t-in", "p-biz", day, -amount, "Jane Owner", category="TRANSFER_IN", detailed="TRANSFER_IN_ACCOUNT_TRANSFER")


def filed(ledger, tid):
    return sorted((r["entity_id"], r["name"], r["amount"]) for r in rows(
        ledger, "SELECT a.entity_id, a.name, l.amount FROM lines l JOIN accounts a ON a.id = l.account_id "
                "JOIN bank_transactions b ON b.entry_id = l.entry_id WHERE b.id = ?", tid))


def test_owner_money_into_the_company_pairs_as_a_contribution_whatever_the_payees_history(tmp_path):
    """Both banks show the transfer: it pairs, as a contribution, before the payee's history is asked — rent the
    company paid the owner says nothing about money the owner pays in."""
    ledger, plaid, feed, biz = owner_and_company(tmp_path)
    plaid.pages = [{"added": [company_in(), owner_out()], "next_cursor": "c1"}]
    feed.run()
    assert status_of(ledger, "t-in") == "posted" and status_of(ledger, "t-out") == "posted"
    assert filed(ledger, "t-in") == [("acme", "Acme checking", "5000"), ("acme", "Owner contributions — Me", "-5000")]
    assert filed(ledger, "t-out") == [("personal", "Checking", "-5000"), ("personal", "Transfers with Acme", "5000")]
    assert balanced(ledger)


def test_history_one_way_only_suggests_the_other_way(tmp_path):
    """Money received from a payee the books only ever paid is asked (the history is the suggestion), and pairs with
    the owner's side when that arrives."""
    ledger, plaid, feed, biz = owner_and_company(tmp_path)
    plaid.pages = [{"added": [company_in()], "next_cursor": "c1"}]
    feed.run()
    assert status_of(ledger, "t-in") == "question"
    plaid.pages = [{"added": [owner_out()], "next_cursor": "c2"}]
    feed.run()
    assert status_of(ledger, "t-in") == "posted" and status_of(ledger, "t-out") == "posted"
    assert ("acme", "Owner contributions — Me", "-5000") in filed(ledger, "t-in")
    answer = json.loads(rows(ledger, "SELECT q.answer FROM questions q JOIN bank_transactions b ON b.question_id = q.id "
                                     "WHERE b.id = 't-in'")[0]["answer"])
    assert answer["action"] == "my_account" and answer["by_rule"]
    assert balanced(ledger)


def test_answering_my_own_account_refiles_the_side_its_feed_already_filed(tmp_path):
    """The company's side was filed by its own rule (to Rent) before the owner's side came: answering the owner's
    question "to my own account" with the company's account makes both one contribution."""
    ledger, plaid, feed, biz = owner_and_company(tmp_path)
    db = feed._open()
    rent = db.execute("SELECT id FROM accounts WHERE entity_id = 'acme' AND name = 'Rent'").fetchone()[0]
    db.close()
    feed.set_payee_rule("name:jane owner", rent)
    plaid.pages = [{"added": [company_in("2026-03-25"), owner_out("2026-03-25")], "next_cursor": "c1"}]
    feed.run()
    assert ("acme", "Rent", "-5000") in filed(ledger, "t-in")                     # the owner's own rule still wins
    assert status_of(ledger, "t-out") == "question"
    qid = rows(ledger, "SELECT question_id FROM bank_transactions WHERE id = 't-out'")[0]["question_id"]
    with pytest.raises(ValueError, match="self-custody"):
        feed.answer(qid, {"action": "my_account", "account_id": "w1"})            # a wallet holds coins, not a bank's dollars
    feed.answer(qid, {"action": "my_account", "account_id": biz})
    assert filed(ledger, "t-in") == [("acme", "Acme checking", "5000"), ("acme", "Owner contributions — Me", "-5000")]
    assert filed(ledger, "t-out") == [("personal", "Checking", "-5000"), ("personal", "Transfers with Acme", "5000")]
    assert rows(ledger, "SELECT matched_id FROM bank_transactions WHERE id = 't-in'")[0]["matched_id"] == "t-out"
    moved = rows(ledger, "SELECT detail FROM audit_log WHERE action = 'move_line'")
    assert len(moved) == 1 and json.loads(moved[0]["detail"])["from_name"] == "Rent"
    assert balanced(ledger)


def test_an_answer_ahead_of_the_other_bank_waits_on_the_owners_transfer_account(tmp_path):
    """Answered before the company's bank shows its side: the owner's side is filed against Transfers with the
    company (not Transfers in transit, which another owner's side could never clear), and pairs when the other comes."""
    ledger, plaid, feed, biz = owner_and_company(tmp_path)
    plaid.pages = [{"added": [owner_out("2026-03-25")], "next_cursor": "c1"}]
    feed.run()
    qid = rows(ledger, "SELECT question_id FROM bank_transactions WHERE id = 't-out'")[0]["question_id"]
    feed.answer(qid, {"action": "my_account", "account_id": biz})
    assert filed(ledger, "t-out") == [("personal", "Checking", "-5000"), ("personal", "Transfers with Acme", "5000")]
    plaid.pages = [{"added": [company_in("2026-03-26")], "next_cursor": "c2"}]
    feed.run()
    assert filed(ledger, "t-in") == [("acme", "Acme checking", "5000"), ("acme", "Owner contributions — Me", "-5000")]
    assert not rows(ledger, "SELECT 1 FROM lines l JOIN accounts a ON a.id = l.account_id WHERE a.subtype = 'in_transit' "
                            "AND l.entry_id IN (SELECT entry_id FROM bank_transactions WHERE id IN ('t-in', 't-out'))")
    assert balanced(ledger)


def test_the_company_chooses_where_its_owners_money_is_filed(tmp_path):
    """With more than one contributions account the owner chooses one on the Rules page (else FinSoft keeps its own
    per owner); the only distributions account is used without asking. Bank questions never offer a wallet."""
    ledger, plaid, feed, biz = owner_and_company(tmp_path)
    db = feed._open()
    with db:
        capital = feed._account(db, "acme", "equity", "contributions", "Capital")
        feed._account(db, "acme", "equity", "contributions", "Paid-in capital")
        draw = feed._account(db, "acme", "equity", "distributions", "Owner's draw")
    db.close()
    equity = feed.rules(book="acme")["owner_equity"]
    assert [(e["entity_id"], e["contributions"]["account_id"], e["distributions"]["account"]) for e in equity] == [
        ("acme", None, "Owner's draw")]
    assert {c["name"] for c in equity[0]["contributions"]["choices"]} == {"Capital", "Paid-in capital"}
    assert feed.rules(book="personal")["owner_equity"] == []
    with pytest.raises(ValueError):
        feed.set_owner_equity("personal", "contributions", capital)               # not a company
    with pytest.raises(ValueError):
        feed.set_owner_equity("acme", "contributions", draw)                      # not a contributions account
    app = create_app(tmp_path, ledger_path=ledger, ingestion_database=tmp_path / "sync.sqlite", run_worker=False,
                     secrets=memory_secrets({(SERVICE, KEYS): KEYS_JSON}), plaid_transport=plaid)
    client = TestClient(app, client=LOCAL)
    headers = {"X-Finsoft-Token": client.get("/api/v1/session").json()["token"], "Origin": "http://testserver"}
    done = client.put("/api/v1/rules/owner-equity", json={"entity_id": "acme", "kind": "contributions", "account_id": capital},
                      headers=headers)
    assert done.status_code == 200 and feed.rules(book="acme")["owner_equity"][0]["contributions"]["chosen"] == capital
    accounts = client.get("/api/v1/questions/choices?entity_id=personal&kind=bank").json()["accounts"]
    assert biz in {a["id"] for a in accounts} and not {a["id"] for a in accounts} & {"w1", "w2", "dw"}
    plaid.pages = [{"added": [company_in(), owner_out(),
                              tx("t-draw", "p-biz", "2026-03-31", 300, "Online transfer to owner", category="TRANSFER_OUT",
                                 detailed="TRANSFER_OUT_ACCOUNT_TRANSFER"),
                              tx("t-got", "p-chk", "2026-03-31", -300, "Online transfer from Acme", category="TRANSFER_IN",
                                 detailed="TRANSFER_IN_ACCOUNT_TRANSFER")], "next_cursor": "c1"}]
    feed.run()
    assert ("acme", "Capital", "-5000") in filed(ledger, "t-in")
    assert filed(ledger, "t-draw") == [("acme", "Acme checking", "-300"), ("acme", "Owner's draw", "300")]
    assert filed(ledger, "t-got") == [("personal", "Checking", "300"), ("personal", "Transfers with Acme", "-300")]
    feed.set_owner_equity("acme", "contributions", None)
    assert feed.rules(book="acme")["owner_equity"][0]["contributions"]["chosen"] is None
    assert balanced(ledger)


def test_a_split_rule_shares_out_a_bill_the_company_pays_for_its_owner(tmp_path):
    """The company pays a bill that is partly its owner's: every charge in the rule's range is shared out by weight, the
    owner's part as a distribution and as spending in the owner's books, in one entry, without asking although it is
    above the book's amount. Other amounts and refunds are asked; a charge the bank removes takes both sides."""
    ledger, plaid, feed, biz = owner_and_company(tmp_path)
    db = feed._open()
    with db:
        phone = feed._account(db, "acme", "expense", "category", "Telephone")
        feed._account(db, "acme", "equity", "distributions", "Owner's draw")
        payee = Payees(db, "test").ensure("Phone Co", "test")
        Payees(db, "test").add_alias(payee, "merchant", "m-phone", "test")
    db.close()
    bill = lambda tid, day, amount: tx(tid, "p-biz", day, amount, "PHONE CO 1", "Phone Co", entity="m-phone")
    plaid.pages = [{"added": [bill("t-first", "2026-03-30", 240)], "next_cursor": "c1"}]
    feed.run()
    feed.answer(rows(ledger, "SELECT question_id FROM bank_transactions WHERE id = 't-first'")[0]["question_id"],
                {"action": "payment", "category_id": phone, "always": True})
    feed.set_review_above("250", book="acme")
    parts = [{"category_id": phone, "weight": "60", "memo": "Office line"}, {"category_id": "fuel", "weight": "60"},
             {"category_id": "groceries", "weight": "120"}]
    for bad in (dict(parts=parts[:1]), dict(parts=[parts[0], {**parts[1], "weight": "0"}]), dict(parts=[parts[0], {**parts[1], "weight": "x"}]),
                dict(parts=parts, at_least="300", below="200"), dict(parts=[parts[0], {"category_id": biz, "weight": "1"}])):
        with pytest.raises(ValueError):
            feed.set_split_rule(payee, "acme", **bad)
    with pytest.raises(KeyError):
        feed.set_split_rule(payee, "acme", parts, books=["acme"])                    # the owner's book was not approved
    shown = feed.set_split_rule(payee, "acme", parts, "200", "300", example="240", dry_run=True)
    assert [x["amount"] for x in shown["example"]] == ["60", "60", "120"]
    assert [r["category_id"] for r in shown["replaces"]] == [phone]
    assert len(rows(ledger, "SELECT * FROM rules WHERE kind = 'bank_payee' AND params LIKE '%parts%'")) == 0
    rule = feed.set_split_rule(payee, "acme", parts, "200", "300", books=["acme", "personal"])
    assert len(rows(ledger, "SELECT * FROM rules WHERE kind = 'bank_payee'")) == 1    # the "always" rule is replaced
    listed = next(r for r in feed.rules(book="acme")["rules"] if r["id"] == rule["id"])
    assert listed["match"] == "Payee Phone Co, from $200.00 to under $300.00" and listed["action"] == "split"
    assert listed["target"] == "Telephone 25.0% · Auto:Fuel (Me) 25.0% · Groceries (Me) 50.0%"

    plaid.pages = [{"added": [bill("t-bill", "2026-04-01", 240), bill("t-next", "2026-04-02", 270.10), bill("t-phone", "2026-04-02", 999),
                              bill("t-case", "2026-04-03", 40), bill("t-back", "2026-04-03", -240)], "next_cursor": "c2"}]
    feed.run()
    assert [status_of(ledger, t) for t in ("t-bill", "t-next", "t-phone", "t-case", "t-back")] == [
        "posted", "posted", "question", "question", "question"]
    assert filed(ledger, "t-bill") == [
        ("acme", "Acme checking", "-240"), ("acme", "Owner's draw", "120"), ("acme", "Owner's draw", "60"), ("acme", "Telephone", "60"),
        ("personal", "Fuel", "60"), ("personal", "Groceries", "120"),
        ("personal", "Transfers with Acme", "-120"), ("personal", "Transfers with Acme", "-60")]
    assert sum(Decimal(a) for e, n, a in filed(ledger, "t-next") if e == "acme") == 0 and balanced(ledger)
    plaid.pages = [{"removed": [{"transaction_id": "t-bill", "account_id": "p-biz"}], "next_cursor": "c3"}]
    feed.run()
    assert rows(ledger, "SELECT status FROM entries WHERE external_id = 't-bill'")[0]["status"] == "void" and balanced(ledger)
    feed.remove_rule(rule["id"])
    assert not rows(ledger, "SELECT * FROM rules WHERE kind = 'bank_payee'")


def test_split_shares_always_add_up():
    parts = [{"category_id": str(i), "weight": w} for i, w in enumerate(("1", "1", "1"))]
    for total in ("0.01", "0.02", "10", "100", "99.97"):
        got = [Decimal(x["amount"]) for x in shares(parts, Decimal(total))]
        assert sum(got) == Decimal(total) and min(got) > 0
