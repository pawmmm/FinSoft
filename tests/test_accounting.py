"""Accounting for an agent: the chart of accounts, journal entries (post, void with replacement, move a line, describe),
reconciliation, closing filed years, the trial balance, and the MCP tools over them — each scoped to the caller's
books and logged under the caller. Synthetic ledger only (``ledger_fixture``)."""

import json
import sqlite3
from decimal import Decimal

import pytest

from finsoft.accounting.service import AccountingError, AccountingService
from finsoft.books.service import BooksService
from finsoft.ledger import store
from finsoft.ledger.read import LedgerFile
from finsoft.ledger.store import Entry, Ledger, Line
from ledger_fixture import make_ledger
from test_mcp import call, client, connect, ledger  # noqa: F401 (fixtures)

TODAY = "2026-11-26"
ACTOR = "mcp:Test accountant"


@pytest.fixture
def path(tmp_path):
    p = make_ledger(tmp_path / "finsoft.sqlite")
    db = store.connect(p)
    now = store.now()
    db.executemany("INSERT INTO accounts (id, entity_id, type, subtype, name, is_financial, origin, created_at) VALUES (?,?,?,?,?,?,'manual',?)", [
        ("acme_bank", "acme", "asset", "bank", "Acme bank", 1, now),
        ("acme_sales", "acme", "income", "category", "Sales", 0, now),
        ("acme_fees", "acme", "expense", "category", "Bank fees", 0, now),
        ("acme_settle", "acme", "asset", "clearing", "Crypto trade settlement", 0, now),
        ("acme_owner", "acme", "equity", "contributions", "Owner contributions", 0, now),
        ("nobody_bank", "nobody", "asset", "bank", "Nobody bank", 1, now)])
    db.commit()
    L = Ledger(db, actor="fixture")
    L.post(Entry("2026-02-01", "deposit", "manual", [Line("acme_bank", "1000", "USD", "1000"), Line("acme_sales", "-1000")], payee="Client"))
    L.post(Entry("2026-02-02", "journal", "seed:crypto", [Line("acme_settle", "604.123456789012"), Line("acme_owner", "-604.123456789012")]))
    db.commit()
    db.close()
    return p


@pytest.fixture
def svc(path):
    return AccountingService(path, today=lambda: TODAY)


def rows(path, sql, *args):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in db.execute(sql, args)]
    finally:
        db.close()


def entry(day="2026-03-01", lines=(("acme_fees", "12.50"), ("acme_bank", "-12.50")), **kw):
    return {"date": day, "lines": [{"account_id": a, "amount": v} for a, v in lines], **kw}


def test_accounts_are_scoped_to_the_callers_books_with_balances(svc):
    acme = {a["id"]: a for a in svc.accounts(["acme"])}
    assert "chk" not in acme and "nobody_bank" not in acme
    assert acme["acme_bank"]["balance"] == "1000" and acme["acme_bank"]["statement_line"] == "bank"
    assert acme["acme_sales"]["fiscal_year_to_date"] == "-1000" and acme["acme_settle"]["balance"] == "604.123456789012"
    with pytest.raises(AccountingError, match="not approved"):
        svc.accounts(["acme"], "personal")


def test_create_and_update_accounts(svc, path):
    made = svc.create_account(["acme"], "acme", "Exchange fees", "expense_category", ACTOR, parent_id="acme_fees")
    assert made["path"] == "Bank fees:Exchange fees" and made["type"] == "expense" and not made["financial"]
    with pytest.raises(AccountingError, match="already exists"):
        svc.create_account(["acme"], "acme", "Exchange fees", "expense_category", ACTOR, parent_id="acme_fees")
    with pytest.raises(AccountingError, match="goes under an account of its own kind"):
        svc.create_account(["acme"], "acme", "Wrong", "bank", ACTOR, parent_id="acme_fees")
    with pytest.raises(AccountingError, match="cannot be on"):
        svc.create_account(["acme"], "acme", "Odd", "expense_category", ACTOR, statement_line="bank")
    with pytest.raises(AccountingError, match="not approved"):
        svc.create_account(["acme"], "personal", "Nope", "expense_category", ACTOR)
    equip = svc.create_account(["acme"], "acme", "Equipment", "fixed_asset", ACTOR)
    accum = svc.create_account(["acme"], "acme", "Accumulated depreciation", "fixed_asset", ACTOR, parent_id=equip["id"])
    assert accum["financial"] and accum["statement_line"] == "fixed_asset"
    renamed = svc.update_account(["acme"], made["id"], ACTOR, name="Kraken fees", statement_line="other_expense")
    assert renamed["name"] == "Kraken fees" and renamed["statement_line"] == "other_expense"
    assert svc.update_account(["acme"], equip["id"], ACTOR, active=False)["active"] is False
    with pytest.raises(AccountingError, match="No account"):
        svc.update_account(["acme"], "chk", ACTOR, name="Mine now")
    log = rows(path, "SELECT actor, action FROM audit_log WHERE actor = ?", ACTOR)
    assert {"account_create", "rename", "account_report_line", "account_active"} <= {r["action"] for r in log}


