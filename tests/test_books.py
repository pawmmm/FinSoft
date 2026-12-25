"""Books on the ledger of record: account groups, valuation, snapshots, registers, categories and Home
reports, on a small synthetic ledger (tests/ledger_fixture.py)."""

import json
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from finsoft.api import create_app
from finsoft.books.service import BooksService
from finsoft.books.settings import load_settings
from finsoft.books.valuation import split_by_chain
from finsoft.ledger import store
from finsoft.ledger.read import LedgerFile, Prices, Asset
from finsoft.ledger.store import Editor, Ledger, LedgerError, Line
from ledger_fixture import AS_OF, make_ledger
from finsoft.security.secrets import memory_secrets

LOCAL = ("127.0.0.1", 50000)

NET_WORTH = Decimal("421968.60")


@pytest.fixture
def ledger(tmp_path):
    return make_ledger(tmp_path / "ledger.sqlite")


@pytest.fixture
def books(ledger):
    return BooksService(LedgerFile(ledger), today=lambda: AS_OF)


def find(tree, account_id):
    for g in tree["groups"]:
        for s in g["subgroups"]:
            for a in s["accounts"]:
                if a["id"] == account_id:
                    return g["id"], s["id"], a
                for c in a.get("children") or []:
                    if c["id"] == account_id:
                        return g["id"], s["id"], c
    return None


def test_books_combine_entities_and_list_only_those_with_accounts(books):
    listed = {b["id"]: b for b in books.books()}
    assert listed["personal"]["owners"] == ["personal", "retirement"]
    assert set(listed) == {"personal", "acme"}                 # 'empty' has no accounts


def test_account_tree_groups_balances_and_crypto_wallet_rollup(books):
    tree = books.tree("personal")
    assert find(tree, "chk")[:2] == ("banking", "cash") and find(tree, "chk")[2]["balance"] == "4649.75"
    assert find(tree, "visa")[:2] == ("banking", "credit_cards")
    assert find(tree, "brk")[:2] == ("investments", "conventional") and find(tree, "brk")[2]["balance"] == "354.60"
    assert find(tree, "ira")[:2] == ("investments", "retirement")       # marked as a retirement account
    assert find(tree, "trust")[:2] == ("investments", "retirement")     # marked as a retirement account
    assert find(tree, "art")[:2] == ("investments", "unconventional")   # the account's own placement
    assert find(tree, "house")[:2] == ("property", "assets")
    assert find(tree, "mortgage")[:2] == ("property", "liabilities")
    assert find(tree, "ex")[:2] == ("investments", "crypto")
    assert find(tree, "old") is None                                   # closed with no balance
    rollup = find(tree, "rollup:crypto-wallets")[2]
    assert [c["id"] for c in rollup["children"]] == ["w1", "w2"]
    # 0.5 BTC × 70000 + 2 ETH × 2500; the unpriced coin is flagged, not valued
    assert rollup["balance"] == "40000.00" and rollup["unpriced"] == ["NOPE"]
    assert find(tree, "dw") is None                                    # the company's wallet is in its own books
    assert Decimal(tree["net_worth"]) == NET_WORTH



def test_an_account_with_a_parent_is_listed_under_it(ledger, books):
    """Accumulated depreciation under its equipment: one line at the net value, the two accounts as children; the
    net worth chart nets it with the equipment (never a liability)."""
    before = books.report("personal", "net-worth-by-month", months=1)["rows"][-1]
    db = store.connect(ledger)
    now = store.now()
    db.executemany("INSERT INTO accounts (id, entity_id, type, subtype, name, is_financial, parent_id, origin, created_at) "
                   "VALUES (?, 'personal', 'asset', 'asset', ?, 1, ?, 'manual', ?)",
                   [("equip", "Office equipment", None, now), ("equip_dep", "Office equipment — depreciation", "equip", now)])
    store.Ledger(db, "test").post(store.Entry("2026-01-05", "journal", "manual", [
        store.Line("equip", "1000", "USD", "1000"), store.Line("equip_dep", "-1000", "USD", "-1000"),
        store.Line("open_p", "0")]))
    db.commit()
    db.close()
    tree = BooksService(LedgerFile(ledger), today=lambda: AS_OF).tree("personal")
    where, sub, equip = find(tree, "equip")
    assert (where, sub) == ("property", "assets") and equip["balance"] == "0.00" and equip["own_balance"] == "1000.00"
    assert [(c["id"], c["balance"]) for c in equip["children"]] == [("equip_dep", "-1000.00")]
    assert [a["id"] for a in next(s for g in tree["groups"] for s in g["subgroups"] if s["id"] == "assets")["accounts"]].count("equip_dep") == 0
    assert Decimal(tree["net_worth"]) == NET_WORTH
    after = BooksService(LedgerFile(ledger), today=lambda: AS_OF).report("personal", "net-worth-by-month", months=1)["rows"][-1]
    assert after == before


def test_values_by_month_come_from_the_ledger(books):
    def check(ctx):
        assert ctx.months[0] == "2025-06-30" and ctx.months[-4:] == ["2025-12-31", "2026-01-31", "2026-02-28", AS_OF]
        w1 = {d: v.value for d, v in zip(ctx.months, ctx.monthly["w1"])}
        assert w1["2025-12-31"] == Decimal("0.4") * 90000      # a recorded price within 45 days
        assert w1["2026-02-28"] == Decimal("0.4") * 80000
        assert w1[AS_OF] == Decimal("0.5") * 70000
        assert ctx.monthly["w2"][ctx.months.index("2025-12-31")].unpriced == ("ETH", "NOPE")
    books.run("personal", check)
    rows = {r["month"]: r for r in books.report("personal", "net-worth-by-month", months=0)["rows"]}
    assert rows["2025-12"]["assets"] == "626000.00"           # house + 0.4 BTC (wallet) + 1 BTC (exchange)
    assert rows["2025-12"]["liabilities"] == "-201000.00"
    assert rows["2026-03"]["net_worth"] == books.tree("personal")["net_worth"]
    assert len(books.report("personal", "net-worth-by-month", months=2)["rows"]) == 2


def test_allocations_add_up_to_net_worth(books):
    buckets = {p["id"]: Decimal(p["amount"]) for p in books.report("personal", "assets-by-bucket")["parts"]}
    assert buckets["property_equity"] == 300000                       # house less its mortgage
    assert buckets["retirement"] == 6000 + 14
    assert sum(buckets.values()) == NET_WORTH
    classes = {p["id"]: Decimal(p["amount"]) for p in books.report("personal", "assets-by-class")["parts"]}
    assert classes["crypto"] == 35000 + 5000 + 70000 + 6000            # coins plus the bitcoin ETF
    assert classes["art"] == 2000
    assert classes["gold"] == 150                                      # gold trust by name; gold miners are stocks
    assert classes["stocks"] == 70 + 14 + 30
    assert classes["cash"] == Decimal("4649.75") - 300 + Decimal("104.60") - 1000 + Decimal("250.25")
    assert classes["real_estate"] == 300000                            # house less its mortgage (home equity)
    assert sum(classes.values()) == NET_WORTH