def test_post_previews_checks_and_posts(svc, path):
    preview = svc.post_entry(["acme"], entry(payee="Bank"), ACTOR, dry_run=True)
    assert preview["status"] == "preview" and {e["account_id"]: e["balance_on_day"] for e in preview["effects"]}["acme_bank"] == "987.5"
    assert not rows(path, "SELECT 1 FROM entries WHERE payee = 'Bank'")
    posted = svc.post_entry(["acme"], entry(payee="Bank", reference="fee-2026-03"), ACTOR)
    assert posted["status"] == "posted" and posted["entry"]["origin"] == "manual" and posted["entry"]["reference"] == "fee-2026-03"
    bank_line = next(l for l in posted["entry"]["lines"] if l["account_id"] == "acme_bank")
    assert bank_line["asset"] == "USD" and bank_line["quantity"] == "-12.5"
    assert svc.post_entry(["acme"], entry(payee="Bank", reference="fee-2026-03"), ACTOR)["status"] == "unchanged"
    with pytest.raises(AccountingError, match="already used"):
        svc.post_entry(["acme"], entry(lines=(("acme_fees", "13"), ("acme_bank", "-13")), reference="fee-2026-03"), ACTOR)
    log = rows(path, "SELECT actor FROM audit_log WHERE action = 'post' AND subject = ?", posted["entry"]["id"])
    assert log == [{"actor": ACTOR}]


@pytest.mark.parametrize("spec, message", [
    (entry(lines=(("acme_fees", "12.50"), ("acme_bank", "-12.00"))), "does not balance"),
    (entry(lines=(("acme_fees", "12.50"), ("chk", "-12.50"))), "No account 'chk'"),
    (entry(lines=(("acme_fees", "1"), ("dw", "-1"))), "self-custody wallet"),
    (entry(day="2026-12-01"), "in the future"),
    (entry(lines=(("acme_fees", "1.5e3"), ("acme_bank", "-1500"))), "plain decimal"),
    (entry(lines=(("acme_fees", "0"), ("acme_bank", "0"))), "zero"),
    (entry(kind="party"), "Unknown entry kind"),
    (entry(lines=(("acme_fees", "1"),)), "2 to 50 lines"),
])
def test_post_refuses(svc, spec, message):
    with pytest.raises(AccountingError, match=message):
        svc.post_entry(["acme"], spec, ACTOR)


def test_two_companies_and_closed_years_are_refused(svc, path):
    with pytest.raises(AccountingError, match="separate books"):
        svc.post_entry(["acme", "empty"], entry(lines=(("acme_bank", "5"), ("acme_sales", "-5"), ("nobody_bank", "-5"),
                                                         ("acme_fees", "5"))), ACTOR)
    db = sqlite3.connect(path)
    db.execute("INSERT INTO periods VALUES ('acme', '2025-12-31', 'filed')")
    db.commit()
    db.close()
    with pytest.raises(AccountingError, match="closed period"):
        svc.post_entry(["acme"], entry(day="2025-06-01"), ACTOR)