def test_vehicles_and_companies_are_other_property(ledger):
    """Real estate equity is real estate only; a vehicle (and its loan) and a company owned are other property, in
    both reports."""
    db = store.connect(ledger)
    now = store.now()
    db.execute("INSERT INTO accounts (id, entity_id, type, subtype, name, is_financial, origin, created_at) "
               "VALUES ('car', 'personal', 'asset', 'vehicle', 'Car', 1, 'manual', ?)", (now,))
    db.execute("INSERT INTO accounts (id, entity_id, type, subtype, name, is_financial, secured_by, origin, created_at) "
               "VALUES ('carloan', 'personal', 'liability', 'loan', 'Car loan', 1, 'car', 'manual', ?)", (now,))
    db.execute("INSERT INTO settings VALUES ('company_ownership', ?)", (json.dumps({"personal": {"acme": "1"}}),))
    store.Ledger(db, "test").post(store.Entry("2026-01-05", "opening", "manual", [
        store.Line("car", "30000", "USD", "30000"), store.Line("carloan", "-10000", "USD", "-10000"), store.Line("open_p", "-20000")]))
    db.commit()
    db.close()
    books = BooksService(LedgerFile(ledger), today=lambda: AS_OF)
    acme = Decimal(books.tree("acme")["net_worth"])
    buckets = {p["id"]: Decimal(p["amount"]) for p in books.report("personal", "assets-by-bucket")["parts"]}
    assert buckets["property_equity"] == 300000                       # the house only
    assert buckets["other_property"] == 20000 + acme                  # car less its loan, and the company
    classes = {p["id"]: Decimal(p["amount"]) for p in books.report("personal", "assets-by-class")["parts"]}
    assert "vehicles" not in classes and classes["other_property"] == 20000 + acme and classes["real_estate"] == 300000
    total = Decimal(books.tree("personal")["net_worth"])
    assert sum(buckets.values()) == total and sum(classes.values()) == total


def test_gold_held_as_property_is_gold_among_classes_and_other_property_among_groups(ledger):
    """Gold coins or bars in an account of kind gold sit under Property and count as other property among the groups,
    and as gold among the asset classes (beside gold ETFs)."""
    db = store.connect(ledger)
    db.execute("INSERT INTO accounts (id, entity_id, type, subtype, name, is_financial, origin, created_at) "
               "VALUES ('coins', 'personal', 'asset', 'gold', 'Gold coins', 1, 'manual', ?)", (store.now(),))
    store.Ledger(db, "test").post(store.Entry("2026-01-05", "opening", "manual", [
        store.Line("coins", "9000", "USD", "9000"), store.Line("open_p", "-9000")]))
    db.commit()
    db.close()
    books = BooksService(LedgerFile(ledger), today=lambda: AS_OF)
    assert find(books.tree("personal"), "coins")[0:2] == ("property", "assets")
    buckets = {p["id"]: Decimal(p["amount"]) for p in books.report("personal", "assets-by-bucket")["parts"]}
    assert buckets["property_equity"] == 300000 and buckets["other_property"] == 9000
    classes = {p["id"]: Decimal(p["amount"]) for p in books.report("personal", "assets-by-class")["parts"]}
    assert classes["gold"] == 150 + 9000 and classes["real_estate"] == 300000 and not classes.get("other_property")
    total = Decimal(books.tree("personal")["net_worth"])
    assert sum(buckets.values()) == total and sum(classes.values()) == total

def test_income_vs_expenses_by_month(books):
    rows = {r["month"]: r for r in books.report("personal", "income-vs-expenses", months=3)["rows"]}
    assert rows["2026-01"] == {"month": "2026-01", "income": "5000.00", "expenses": "120.00", "net": "4880.00"}
    assert rows["2026-02"]["income"] == "4.50" and rows["2026-02"]["expenses"] == "280.00"   # a refund reduces spending
    assert rows["2026-03"]["income"] == "0.00"                         # crypto rewards are not a category


def test_what_changed_net_worth(books):
    """Income, expenses, each asset class's market change and transfers add up to the change in net worth."""
    report = books.report("personal", "net-worth-drivers")
    periods = {p["id"]: p for p in report["periods"]}
    assert list(periods) == ["1d", "7d", "1m", "3m", "6m", "12m"]
    assert periods["1d"]["start"] == "2026-03-30" and periods["7d"]["start"] == "2026-03-24"
    assert periods["1m"]["start"] == "2026-02-28" and periods["12m"]["start"] == "2025-03-31"
    assert periods["1m"]["end_net_worth"] == books.tree("personal")["net_worth"]
    for p in periods.values():
        assert sum(Decimal(d["amount"]) for d in p["drivers"]) == Decimal(p["change"])
        assert Decimal(p["end_net_worth"]) - Decimal(p["start_net_worth"]) == Decimal(p["change"])
        amounts = [abs(Decimal(d["amount"])) for d in p["drivers"]]
        assert amounts == sorted(amounts, reverse=True)
    q = {d["id"]: Decimal(d["amount"]) for d in periods["3m"]["drivers"]}
    assert q["income"] == Decimal("11004.50")                 # salary, dividend and crypto rewards; refunds reduce spending
    assert q["expenses"] == -400
    assert q["stocks"] == 10 * 2 + 2 * 2                      # ACME 5 → 7 in two accounts; GDX has a price only at the end
    assert "real_estate" not in q and "cash" not in q          # bank moves are income, spending or transfers, not market change
    m = {d["id"]: Decimal(d["amount"]) for d in periods["1m"]["drivers"]}
    assert m["income"] == 6000 and "expenses" not in m and "gold" not in m
    assert m["crypto"] == Decimal("1.4") * (70000 - 80000) + 2 * (2500 - 2000)   # coins held; rewards and the ETF priced only at the end
    assert m["other"] == 6000 + 150 + 30 + 1000               # the ETFs coming into view, and rewards worth more than posted


def test_top_expense_categories(books):
    periods = {p["id"]: p for p in books.report("personal", "top-expenses")["periods"]}
    q = periods["3m"]
    assert q["total"] == "400.00"
    assert [(r["id"], r["category"], r["amount"], r["share"]) for r in q["categories"]] == [
        ("auto", "Auto", "300.00", "75.00"), ("groceries", "Groceries", "100.00", "25.00")]   # fuel counts under auto
    assert periods["1m"]["categories"] == [] and periods["1m"]["total"] == "0.00"
    assert periods["7d"]["start"] == "2026-03-24" and periods["1d"]["total"] == "0.00"


def test_categories_by_book_and_year(books):
    cats = books.categories("personal", "2026")
    assert cats["years"] == ["2026"]
    assert cats["income"]["total"] == "11004.50" and cats["expenses"]["total"] == "400.00" and cats["net"] == "10604.50"
    assert [(r["category"], r["amount"], r["system"]) for r in cats["income"]["rows"]] == [
        ("Crypto rewards and staking", "6000.00", True), ("Salary", "5000.00", False), ("Dividend income", "4.50", False)]
    auto, groceries = cats["expenses"]["rows"]
    assert (auto["category"], auto["amount"], auto["share"], auto["id"]) == ("Auto", "300.00", "75.00", "auto")
    assert auto["subcategories"] == [{"category": "Auto:Fuel", "id": "fuel", "name": "Fuel", "amount": "300.00", "fixed": False, "system": False, "catch_all": False}]
    assert (groceries["amount"], groceries["subcategories"]) == ("100.00", [])
    assert books.categories("personal", "2025")["income"]["rows"] == []
    assert books.categories("acme")["income"]["total"] == "0.00"


def test_snapshots_for_rollups_and_accounts(books):
    snap = books.snapshot("personal", "rollup:crypto-wallets")
    holdings = {h["asset_id"]: h for h in snap["holdings"]}
    assert holdings["BTC"]["units"] == "0.5" and holdings["BTC"]["basis"] == "10000.00" and holdings["BTC"]["gain"] == "25000.00"
    assert holdings["BTC"]["gain_pct"] == "250.00" and holdings["NOPE"]["gain_pct"] is None
    assert holdings["BTC"]["chains"] == [{"chain": "bitcoin", "units": "0.5", "value": "35000.00"}]
    assert holdings["ETH"]["chains"] is None                          # no chain recorded for its movements
    assert holdings["NOPE"]["value"] is None and snap["unpriced"] == ["NOPE"]
    assert [m["id"] for m in snap["members"]] == ["w1", "w2"]
    assert snap["members"][0]["addresses"] == [{"address": "0xabc", "networks": ["ethereum", "polygon"]},
                                               {"address": "bc1q", "networks": ["bitcoin"]}]
    ira = books.snapshot("personal", "ira")
    assert ira["account"]["register"] == "/b/personal/accounts/ira/register"
    assert ira["holdings"][0]["basis"] == "4500.00" and ira["holdings"][0]["asset_class"] == "crypto"
    assert ira["data_through"] == "2026-01-05"
    ex = books.snapshot("personal", "ex")
    assert {h["asset_id"]: h["basis"] for h in ex["holdings"]} == {"BTC": None, "USD": None}   # lot cost unknown
    assert {h["asset_id"]: h["gain_pct"] for h in ex["holdings"]} == {"BTC": None, "USD": None}
    assert books.snapshot("personal", "chk")["history"][0]["day"] == "2026-01-31"
    with pytest.raises(KeyError):
        books.snapshot("personal", "dw")                               # another book's account


def test_prices_by_grade_and_age():
    btc, sec, usdc = Asset("BTC", "crypto", "BTC", None), Asset("S", "security", "S", None), Asset("USDC", "crypto", "USDC", None)
    p = Prices([("BTC", "2026-01-01T23:59:59Z", "10", "Ex", "market"), ("BTC", "2025-10-01T23:59:59Z", "5", "Llama", "valuation"),
                ("BTC", "2026-03-01T23:59:59Z", "7", "earlier program", "recorded"), ("S", "2020-01-01T23:59:59Z", "3", "b", "market")])
    assert p.price(btc, "2026-01-10")[:2] == (10, "2026-01-01")          # a close up to 9 days old
    assert p.price(btc, "2026-01-11")[:2] == (5, "2025-10-01")           # then a valuation price up to 179 days old
    assert p.price(btc, "2026-03-29")[0] == 5
    assert p.price(btc, "2026-03-30")[:3] == (7, "2026-03-01", "earlier program")   # then a recorded price up to 45 days old
    assert p.price(btc, "2026-04-16") == (None, None, None)
    assert p.price(sec, "2026-01-01")[0] == 3                            # securities: the latest price, any age
    assert p.price(usdc, "2026-01-01")[0] == 1


def test_settings_and_book_edits(ledger, books):
    with pytest.raises(ValueError):
        load_settings({"no_such_setting": 1})
    db = store.connect(ledger)
    db.execute("INSERT INTO settings VALUES ('books_view', ?)", (json.dumps({"roll_up_crypto_wallets": False}),))
    db.execute("INSERT INTO audit_log (at, actor, action) VALUES ('x', 'test', 'setting')")
    db.commit()
    assert find(books.tree("personal"), "rollup:crypto-wallets") is None and find(books.tree("personal"), "w1")
    editor = Editor(ledger)
    editor.update_book("personal", name="Household", entities=["personal"])
    assert {b["id"]: (b["name"], b["owners"]) for b in books.books()}["personal"] == ("Household", ["personal"])
    assert find(books.tree("personal"), "trust") is None
    with pytest.raises(LedgerError):
        editor.update_book("personal", entities=["ghost"])
    with pytest.raises(KeyError):
        editor.update_book("nope", name="x")


def test_http_routes_registers_and_renames(tmp_path, ledger):
    client = TestClient(create_app(tmp_path, ingestion_database=tmp_path / "i.sqlite", run_worker=False, secrets=memory_secrets(),
                                   ledger_path=ledger), client=LOCAL)
    assert [b["id"] for b in client.get("/api/v1/books").json()["books"]] == ["personal", "acme"]
    assert client.get("/api/v1/books/nobody/accounts").status_code == 404
    assert client.get("/api/v1/books/personal/accounts/rollup:crypto-wallets/snapshot").status_code == 200
    assert client.get("/api/v1/books/personal/accounts/bad%20id/snapshot").status_code == 422
    assert client.get("/api/v1/books/personal/reports/assets-by-class").json()["id"] == "assets-by-class"
    assert client.get("/api/v1/books/personal/reports/unknown").status_code == 404
    assert client.get("/api/v1/books/personal/categories?year=2026").json()["income"]["total"] == "11004.50"
    reg = client.get("/api/v1/ledger/accounts/chk/transactions").json()
    assert reg["total"] == 4 and [t["occurred_on"] for t in reg["transactions"]] == ["2026-03-11", "2026-02-03", "2026-01-20", "2026-01-15"]
    legs = {t["occurred_on"]: t["legs"][0] for t in reg["transactions"]}
    assert legs["2026-03-11"]["transfer_account"] == "Kraken" and legs["2026-03-11"]["category"] is None
    assert legs["2026-01-15"]["category"] == "Salary" and legs["2026-01-15"]["amount_usd"] == "5000"
    assert client.get("/api/v1/ledger/accounts/chk/transactions?search=Market").json()["total"] == 2
    assert client.get("/api/v1/ledger/accounts/salary/transactions").status_code == 404     # not a financial account
    url = "/api/v1/ledger/accounts/chk/name"
    assert client.post(url, json={"name": "Everyday"}).status_code == 403                  # no session token
    headers = {"X-Finsoft-Token": client.get("/api/v1/session").json()["token"], "Origin": "http://testserver"}
    assert client.post(url, json={"name": "  Everyday   checking "}, headers=headers).json() == {"id": "chk", "name": "Everyday checking"}
    assert find(client.get("/api/v1/books/personal/accounts").json(), "chk")[2]["name"] == "Everyday checking"
    assert client.post(url, json={"name": ""}, headers=headers).status_code == 422
    assert client.post(url, json={"name": "Brokerage"}, headers=headers).status_code == 422        # another asset account's name
    assert client.post("/api/v1/ledger/accounts/groceries/name", json={"name": "Food"}, headers=headers).status_code == 200
    assert [r["category"] for r in client.get("/api/v1/books/personal/categories?year=2026").json()["expenses"]["rows"]] == ["Auto", "Food"]
    assert client.post("/api/v1/ledger/accounts/nope/name", json={"name": "x"}, headers=headers).status_code == 404
    assert client.put("/api/v1/books/personal", json={"name": "Home"}, headers=headers).status_code == 200
    db = store.connect(ledger, readonly=True)
    assert [r[0] for r in db.execute("SELECT action FROM audit_log WHERE actor = 'owner' ORDER BY id")] == ["rename", "rename", "update_book"]


def test_split_by_chain():
    D = Decimal
    assert split_by_chain(D("1"), [("ethereum", D("1"))]) == [("ethereum", D("1"))]
    assert split_by_chain(D("2"), [("ethereum", D("1")), ("base", D("1"))]) == [("ethereum", D("1")), ("base", D("1"))]
    assert split_by_chain(D("3"), [("ethereum", D("1")), ("base", D("1"))]) == [
        ("ethereum", D("1")), ("base", D("1")), (None, D("1"))]
    assert split_by_chain(D("1"), [("ethereum", D("1")), ("base", D("1"))]) == [(None, D("1"))]