def test_void_with_a_replacement_and_lots_given_back(svc, path):
    posted = svc.post_entry(["acme"], entry(), ACTOR)["entry"]
    with pytest.raises(AccountingError, match="3 to 500"):
        svc.void_entry(["acme"], posted["id"], "", ACTOR)
    fixed = entry(lines=(("acme_fees", "15"), ("acme_bank", "-15")))
    assert svc.void_entry(["acme"], posted["id"], "wrong amount", ACTOR, fixed, dry_run=True)["status"] == "preview"
    done = svc.void_entry(["acme"], posted["id"], "wrong amount", ACTOR, fixed)
    assert done["voided"]["status"] == "void" and done["replacement"]["lines"][0]["amount"] == "15"
    with pytest.raises(AccountingError, match="already void"):
        svc.void_entry(["acme"], posted["id"], "again", ACTOR)
    # a seed disposal: its lots are given back when it is voided
    db = store.connect(path)
    L = Ledger(db, actor="fixture")
    sold = L.post(Entry("2026-04-01", "sell", "seed:crypto", [Line("dw", "-50", "ETH", "-0.5"), Line("acme_settle", "60"),
                                                             Line("acme_sales", "-10")]))
    db.execute("UPDATE lots SET quantity = '0.5', cost = '50' WHERE id = 'l7'")
    db.execute("INSERT INTO reliefs VALUES ('r1', ?, NULL, 'l7', 'dw', 'ETH', '0.5', '2022-01-01', '50', '60', 'long', 'sale', "
               "'lowest_gain', ?)", (sold, store.now()))
    db.commit()
    db.close()
    svc.void_entry(["acme"], sold, "the sale was recorded twice", ACTOR)
    assert rows(path, "SELECT quantity, cost FROM lots WHERE id = 'l7'") == [{"quantity": "1", "cost": "100"}]
    assert not rows(path, "SELECT 1 FROM reliefs WHERE entry_id = ?", sold)
    assert json.loads(rows(path, "SELECT detail FROM audit_log WHERE action = 'void' AND subject = ?", sold)[0]["detail"])["reliefs"]


def test_void_refuses_feed_records_and_other_books(svc, path):
    db = store.connect(path)
    feed = Ledger(db).post(Entry("2026-05-01", "payment", "feed:base", [Line("acme_fees", "1"), Line("acme_settle", "-1")]))
    db.execute("INSERT INTO feed_items VALUES ('f1', 'base', '0x1', 'dw', NULL, '2026-05-01', '{}', 'posted', NULL, ?, NULL, ?)",
               (feed, store.now()))
    db.commit()
    db.close()
    with pytest.raises(AccountingError, match="crypto feed's record"):
        svc.void_entry(["acme"], feed, "not mine", ACTOR)
    personal = rows(path, "SELECT id FROM entries WHERE payee = 'Market' ORDER BY occurred_on LIMIT 1")[0]["id"]
    with pytest.raises(AccountingError, match="No entry"):
        svc.void_entry(["acme"], personal, "not mine", ACTOR)


def test_a_bank_transaction_is_voided_only_by_its_replacement(svc, path):
    db = store.connect(path)
    now = store.now()
    paid = Ledger(db).post(Entry("2026-06-01", "payment", "feed:plaid", [Line("acme_bank", "-40", "USD", "-40"), Line("acme_sales", "40")]))
    db.execute("INSERT INTO bank_items (id, environment, created_at) VALUES ('it1', 'sandbox', ?)", (now,))
    db.execute("INSERT INTO bank_accounts (id, item_id, account_id, name, start, created_at) VALUES ('ba1', 'it1', 'acme_bank', 'Checking', "
               "'2026-01-01', ?)", (now,))
    db.execute("INSERT INTO bank_transactions (id, bank_account_id, date, amount, payload, status, entry_id, created_at, updated_at) "
               "VALUES ('t1', 'ba1', '2026-06-01', '40', '{}', 'posted', ?, ?, ?)", (paid, now, now))
    db.commit()
    db.close()
    with pytest.raises(AccountingError, match="replacement"):
        svc.void_entry(["acme"], paid, "wrong category", ACTOR)
    with pytest.raises(AccountingError, match="must move -40"):
        svc.void_entry(["acme"], paid, "wrong category", ACTOR, entry(day="2026-06-01", lines=(("acme_fees", "4"), ("acme_bank", "-4"))))
    with pytest.raises(AccountingError, match="bank's side"):
        svc.move_line(["acme"], paid, rows(path, "SELECT id FROM lines WHERE entry_id = ? AND account_id = 'acme_bank'", paid)[0]["id"],
                      "acme_settle", ACTOR)
    done = svc.void_entry(["acme"], paid, "a bank fee, not a refund of sales", ACTOR,
                          entry(day="2026-06-01", lines=(("acme_fees", "40"), ("acme_bank", "-40"))))
    assert rows(path, "SELECT entry_id, status FROM bank_transactions WHERE id = 't1'") == [{"entry_id": done["replacement"]["id"], "status": "posted"}]
    # a later posting on the bank account warns that the feed will take it as the bank's record
    assert svc.post_entry(["acme"], entry(day="2026-06-02"), ACTOR, dry_run=True)["warnings"]