def test_a_company_the_owners_own_counts_under_property(ledger):
    """Setting company_ownership: the owners' share of a company's net worth is one Property account of their book,
    month by month too; the company's own book is unchanged."""
    db = store.connect(ledger)
    db.execute("INSERT INTO settings VALUES ('company_ownership', ?)", (json.dumps({"personal": {"acme": "0.5"}}),))
    db.commit()
    db.close()
    books = BooksService(LedgerFile(ledger), today=lambda: AS_OF)
    acme = Decimal(books.tree("acme")["net_worth"])
    assert acme != 0
    tree = books.tree("personal")
    where, sub, company = find(tree, "company:acme")
    assert (where, sub) == ("property", "assets") and Decimal(company["balance"]) == acme / 2
    assert Decimal(tree["net_worth"]) == NET_WORTH + acme / 2
    snap = books.snapshot("personal", "company:acme")
    assert snap["account"]["register"] is None and snap["account"]["company_book"] == "acme"
    assert books.report("personal", "net-worth-by-month", months=1)["rows"][-1]["net_worth"] == tree["net_worth"]
    assert Decimal(books.tree("acme")["net_worth"]) == acme


def test_home_sections_per_book(ledger, tmp_path):
    """Each book's Home page sections are its own (ledger setting home_widgets); null returns the default."""
    client = TestClient(create_app(tmp_path, ingestion_database=tmp_path / "i.sqlite", run_worker=False, secrets=memory_secrets(),
                                   ledger_path=ledger), client=LOCAL)
    headers = {"X-Finsoft-Token": client.get("/api/v1/session").json()["token"], "Origin": "http://testserver"}
    assert client.get("/api/v1/books/acme/home").json() == {"widgets": None}
    done = client.put("/api/v1/books/acme/home", json={"widgets": ["net-worth", "accounts"]}, headers=headers)
    assert done.status_code == 200 and done.json()["widgets"] == ["net-worth", "accounts"]
    assert client.get("/api/v1/books/acme/home").json() == {"widgets": ["net-worth", "accounts"]}
    assert client.get("/api/v1/books/personal/home").json() == {"widgets": None}          # other books keep theirs
    assert client.put("/api/v1/books/acme/home", json={"widgets": ["x", "x"]}, headers=headers).status_code == 422
    assert client.put("/api/v1/books/acme/home", json={"widgets": ["<b>"]}, headers=headers).status_code == 422
    assert client.put("/api/v1/books/nope/home", json={"widgets": []}, headers=headers).status_code == 404
    assert client.get("/api/v1/books/nope/home").status_code == 404
    assert client.put("/api/v1/books/acme/home", json={"widgets": None}, headers=headers).status_code == 200
    assert client.get("/api/v1/books/acme/home").json() == {"widgets": None}


def test_saved_reports_add_up_the_chosen_categories(ledger, tmp_path):
    """A saved report is a title and categories (ledger setting saved_reports, logged): income vs. expenses kept to
    them — a top-level category with its sub-categories, a sub-category alone."""
    import sqlite3
    client = TestClient(create_app(tmp_path, ingestion_database=tmp_path / "i.sqlite", run_worker=False, secrets=memory_secrets(),
                                   ledger_path=ledger), client=LOCAL)
    headers = {"X-Finsoft-Token": client.get("/api/v1/session").json()["token"], "Origin": "http://testserver"}
    base = "/api/v1/books/personal/saved-reports"
    assert client.get(base).json() == {"reports": []}
    made = client.post(base, json={"title": "  Car   costs ", "categories": ["fuel", "groceries", "fuel"]}, headers=headers)
    assert made.status_code == 200
    report = made.json()
    assert (report["title"], report["categories"]) == ("Car costs", ["fuel", "groceries"])
    assert client.get(base).json() == {"reports": [report]}
    assert client.get("/api/v1/books/acme/saved-reports").json() == {"reports": []}        # each book keeps its own
    period = "start=2026-01-01&end=2026-02-28"
    out = client.get(f"{base}/{report['id']}?{period}").json()
    assert (out["title"], out["expenses"]["total"], out["income"]["total"], out["net"]) == ("Car costs", "400.00", "0.00", "-400.00")
    assert [(r["category"], r["amount"], r["accounts"], r["share"], [s["id"] for s in r["subcategories"]])
            for r in out["expenses"]["rows"]] == [("Auto", "300.00", ["fuel"], "75.00", ["fuel"]),
                                                  ("Groceries", "100.00", ["groceries"], "25.00", [])]
    assert out["categories"] == [{"id": "fuel", "category": "Auto:Fuel"}, {"id": "groceries", "category": "Groceries"}]
    assert all(r["included"] for r in out["expenses"]["rows"]) and out["exclude"] == []
    assert (out["months"], out["expenses"]["per_month"], out["income"]["per_month"], out["net_per_month"]) == (
        "2.00", "200.00", "0.00", "-200.00")
    from finsoft.books.statements import months_in
    assert months_in("2026-01-01", "2026-12-04") == 11 + Decimal(4) / 31
    assert months_in("2026-01-16", "2026-02-14") == Decimal(16) / 31 + Decimal(14) / 28
    assert months_in("2026-03-05", "2026-03-05") == Decimal(1) / 31
    # parts turned off for a view are still listed, but left out of the totals and shares
    off = client.get(f"{base}/{report['id']}?{period}&exclude=groceries").json()
    assert (off["expenses"]["total"], off["net"]) == ("300.00", "-300.00")
    assert off["expenses"]["per_month"] == "150.00"                                      # of what is counted
    assert [(r["category"], r["per_month"]) for r in off["expenses"]["rows"]] == [("Auto", "150.00"), ("Groceries", "50.00")]
    assert off["expenses"]["rows"][0]["subcategories"][0]["per_month"] == "150.00"
    assert (off["expenses"]["per_year"], off["expenses"]["rows"][1]["per_year"], off["net_per_year"]) == ("1800.00", "600.00", "-1800.00")
    ytd = client.get(f"{base}/{report['id']}?start=2026-01-01&end=2026-12-04").json()
    assert ytd["months_exact"] == "11.129032258065" and ytd["months"] == "11.13"
    months = 11 + Decimal(4) / 31                                             # twelve months of it, not 12 × a rounded month
    assert ytd["expenses"]["per_year"] == f"{(Decimal(ytd['expenses']['total']) * 12 / months).quantize(Decimal('0.01'))}"
    assert [(r["category"], r["amount"], r["full"], r["included"], r["share"]) for r in off["expenses"]["rows"]] == [
        ("Auto", "300.00", "300.00", True, "100.00"), ("Groceries", "100.00", "100.00", False, None)]
    sub_off = client.get(f"{base}/{report['id']}?{period}&exclude=fuel").json()
    auto = sub_off["expenses"]["rows"][0]
    assert (auto["category"], auto["amount"], auto["full"], auto["included"], auto["subcategories"][0]["included"]) == (
        "Auto", "0.00", "300.00", True, False)
    assert sub_off["expenses"]["total"] == "100.00"
    assert client.get(f"{base}/{report['id']}?{period}&exclude=a%20b").status_code == 422
    whole = client.put(f"{base}/{report['id']}", json={"title": "Car costs", "categories": ["auto", "salary"]}, headers=headers)
    assert whole.status_code == 200 and whole.json()["id"] == report["id"]
    out = client.get(f"{base}/{report['id']}?{period}").json()
    assert [(r["category"], r["amount"]) for r in out["expenses"]["rows"]] == [("Auto", "300.00")]        # with its sub-categories
    own = client.get(f"{base}/{report['id']}?{period}&exclude=auto:own&exclude=salary").json()
    assert own["expenses"]["total"] == "300.00" and own["expenses"]["rows"][0]["own_included"] is False   # nothing on Auto itself
    assert (own["income"]["total"], own["income"]["rows"][0]["included"]) == ("0.00", False)
    assert [(r["category"], r["amount"]) for r in out["income"]["rows"]] == [("Salary", "5000.00")]
    for bad in ({"title": "", "categories": ["fuel"]}, {"title": "X", "categories": []}, {"title": "X", "categories": ["chk"]},
                {"title": "X", "categories": ["nope"]}, {"title": "car COSTS", "categories": ["fuel"]}, {"title": "X", "categories": ["a b"]}):
        assert client.post(base, json=bad, headers=headers).status_code == 422, bad
    assert client.post("/api/v1/books/acme/saved-reports", json={"title": "X", "categories": ["fuel"]}, headers=headers).status_code == 422
    assert client.post(base, json={"title": "X", "categories": ["fuel"]}).status_code in (401, 403)       # writes need the token
    assert client.put(f"{base}/r_nope", json={"title": "X", "categories": ["fuel"]}, headers=headers).status_code == 404
    assert client.get(f"{base}/r_nope?{period}").status_code == 404
    assert client.get(f"{base}/{report['id']}?start=2026-03-01&end=2026-01-01").status_code == 422
    assert client.get("/api/v1/books/nope/saved-reports").status_code == 404
    assert client.delete(f"{base}/{report['id']}", headers=headers).json() == {"id": report["id"], "deleted": True}
    assert client.get(base).json() == {"reports": []}
    assert client.delete(f"{base}/{report['id']}", headers=headers).status_code == 404
    db = sqlite3.connect(ledger)
    logged = [json.loads(d) for (d,) in db.execute("SELECT detail FROM audit_log WHERE action = 'saved_report' ORDER BY rowid")]
    assert [(d["from"] or {}).get("title") for d in logged] == [None, "Car costs", "Car costs"] and logged[-1]["to"] is None