def test_move_line_and_describe(svc, path):
    settle = rows(path, "SELECT l.id, l.entry_id FROM lines l WHERE account_id = 'acme_settle'")[0]
    moved = svc.move_line(["acme"], settle["entry_id"], settle["id"], "acme_fees", ACTOR, memo="exchange spreads")
    line = next(l for l in moved["lines"] if l["line_id"] == settle["id"])
    assert line["account_id"] == "acme_fees" and line["memo"] == "exchange spreads" and line["amount"] == "604.123456789012"
    with pytest.raises(AccountingError, match="same owner|No account"):
        svc.move_line(["acme", "personal"], settle["entry_id"], settle["id"], "groceries", ACTOR)
    described = svc.describe_entry(["acme"], settle["entry_id"], ACTOR, payee="Kraken", memo="Spreads, January to March")
    assert described["payee"] == "Kraken" and [h["action"] for h in described["history"]][-2:] == ["move_line", "edit_text"]


def test_find_and_get_entries(svc):
    found = svc.find_entries(["acme"], amount="604.123456789012")
    assert found["total"] == 1 and found["entries"][0]["origin"] == "seed:crypto"
    assert svc.find_entries(["acme"], search="Client")["total"] == 1
    assert svc.find_entries(["acme"], origin="seed:*", account_id="acme_settle")["total"] == 1
    assert svc.find_entries(["acme"], account_id="acme_bank", end="2026-01-31")["total"] == 0
    with pytest.raises(AccountingError, match="No account"):
        svc.find_entries(["acme"], account_id="chk")
    got = svc.get_entry(["acme"], found["entries"][0]["id"])
    assert got["lots_disposed"] == [] and got["filed_year"] is False and got["history"]
    with pytest.raises(AccountingError, match="No entry"):
        svc.get_entry(["personal"], found["entries"][0]["id"])


def test_reconcile_to_a_statement(svc, path):
    status = svc.reconciliation(["personal"], "chk", "2026-03-31")
    assert status["book_balance_on_statement_date"] == "4649.75" and status["not_reconciled_count"] == 4
    missed = svc.reconcile(["personal"], "chk", "2026-03-31", "4649.00", ACTOR)
    assert missed["status"] == "difference" and missed["difference"] == "-0.75"
    assert not rows(path, "SELECT 1 FROM lines WHERE account_id = 'chk' AND cleared = 'R'")
    first = [l["line_id"] for l in status["not_reconciled"] if l["date"] < "2026-02-01"]
    assert svc.reconcile(["personal"], "chk", "2026-01-31", "4880", ACTOR, line_ids=first)["status"] == "reconciled"
    assert svc.reconcile(["personal"], "chk", "2026-03-31", "4649.75", ACTOR)["status"] == "reconciled"
    after = svc.reconciliation(["personal"], "chk", "2026-03-31")
    assert after["reconciled_balance"] == "4649.75" and after["not_reconciled_count"] == 0
    assert after["last_reconciliation"]["statement_balance"] == "4649.75"
    with pytest.raises(AccountingError, match="not a category"):
        svc.reconciliation(["personal"], "groceries", "2026-03-31")


def test_close_a_filed_year(svc, path):
    with pytest.raises(AccountingError, match="not the end of a fiscal year"):
        svc.close_period(["acme"], "acme", "2025-06-30", ACTOR)
    with pytest.raises(AccountingError, match="has ended"):
        svc.close_period(["acme"], "acme", "2026-12-31", ACTOR)
    db = sqlite3.connect(path)
    db.execute("INSERT INTO questions (id, kind, status, account_id, occurred_at, summary, payload, origin, created_at) "
               "VALUES ('q1', 'bank_outflow', 'open', 'acme_bank', '2025-11-02T00:00:00Z', 'x', '{}', 'bank', ?)", (store.now(),))
    db.commit()
    db.close()
    with pytest.raises(AccountingError, match="open question"):
        svc.close_period(["acme"], "acme", "2025-12-31", ACTOR)
    db = sqlite3.connect(path)
    db.execute("UPDATE questions SET status = 'answered'")
    db.commit()
    db.close()
    assert svc.close_period(["acme"], "acme", "2025-12-31", ACTOR, dry_run=True)["status"] == "preview"
    assert not rows(path, "SELECT 1 FROM periods WHERE entity_id = 'acme'")
    assert svc.close_period(["acme"], "acme", "2025-12-31", ACTOR)["periods"] == [{"owner": "acme", "from": None, "to": "2025-12-31"}]
    assert svc.periods(["acme"])[0]["closed_through"] == "2025-12-31"
    with pytest.raises(AccountingError, match="already closed"):
        svc.close_period(["acme"], "acme", "2024-12-31", ACTOR)
    assert [c["action"] for c in svc.changes(["acme"], actor=ACTOR)] == ["period_close"]


def test_trial_balance_balances(path):
    books = BooksService(LedgerFile(path), today=lambda: TODAY)
    tb = books.trial_balance("acme", "2026-03-31")
    assert tb["balanced"] and tb["total_debits"] == tb["total_credits"]
    by = {r["account"]: r for r in tb["rows"]}
    assert by["Acme bank"]["debit"] == "1000.00" and by["Sales"]["credit"] == "1000.00"
    assert by["Crypto trade settlement"]["exact"] == "604.123456789012"
    assert books.trial_balance("personal", "2026-03-31")["balanced"]


def test_mcp_accounting_tools(client, ledger):  # noqa: F811 (fixtures)
    _, issued = connect(client, books=("acme",), scopes=("books:read", "entries:write"))
    access = issued["access_token"]
    listed = call(client, access, "accounts_list").json()["result"]["structuredContent"]["accounts"]
    assert {a["id"] for a in listed} == {"dw", "open_a"}
    opening = call(client, access, "accounts_list", {"book": "acme", "type": "equity"}).json()["result"]["structuredContent"]
    assert [a["name"] for a in opening["accounts"]] == ["Opening balance"]
    tb = call(client, access, "statement_trial_balance", {"book": "acme", "date": "2026-03-31"}).json()["result"]["structuredContent"]
    assert tb["balanced"]
    # no account to post a dollar entry to yet, and accounts:write was not approved
    denied = call(client, access, "account_create", {"book": "acme", "name": "Bank", "kind": "bank"}).json()["result"]
    assert denied["isError"] and "accounts:write" in denied["content"][0]["text"]
    refused = call(client, access, "entry_post", {"entry": {"date": "2026-03-01", "lines": [
        {"account_id": "open_a", "amount": "5"}, {"account_id": "chk", "amount": "-5"}]}}).json()["result"]
    assert refused["isError"] and "No account 'chk'" in refused["content"][0]["text"]
    other = call(client, access, "statement_balance_sheet", {"book": "personal", "date": "2026-03-31"}).json()["result"]
    assert other["isError"] and "not approved for the book" in other["content"][0]["text"]
    assert call(client, access, "questions_list").json()["result"]["structuredContent"] == {"questions": []}
    assert call(client, access, "periods_list").json()["result"]["structuredContent"]["owners"][0]["owner"] == "acme"