def test_categories_fold_gains_under_income(ledger, books):
    import sqlite3
    db = sqlite3.connect(ledger)
    now = store.now()
    db.executemany("INSERT INTO accounts (id, entity_id, type, subtype, name, origin, created_at) VALUES (?,?,?,?,?,'manual',?)", [
        ("lt", "personal", "income", "realized_gain", "Realized gain/loss — long term", now),
        ("st", "personal", "income", "realized_gain", "Realized gain/loss — short term", now),
        ("rg", "personal", "income", "retirement_gain", "Retirement account gains and losses", now),
        ("eqg", "personal", "equity", "equity", "Test equity", now)])
    db.execute("INSERT INTO entries (id, occurred_on, kind, origin, created_at) VALUES ('eg', '2026-02-01', 'journal', 'manual', ?)", (now,))
    db.executemany("INSERT INTO lines (id, entry_id, account_id, amount, position) VALUES (?,?,?,?,?)", [
        ("g1", "eg", "lt", "-150", 0), ("g2", "eg", "st", "40", 1), ("g3", "eg", "rg", "-20", 2), ("g4", "eg", "eqg", "130", 3)])
    db.commit()
    db.close()
    cats = books.categories("personal", "2026")
    assert cats["income"]["total"] == "11134.50" and cats["net"] == "10734.50"     # 11,004.50 + 130.00 of gains
    rows = {r["category"]: r for r in cats["income"]["rows"]}
    capital = rows["Capital gains"]
    assert (capital["id"], capital["amount"], capital["fixed"]) == (None, "110.00", True)
    assert [(s["name"], s["amount"], s["system"]) for s in capital["subcategories"]] == [
        ("Realized gain/loss — long term", "150.00", True), ("Realized gain/loss — short term", "-40.00", True)]
    assert (rows["Retirement account gains and losses"]["amount"], rows["Retirement account gains and losses"]["system"]) == ("20.00", True)
    assert "Capital gains" not in {r["category"] for r in books.categories("personal", "2025")["income"]["rows"]}


def company_activity(ledger):
    """Acme's year: sales, cost of goods sold, expenses with a sub-account, other income and expenses, a crypto sale,
    equipment with depreciation, a category that nets to nothing, and income of an earlier year."""
    db = store.connect(ledger)
    now = store.now()
    db.executemany("INSERT INTO accounts (id, entity_id, type, subtype, name, parent_id, is_financial, report_line, origin, created_at) "
                   "VALUES (?,?,?,?,?,?,?,?,'manual',?)", [a + (now,) for a in [
                       ("a_bank", "acme", "asset", "bank", "Operating", None, 1, None),
                       ("a_card", "acme", "liability", "credit_card", "Card", None, 1, None),
                       ("a_equip", "acme", "asset", "asset", "Equipment", None, 1, None),
                       ("a_accum", "acme", "asset", "asset", "Accumulated depreciation", "a_equip", 1, None),
                       ("a_capital", "acme", "equity", "contributions", "Capital", None, 0, None),
                       ("a_re", "acme", "equity", "retained_earnings", "Retained Earnings", None, 0, None),
                       ("a_sales", "acme", "income", "category", "Sales", None, 0, None),
                       ("a_interest", "acme", "income", "category", "Interest", None, 0, "other_income"),
                       ("a_gain", "acme", "income", "realized_gain", "Realized gain/loss — long term", None, 0, None),
                       ("a_cogs", "acme", "expense", "category", "Materials", None, 0, "cogs"),
                       ("a_rent", "acme", "expense", "category", "Rent", None, 0, None),
                       ("a_prof", "acme", "expense", "category", "Professional Fees", None, 0, None),
                       ("a_acct", "acme", "expense", "category", "Accounting Fees", "a_prof", 0, None),
                       ("a_misc", "acme", "expense", "category", "Misc", None, 0, None),
                       ("a_dep", "acme", "expense", "category", "Depreciation", None, 0, "other_expense")]])
    db.commit()
    L = Ledger(db, actor="fixture")
    usd = lambda acct, amt: Line(acct, amt, "USD", amt)
    post = lambda day, lines, **kw: L.post(store.Entry(day, "journal", "manual", lines, **kw))
    post("2025-06-01", [usd("a_bank", "1000"), Line("a_sales", "-1000")], payee="Client B")
    post("2026-01-02", [usd("a_bank", "10000"), Line("a_capital", "-10000")])
    post("2026-01-10", [usd("a_equip", "2000"), usd("a_bank", "-2000")], payee="Machines Inc")
    post("2026-02-01", [usd("a_bank", "5000"), Line("a_sales", "-5000")], payee="Client A")
    post("2026-02-02", [usd("a_card", "-1200"), Line("a_cogs", "1200")], payee="Supplier")
    post("2026-02-03", [usd("a_bank", "-500"), Line("a_rent", "500")], payee="Landlord")
    post("2026-02-04", [usd("a_bank", "-300"), Line("a_acct", "300")], payee="CPA")
    post("2026-02-05", [usd("a_bank", "10"), Line("a_interest", "-10")], payee="Bank")
    sale = post("2026-02-06", [Line("dw", "-100", "ETH", "-1", network="ethereum"), usd("a_bank", "150"), Line("a_gain", "-50")])
    post("2026-03-01", [usd("a_accum", "-400"), Line("a_dep", "400")])
    post("2026-03-05", [usd("a_bank", "-50"), Line("a_misc", "50")], payee="Shop")
    post("2026-03-06", [usd("a_bank", "50"), Line("a_misc", "-50")], payee="Shop")
    db.execute("INSERT INTO reliefs (id, entry_id, account_id, asset_id, quantity, acquired_on, cost, proceeds, term, kind, method, "
               "identified_at) VALUES ('r1', ?, 'dw', 'ETH', '1', '2022-01-01', '100', '150', 'long', 'sale', 'lowest_gain', ?)",
               (sale, now))
    db.commit()
    db.close()