def test_mcp_accountant_posts_and_voids(client, ledger):  # noqa: F811 (fixtures)
    _, issued = connect(client, books=("acme",), scopes=("books:read", "entries:write", "accounts:write", "reconcile:write"))
    access = issued["access_token"]
    made = call(client, access, "account_create", {"book": "acme", "name": "Operating", "kind": "bank"}).json()["result"]["structuredContent"]
    fees = call(client, access, "account_create", {"book": "acme", "name": "Fees", "kind": "expense_category"}).json()["result"]["structuredContent"]
    spec = {"date": "2026-03-01", "lines": [{"account_id": made["id"], "amount": "500"}, {"account_id": "open_a", "amount": "-500"}],
            "memo": "Opening cash", "reference": "open-cash"}
    preview = call(client, access, "entry_post", {"entry": spec, "dry_run": True}).json()["result"]["structuredContent"]
    assert preview["status"] == "preview"
    posted = call(client, access, "entry_post", {"entry": spec}).json()["result"]["structuredContent"]
    assert posted["status"] == "posted"
    entry_id = posted["entry"]["id"]
    got = call(client, access, "entry_get", {"entry_id": entry_id}).json()["result"]["structuredContent"]
    assert got["history"][0]["actor"] == "mcp:Test agent"
    fix = {**spec, "lines": [{"account_id": made["id"], "amount": "450"}, {"account_id": "open_a", "amount": "-450"}], "reference": "open-cash-2"}
    voided = call(client, access, "entry_void", {"entry_id": entry_id, "reason": "the statement says 450", "replacement": fix}).json()["result"]
    assert not voided.get("isError"), voided
    assert voided["structuredContent"]["replacement"]["lines"][0]["amount"] == "450"
    recon = call(client, access, "account_reconcile", {"account_id": made["id"], "statement_date": "2026-03-31",
                                                       "statement_balance": "450.00"}).json()["result"]["structuredContent"]
    assert recon["status"] == "reconciled"
    found = call(client, access, "entries_find", {"account_id": made["id"], "include_void": True}).json()["result"]["structuredContent"]
    assert found["total"] == 2 and {e["status"] for e in found["entries"]} == {"posted", "void"}
    moved = call(client, access, "entry_move_line", {"entry_id": voided["structuredContent"]["replacement"]["id"],
                                                     "line_id": voided["structuredContent"]["replacement"]["lines"][1]["line_id"],
                                                     "to_account_id": fees["id"]}).json()["result"]
    assert not moved.get("isError") and Decimal(moved["structuredContent"]["lines"][1]["amount"]) == -450
    changes = call(client, access, "changes_list", {"actor": "mcp:Test agent"}).json()["result"]["structuredContent"]["changes"]
    assert {"account_create", "post", "void", "reconcile", "move_line"} <= {c["action"] for c in changes}
    closing = call(client, access, "period_close", {"book": "acme", "through": "2025-12-31"}).json()["result"]
    assert closing["isError"] and "periods:write" in closing["content"][0]["text"]


def unknown_cost_lots(path):
    """Two coin lots that came in with unknown cost (one in a year since closed), one already used, in the company's wallet."""
    db = store.connect(path)
    L = Ledger(db, actor="fixture")
    old = L.post(Entry("2025-06-01", "transfer", "seed:crypto", [Line("dw", "0", "ETH", "0.3")]))
    new = L.post(Entry("2026-03-05", "transfer", "seed:crypto", [Line("dw", "0", "ETH", "0.04")]))
    line = lambda e: db.execute("SELECT id FROM lines WHERE entry_id = ?", (e,)).fetchone()[0]
    db.executemany("INSERT INTO lots (id, account_id, asset_id, acquired_on, quantity, cost, original_quantity, original_cost, line_id, "
                   "origin, created_at) VALUES (?,?,?,?,?,NULL,?,NULL,?,'transfer',?)", [
                       ("u1", "dw", "ETH", "2023-04-25", "0.3", "0.3", line(old), store.now()),
                       ("u2", "dw", "ETH", "2023-05-16", "0.04", "0.04", line(new), store.now()),
                       ("u3", "dw", "ETH", "2023-05-16", "0.01", "0.02", None, store.now())])
    db.execute("INSERT INTO periods VALUES ('acme', '2025-12-31', 'filed')")
    db.commit()
    db.close()


EVIDENCE = "Archived records show these coins' purchases; owner decision"