def test_income_expense_for_a_period_with_payees_and_transactions(books, ledger):
    ie = books.income_expense("personal", "2026-01-01", "2026-02-28")
    assert (ie["start"], ie["end"], ie["income"]["total"], ie["expenses"]["total"], ie["net"]) == (
        "2026-01-01", "2026-02-28", "5004.50", "400.00", "4604.50")
    assert [(r["category"], r["amount"], r["accounts"]) for r in ie["expenses"]["rows"]] == [
        ("Auto", "300.00", ["fuel"]), ("Groceries", "100.00", ["groceries"])]
    assert books.income_expense("personal", "2026-02-01", "2026-02-28")["expenses"]["rows"][1]["amount"] == "-20.00"   # a refund
    assert [r["category"] for r in books.income_expense("personal", "2026-01-01", "2026-02-28")["income"]["rows"]] == [
        "Salary", "Dividend income"]                           # crypto rewards: nothing in the period, not listed
    groups = books.category_groups("personal", ["groceries"], "2026-01-01", "2026-02-28")
    assert groups["by"] == "payee" and groups["groups"] == [
        {"key": "Market", "amount": "100.00", "count": 2, "first": "2026-01-20", "last": "2026-02-03"}]
    tx = books.category_transactions("personal", ["groceries"], "2026-01-01", "2026-02-28", "Market")
    assert [(t["date"], t["amount"], t["accounts"], t["account_id"], t["category"]) for t in tx["transactions"]] == [
        ("2026-01-20", "120.00", "Checking", "chk", "Groceries"), ("2026-02-03", "-20.00", "Checking", "chk", "Groceries")]
    income = books.category_groups("personal", ["salary", "divs"], "2026-01-01", "2026-03-31")["groups"]
    assert [(g["key"], g["amount"]) for g in income] == [("Employer", "5000.00"), (None, "4.50")]     # income is positive
    blank = books.category_transactions("personal", ["divs"], "2026-01-01", "2026-03-31", blank=True)
    assert [(t["date"], t["amount"], t["account_id"]) for t in blank["transactions"]] == [("2026-02-07", "4.50", "brk")]
    assert books.category_transactions("personal", ["fuel"], "2026-01-01", "2026-03-31", "Gas")["transactions"][0]["category"] == "Auto:Fuel"
    for bad in (["chk"], ["nope"], []):                        # not an income or expense account of the book
        with pytest.raises(KeyError):
            books.category_groups("personal", bad, "2026-01-01", "2026-03-31")
    with pytest.raises(ValueError):
        books.income_expense("personal", "2026-03-01", "2026-02-01")
    # capital gains open to the assets sold; a category that nets to nothing is not listed
    company_activity(ledger)
    acme = books.income_expense("acme", "2026-01-01", "2026-03-31")
    assert "Misc" not in [r["category"] for r in acme["expenses"]["rows"]]
    gains = next(r for r in acme["income"]["rows"] if r["category"] == "Capital gains")
    by_asset = books.category_groups("acme", gains["accounts"], "2026-01-01", "2026-03-31")
    assert by_asset["by"] == "asset" and [(g["key"], g["amount"], g["count"]) for g in by_asset["groups"]] == [("ETH", "50.00", 1)]
    sold = books.category_transactions("acme", gains["accounts"], "2026-01-01", "2026-03-31", "ETH")["transactions"]
    assert [(t["date"], t["amount"], t["account_id"], t["assets"]) for t in sold] == [("2026-02-06", "50.00", "dw", "ETH")]
    assert books.category_groups("acme", ["a_misc"], "2026-01-01", "2026-03-31")["groups"] == []
    assert [t["amount"] for t in books.category_transactions("acme", ["a_misc"], "2026-01-01", "2026-03-31", "Shop")["transactions"]] == [
        "50.00", "-50.00"]                                     # a transaction of $0.00 is not listed; these are not


def flat(rows, depth=0):
    for r in rows:
        yield depth, r["name"], r["amount"], r.get("own")
        yield from flat(r.get("children", []), depth + 1)


def test_profit_and_loss_in_sections(books, ledger):
    company_activity(ledger)
    pl = books.profit_and_loss("acme", "2026-01-01", "2026-03-31")
    blocks = [(b["kind"], b["name"], b.get("total") or b.get("amount")) for b in pl["blocks"]]
    assert blocks == [
        ("section", "Income", "5000.00"), ("section", "Cost of Goods Sold", "1200.00"), ("subtotal", "Gross Profit", "3800.00"),
        ("section", "Expenses", "800.00"), ("subtotal", "Net Operating Income", "3000.00"),
        ("section", "Other Income", "60.00"), ("section", "Other Expenses", "400.00"),
        ("subtotal", "Net Other Income", "-340.00"), ("subtotal", "Net Income", "2660.00")]
    sections = {b["id"]: b for b in pl["blocks"] if b["kind"] == "section"}
    assert list(flat(sections["expense"]["rows"])) == [                 # alphabetical; Misc nets to nothing
        (0, "Professional Fees", "300.00", None), (1, "Accounting Fees", "300.00", None), (0, "Rent", "500.00", None)]
    assert sections["expense"]["rows"][0]["accounts"] == ["a_prof", "a_acct"]
    assert [r["name"] for r in sections["other_income"]["rows"]] == ["Interest", "Realized gain/loss — long term"]
    assert (pl["income"], pl["expenses"], pl["net_income"]) == ("5060.00", "2400.00", "2660.00")
    personal = books.profit_and_loss("personal", "2026-01-01", "2026-03-31")    # no cost of goods sold or other lines
    assert [b["name"] for b in personal["blocks"]] == ["Income", "Expenses", "Net Income"]
    assert personal["net_income"] == "10604.50"


def tree_lines(nodes, depth=0):
    for n in nodes:
        yield depth, n["name"], n["total"]
        yield from tree_lines(n.get("children", []), depth + 1)
        for depth_, name, amount, _ in flat(n.get("accounts", []), depth + 1):
            yield depth_, name, amount


def test_balance_sheet_at_book_value(books, ledger):
    company_activity(ledger)
    sheet = books.balance_sheet("acme", "2026-03-31")
    assert list(tree_lines(sheet["tree"])) == [
        (0, "Assets", "14960.00"),
        (1, "Current Assets", "13360.00"), (2, "Bank Accounts", "13360.00"), (3, "Operating", "13360.00"),
        (1, "Fixed Assets", "1600.00"), (2, "Equipment", "1600.00"), (3, "Accumulated depreciation", "-400.00"),
        (0, "Liabilities and Equity", "14960.00"),
        (1, "Liabilities", "1200.00"), (2, "Current Liabilities", "1200.00"), (3, "Credit Cards", "1200.00"), (4, "Card", "1200.00"),
        (1, "Equity", "13760.00"), (2, "Capital", "10000.00"), (2, "Opening balance", "100.00"),
        (2, "Retained Earnings", "1000.00"), (2, "Net Income", "2660.00")]
    equipment = sheet["tree"][0]["children"][1]["accounts"][0]
    assert (equipment["own"], equipment["financial"]) == ("2000.00", True)        # the wallet's ETH is sold: not listed
    assert (sheet["total_assets"], sheet["total_liabilities"], sheet["total_equity"], sheet["total_liabilities_and_equity"],
            sheet["balanced"]) == ("14960.00", "1200.00", "13760.00", "14960.00", True)
    # a fiscal year that starts in March: January and February's income is earlier years' retained earnings
    db = store.connect(ledger)
    db.execute("UPDATE entities SET fiscal_year_start = '03-01' WHERE id = 'acme'")
    db.commit()
    db.close()
    equity = {r["name"]: r["amount"] for r in books.balance_sheet("acme", "2026-03-31")["tree"][1]["children"][1]["accounts"]}
    assert (equity["Retained Earnings"], equity["Net Income"]) == ("4060.00", "-400.00")
    before = books.balance_sheet("acme", "2025-12-31")
    assert before["balanced"] and before["total_assets"] == "1100.00"
    personal = books.balance_sheet("personal", "2026-03-31")
    assert personal["balanced"] and personal["total_assets"] == "523795.60"


def test_balance_sheet_totals_count_accounts_too_small_to_show(books, ledger):
    """Accounts under half a cent are left out of the rows, but their amounts still add up: two wallets of $0.004
    are $0.008 of assets, which shows as $0.01 — matching the $0.008 of capital on the other side."""
    company_activity(ledger)
    db = store.connect(ledger)
    now = store.now()
    db.executemany("INSERT INTO accounts (id, entity_id, type, subtype, name, parent_id, is_financial, report_line, origin, created_at) "
                   "VALUES (?,?,?,?,?,?,?,?,'manual',?)", [a + (now,) for a in [
                       ("a_dust1", "acme", "asset", "bank", "Dust one", None, 1, None),
                       ("a_dust2", "acme", "asset", "bank", "Dust two", None, 1, None)]])
    db.commit()
    L = Ledger(db, actor="fixture")
    L.post(store.Entry("2026-03-10", "journal", "manual", [Line("a_dust1", "0.004", "USD", "0.004"),
                                                          Line("a_dust2", "0.004", "USD", "0.004"),
                                                          Line("a_bank", "40", "USD", "40"),
                                                          Line("a_capital", "-40.008")]))
    db.commit()
    db.close()
    sheet = books.balance_sheet("acme", "2026-03-31")
    names = [n for _, n, _ in tree_lines(sheet["tree"])]
    assert "Dust one" not in names and "Dust two" not in names
    assert (sheet["total_assets"], sheet["total_liabilities_and_equity"], sheet["balanced"]) == ("15000.01", "15000.01", True)
    assert sheet["tree"][0]["total"] == "15000.01"


def test_report_lines_are_set_on_accounts(books, ledger):
    company_activity(ledger)
    editor = Editor(ledger)
    assert editor.set_report_line("a_rent", "cogs") == "cogs"
    with pytest.raises(LedgerError):
        editor.set_report_line("a_rent", "bank")                  # an expense cannot be a bank account
    with pytest.raises(KeyError):
        editor.set_report_line("nope", "cogs")
    blocks = {b["id"]: b for b in books.profit_and_loss("acme", "2026-01-01", "2026-03-31")["blocks"]}
    assert blocks["cogs"]["total"] == "1700.00" and blocks["expense"]["total"] == "300.00"
    editor.set_report_line("a_rent", None)                      # back to its default
    assert {b["id"]: b for b in books.profit_and_loss("acme", "2026-01-01", "2026-03-31")["blocks"]}["cogs"]["total"] == "1200.00"
    db = store.connect(ledger, readonly=True)
    assert [r[0] for r in db.execute("SELECT action FROM audit_log WHERE action = 'account_report_line'")] == ["account_report_line"] * 2


def test_register_opens_at_an_entry(ledger):
    from finsoft.ledger import views
    db = store.connect(ledger, readonly=True)
    salary = db.execute("SELECT e.id FROM entries e JOIN lines l ON l.entry_id = e.id WHERE l.account_id = 'salary'").fetchone()[0]
    page = views.register(LedgerFile(ledger), "chk", entry=salary, page_size=1)
    assert (page["page"], page["focus"], [t["id"] for t in page["transactions"]]) == (4, salary, [salary])   # newest first
    assert views.register(LedgerFile(ledger), "chk", entry="e_unknown", page_size=1)["page"] == 1


def test_statement_routes(tmp_path, ledger):
    client = TestClient(create_app(tmp_path, ingestion_database=tmp_path / "i.sqlite", run_worker=False, secrets=memory_secrets(),
                                   ledger_path=ledger), client=LOCAL)
    base = "/api/v1/books/personal/statements"
    assert client.get(f"{base}/income-expense?start=2026-01-01&end=2026-03-31").json()["income"]["total"] == "11004.50"
    assert client.get(f"{base}/income-expense?start=2026-01-01").status_code == 422
    assert client.get(f"{base}/income-expense?start=2026-02-30&end=2026-03-31").status_code == 422
    assert client.get(f"{base}/income-expense?start=2026-03-31&end=2026-01-01").status_code == 422
    assert client.get(f"{base}/income-expense/groups?start=2026-01-01&end=2026-03-31&account=groceries").json()["total"] == "100.00"
    assert client.get(f"{base}/income-expense/groups?start=2026-01-01&end=2026-03-31&account=chk").status_code == 404
    assert client.get(f"{base}/income-expense/groups?start=2026-01-01&end=2026-03-31&account=bad%20id").status_code == 422
    tx = client.get(f"{base}/income-expense/transactions?start=2026-01-01&end=2026-03-31&account=salary&account=divs&blank=true").json()
    assert [t["amount"] for t in tx["transactions"]] == ["4.50"]
    tx = client.get(f"{base}/income-expense/transactions?start=2026-01-01&end=2026-03-31&account=groceries&key=Market").json()
    assert len(tx["transactions"]) == 2
    assert client.get(f"{base}/profit-and-loss?start=2026-01-01&end=2026-03-31").json()["net_income"] == "10604.50"
    assert client.get("/api/v1/books/acme/statements/balance-sheet?date=2026-03-31").json()["total_equity"] == "100.00"
    assert client.get("/api/v1/books/nobody/statements/balance-sheet?date=2026-03-31").status_code == 404
    salary = client.get("/api/v1/ledger/accounts/chk/transactions").json()["transactions"][-1]["id"]
    assert client.get(f"/api/v1/ledger/accounts/chk/transactions?entry={salary}").json()["focus"] == salary
    url = "/api/v1/ledger/accounts/groceries/report-line"
    assert client.put(url, json={"line": "cogs"}).status_code == 403                       # no session token
    headers = {"X-Finsoft-Token": client.get("/api/v1/session").json()["token"], "Origin": "http://testserver"}
    assert client.put(url, json={"line": "cogs"}, headers=headers).json() == {"id": "groceries", "line": "cogs"}
    assert client.put(url, json={"line": "bank"}, headers=headers).status_code == 422