def test_set_lot_cost_from_a_record(svc, path):
    unknown_cost_lots(path)
    costs = [{"lot_id": "u1", "cost": "531.25"}, {"lot_id": "u2", "cost": "68.75"}]
    before = {a["id"]: a["balance"] for a in svc.accounts(["acme"])}
    preview = svc.set_lot_cost(["acme"], costs, EVIDENCE, ACTOR, dry_run=True)
    assert preview["status"] == "preview" and [l["cost"] for l in preview["lots"]] == ["531.25", "68.75"]
    # the closed year's lot is entered on the first open day; the other on the day it came in
    assert [(e["date"], [(l["account_id"], l["amount"], l["asset"]) for l in e["lines"]]) for e in preview["entries"]] == [
        ("2026-01-01", [("dw", "531.25", "ETH"), ("open_a", "-531.25", None)]),
        ("2026-03-05", [("dw", "68.75", "ETH"), ("open_a", "-68.75", None)])]
    assert rows(path, "SELECT cost FROM lots WHERE id IN ('u1', 'u2')") == [{"cost": None}, {"cost": None}]
    done = svc.set_lot_cost(["acme"], costs, EVIDENCE, ACTOR)
    assert done["status"] == "posted" and len(done["entries"]) == 2
    assert rows(path, "SELECT id, cost, original_cost, quantity FROM lots WHERE id IN ('u1', 'u2') ORDER BY id") == [
        {"id": "u1", "cost": "531.25", "original_cost": "531.25", "quantity": "0.3"},
        {"id": "u2", "cost": "68.75", "original_cost": "68.75", "quantity": "0.04"}]
    after = {a["id"]: a["balance"] for a in svc.accounts(["acme"])}
    assert Decimal(after["dw"]) - Decimal(before["dw"]) == Decimal("600")
    assert Decimal(after["open_a"]) - Decimal(before["open_a"]) == Decimal("-600")
    log = rows(path, "SELECT subject, detail FROM audit_log WHERE action = 'lot_cost' AND actor = ? ORDER BY subject", ACTOR)
    assert [r["subject"] for r in log] == ["u1", "u2"] and json.loads(log[0]["detail"])["evidence"] == EVIDENCE
    entry_id = done["entries"][0]["id"]
    assert svc.get_entry(["acme"], entry_id)["note"] == EVIDENCE
    with pytest.raises(AccountingError, match="cost of lots"):
        svc.void_entry(["acme"], entry_id, "changed my mind", ACTOR)
    with pytest.raises(AccountingError, match="already has a cost"):
        svc.set_lot_cost(["acme"], [{"lot_id": "u1", "cost": "1"}], EVIDENCE, ACTOR)


@pytest.mark.parametrize("costs, evidence, counter, message", [
    ([{"lot_id": "u3", "cost": "5"}], EVIDENCE, None, "was used since"),
    ([{"lot_id": "l7", "cost": "5"}], EVIDENCE, None, "already has a cost"),
    ([{"lot_id": "l3", "cost": "5"}], EVIDENCE, None, "No lot 'l3'"),
    ([{"lot_id": "u2", "cost": "-5"}], EVIDENCE, None, "cannot be negative"),
    ([{"lot_id": "u2", "cost": "about 70"}], EVIDENCE, None, "plain decimal"),
    ([{"lot_id": "u2", "cost": "5"}, {"lot_id": "u2", "cost": "5"}], EVIDENCE, None, "named twice"),
    ([{"lot_id": "u2", "cost": "5"}], "trust me", None, "evidence"),
    ([{"lot_id": "u2", "cost": "5"}], EVIDENCE, "acme_bank", "not an equity account"),
    ([], EVIDENCE, None, "1 to 200"),
])
def test_set_lot_cost_refuses(svc, path, costs, evidence, counter, message):
    unknown_cost_lots(path)
    with pytest.raises(AccountingError, match=message):
        svc.set_lot_cost(["acme"], costs, evidence, ACTOR, counter)
    assert rows(path, "SELECT cost FROM lots WHERE id = 'u2'") == [{"cost": None}]


def test_set_lot_cost_to_another_equity_account_and_zero(svc, path):
    unknown_cost_lots(path)
    done = svc.set_lot_cost(["acme"], [{"lot_id": "u2", "cost": "68.75"}, {"lot_id": "u1", "cost": "0"}], EVIDENCE, ACTOR, "acme_owner")
    assert [(l["account_id"], l["amount"]) for e in done["entries"] for l in e["lines"]] == [("dw", "68.75"), ("acme_owner", "-68.75")]
    assert rows(path, "SELECT cost FROM lots WHERE id = 'u1'") == [{"cost": "0"}]


def test_mcp_lot_set_cost(client, ledger):  # noqa: F811 (fixtures)
    unknown_cost_lots(ledger)
    _, issued = connect(client, books=("acme",), scopes=("books:read", "entries:write"))
    access = issued["access_token"]
    args = {"lots": [{"lot_id": "u2", "cost": "68.75"}], "evidence": EVIDENCE}
    preview = call(client, access, "lot_set_cost", {**args, "dry_run": True}).json()["result"]
    assert not preview.get("isError"), preview
    assert preview["structuredContent"]["status"] == "preview"
    posted = call(client, access, "lot_set_cost", args).json()["result"]["structuredContent"]
    assert posted["status"] == "posted" and posted["lots"][0]["cost"] == "68.75"
    again = call(client, access, "lot_set_cost", args).json()["result"]
    assert again["isError"] and "already has a cost" in again["content"][0]["text"]