def test_net_worth_change_in_parts(books):
    r = books.net_worth_change("personal", "2026-01-01", "2026-03-31")
    assert (r["start_net_worth"], r["end_net_worth"], r["change"]) == ("425000.00", "421968.60", "-3031.40")
    parts = {p["id"]: p for p in r["parts"]}
    assert [p["id"] for p in r["parts"]] == ["crypto", "other", "income", "expenses", "stocks"]       # largest first
    assert sum(Decimal(p["amount"]) for p in r["parts"]) == Decimal(r["change"])
    assert [(x["name"], x["amount"], [a["name"] for a in x["accounts"]]) for x in parts["crypto"]["rows"]] == [
        ("BTC", "-28000.00", ["Kraken", "Ledger"])]
    assert parts["income"]["amount"] == "11004.50" and parts["expenses"]["amount"] == "-400.00"
    assert [r_["category"] for r_ in parts["expenses"]["rows"]] == ["Auto", "Groceries"]            # spending, as categories
    assert [(x["id"], x["name"], x["amount"]) for x in parts["other"]["rows"]] == [
        (None, "Price differences", "8450.00"), ("open_p", "Opening balance (Me)", "5880.10"),
        ("open_r", "Opening balance (My 401(k))", "10.00")]
    # the same parts as Home's "What changed net worth"
    widget = next(p for p in books.report("personal", "net-worth-drivers")["periods"] if p["id"] == "6m")
    six = books.net_worth_change("personal", "2025-10-01", "2026-03-31")
    assert six["change"] == widget["change"]
    assert sorted(p["amount"] for p in six["parts"]) == sorted(d["amount"] for d in widget["drivers"])
    tx = books.net_worth_transfers("personal", "open_p", "2026-01-01", "2026-03-31")
    assert [(t["date"], t["amount"], t["account_id"]) for t in tx["transactions"]] == [("2026-01-05", "5880.10", "brk")]
    with pytest.raises(ValueError):
        books.net_worth_change("personal", "2026-03-31", "2026-01-01")


def test_net_worth_change_routes(tmp_path, ledger):
    client = TestClient(create_app(tmp_path, ingestion_database=tmp_path / "i.sqlite", run_worker=False, secrets=memory_secrets(),
                                   ledger_path=ledger), client=LOCAL)
    base = "/api/v1/books/personal/statements/net-worth-change"
    assert client.get(f"{base}?start=2026-01-01&end=2026-03-31").json()["change"] == "-3031.40"
    assert client.get(f"{base}?start=2026-01-01").status_code == 422
    assert client.get(f"{base}/transfers?start=2026-01-01&end=2026-03-31&account=open_p").json()["total"] == "5880.10"
    assert client.get(f"{base}/transfers?start=2026-01-01&end=2026-03-31&account=bad%20id").status_code == 422


def personal_sales(ledger):
    """A short-term ETH sale, a sale inside the IRA (retirement account gains), and a long-term gain posted without lots."""
    db = store.connect(ledger)
    now = store.now()
    db.executemany("INSERT INTO accounts (id, entity_id, type, subtype, name, system_key, origin, created_at) VALUES (?,?,?,?,?,?,'manual',?)", [
        ("p_lt", "personal", "income", "realized_gain", "Long-term gains", "realized_gain:Realized gain/loss — long term", now),
        ("p_st", "personal", "income", "realized_gain", "Short-term gains", "realized_gain:Realized gain/loss — short term", now),
        ("p_ret", "personal", "income", "retirement_gain", "Retirement account gains and losses",
         "retirement_gain:Retirement account gains and losses", now)])
    db.commit()
    L = Ledger(db, actor="fixture")
    post = lambda day, lines: L.post(store.Entry(day, "trade", "manual", lines))
    eth = post("2026-02-10", [Line("w2", "-1500", "ETH", "-1"), Line("chk", "2500", "USD", "2500"), Line("p_st", "-1000")])
    ira = post("2026-03-01", [Line("ira", "-450", "security:2", "-10"), Line("ira", "600", "USD", "600"), Line("p_ret", "-150")])
    post("2026-02-15", [Line("p_lt", "-300"), Line("open_p", "300")])
    db.executemany("INSERT INTO reliefs (id, entry_id, account_id, asset_id, quantity, acquired_on, cost, proceeds, term, kind, method, "
                   "identified_at) VALUES (?,?,?,?,?,?,?,?,?,'sale','lowest_gain',?)", [
                       ("r_eth", eth, "w2", "ETH", "1", "2025-12-01", "1500", "2500", "short", now),
                       ("r_ira", ira, "ira", "security:2", "10", "2024-01-01", "450", "600", "long", now)])
    db.commit()
    db.close()


def test_capital_gains_by_term_asset_and_sale(books, ledger):
    personal_sales(ledger)
    r = books.capital_gains("personal", "2026-01-01", "2026-03-31")
    assert (r["retirement"], r["has_retirement"]) == (False, True)
    assert r["summary"] == {"short": "1000.00", "long": "300.00", "unknown": "0.00", "total": "1300.00"}
    short, long_ = r["sections"]
    assert (short["name"], short["total"], [(a["name"], a["quantity"], a["proceeds"], a["cost"], a["gain"]) for a in short["assets"]]) == (
        "Short-term", "1000.00", [("ETH", "1", "2500.00", "1500.00", "1000.00")])
    sale = short["assets"][0]["sales"][0]
    assert (sale["date"], sale["account_id"], sale["gain"], sale["lots"]) == ("2026-02-10", "w2", "1000.00", [
        {"acquired_on": "2025-12-01", "quantity": "1", "cost": "1500.00", "proceeds": "2500.00", "gain": "1000.00"}])
    assert (long_["total"], long_["assets"], long_["not_itemized"]) == ("300.00", [], "300.00")    # the IRA's sale is left out
    assert [(n["name"], n["amount"], [(i["date"], i["amount"]) for i in n["items"]]) for n in r["not_itemized"]] == [
        ("Long-term gains", "300.00", [("2026-02-15", "300.00")])]
    # with retirement accounts
    r = books.capital_gains("personal", "2026-01-01", "2026-03-31", retirement=True)
    assert r["summary"] == {"short": "1000.00", "long": "450.00", "unknown": "0.00", "total": "1450.00"}
    assert [(a["name"], a["gain"], a["sales"][0]["retirement"]) for a in r["sections"][1]["assets"]] == [("FBTC", "150.00", True)]
    assert books.capital_gains("personal", "2025-01-01", "2025-12-31")["sections"] == []
    # a company: its sale
    company_activity(ledger)
    acme = books.capital_gains("acme", "2026-01-01", "2026-03-31")
    assert (acme["summary"]["long"], acme["has_retirement"]) == ("50.00", False)
    with pytest.raises(ValueError):
        books.capital_gains("personal", "2026-03-31", "2026-01-01")


def test_capital_gains_route(tmp_path, ledger):
    personal_sales(ledger)
    client = TestClient(create_app(tmp_path, ingestion_database=tmp_path / "i.sqlite", run_worker=False, secrets=memory_secrets(),
                                   ledger_path=ledger), client=LOCAL)
    base = "/api/v1/books/personal/statements/capital-gains?start=2026-01-01&end=2026-03-31"
    assert client.get(base).json()["summary"]["total"] == "1300.00"
    assert client.get(base + "&retirement=true").json()["summary"]["total"] == "1450.00"
    assert client.get("/api/v1/books/personal/statements/capital-gains?start=2026-01-01").status_code == 422
