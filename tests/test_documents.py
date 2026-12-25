"""Invoices and bills: recorded as documents that post nothing on a cash basis, paid by an entry that files the income or
expense on the day the money moves (whole or in parts), a voided payment reopening the document, an existing entry
linked as the payment, voiding, scope and closed periods, and the MCP tools and the app's listing over them. Synthetic
ledger only (``ledger_fixture``)."""

import sqlite3
from decimal import Decimal

import pytest

from finsoft.accounting.service import AccountingError, AccountingService
from finsoft.documents.service import DocumentError, DocumentsService, split
from finsoft.ledger import store
from finsoft.ledger.store import Entry, Ledger, Line
from ledger_fixture import make_ledger
from test_mcp import call, client, connect, ledger, owner_headers  # noqa: F401 (fixtures)

TODAY = "2026-11-29"
ACTOR = "mcp:Test accountant"


@pytest.fixture
def path(tmp_path):
    p = make_ledger(tmp_path / "finsoft.sqlite")
    db = store.connect(p)
    now = store.now()
    db.executemany("INSERT INTO accounts (id, entity_id, type, subtype, name, is_financial, origin, created_at) VALUES (?,?,?,?,?,?,'manual',?)", [
        ("acme_bank", "acme", "asset", "bank", "Acme bank", 1, now),
        ("acme_fees_in", "acme", "income", "category", "Service revenue", 0, now),
        ("acme_reimb", "acme", "income", "category", "Reimbursed expenses", 0, now),
        ("acme_mkt", "acme", "expense", "category", "Marketing", 0, now),
        ("acme_unbilled", "acme", "liability", "payable", "Costs not yet billed", 1, now),
        ("acme_owner", "acme", "equity", "contributions", "Owner contributions", 0, now),
        ("me_rent", "personal", "expense", "category", "Rent", 0, now)])
    db.commit()
    L = Ledger(db, actor="fixture")
    L.post(Entry("2026-02-01", "deposit", "manual", [Line("acme_bank", "1000", "USD", "1000"), Line("acme_owner", "-1000")]))
    # coins received before the supplier billed: held as a liability until the bill
    L.post(Entry("2026-09-24", "journal", "manual", [Line("acme_bank", "37.123456789012", "USD", "37.123456789012"),
                                                     Line("acme_unbilled", "-37.123456789012", "USD", "-37.123456789012")]))
    db.commit()
    db.close()
    return p


@pytest.fixture
def svc(path):
    return DocumentsService(path, AccountingService(path, today=lambda: TODAY))


def rows(path, sql, *args):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in db.execute(sql, args)]
    finally:
        db.close()


def balance(path, account):
    return sum((Decimal(r["amount"]) for r in rows(path, "SELECT l.amount FROM lines l JOIN entries e ON e.id = l.entry_id "
                                                         "WHERE l.account_id = ? AND e.status = 'posted'", account)), Decimal(0))


def invoice(**kw):
    return {"kind": "invoice", "number": "INV-1", "counterparty": "Client Co", "issued_on": "2026-11-20", "due_on": "2026-11-25",
            "lines": [{"description": "Monthly fee, Oct-Nov", "amount": "200.00", "account_id": "acme_fees_in"},
                      {"description": "Costs paid for the client", "amount": "50.00", "account_id": "acme_reimb"}], **kw}


def test_split_is_proportional_to_the_cent_and_exact_for_the_balance():
    assert split(Decimal("100"), [("a", Decimal("200")), ("b", Decimal("50"))]) == [("a", Decimal("80.00")), ("b", Decimal("20.00"))]
    assert split(Decimal("10"), [("a", Decimal("1")), ("b", Decimal("1")), ("c", Decimal("1"))]) == \
        [("a", Decimal("3.33")), ("b", Decimal("3.33")), ("c", Decimal("3.34"))]
    owed = [("a", Decimal("37.123456789012")), ("b", Decimal("0.876543210988"))]
    assert split(Decimal("38"), owed) == owed


def test_an_invoice_posts_nothing_until_paid(svc, path):
    entries = len(rows(path, "SELECT id FROM entries"))
    preview = svc.create(["acme"], "acme", invoice(), ACTOR, dry_run=True)
    assert preview["status"] == "preview" and preview["document"]["total"] == "250"
    assert rows(path, "SELECT id FROM documents") == []
    made = svc.create(["acme"], "acme", invoice(), ACTOR)
    doc = made["document"]
    assert made["status"] == "recorded" and doc["status"] == "open" and doc["balance"] == "250" and doc["overdue"]
    assert len(rows(path, "SELECT id FROM entries")) == entries               # no entry, no balance change
    assert balance(path, "acme_fees_in") == 0
    assert svc.create(["acme"], "acme", invoice(), ACTOR)["status"] == "unchanged"
    with pytest.raises(DocumentError, match="already recorded"):
        svc.create(["acme"], "acme", invoice(counterparty="Someone else"), ACTOR)
    log = rows(path, "SELECT actor, action FROM audit_log WHERE subject = ?", doc["id"])
    assert log == [{"actor": ACTOR, "action": "document_issue"}]
    assert [d["number"] for d in svc.list(["acme"], kind="invoice")] == ["INV-1"] and svc.list(["acme"], kind="bill") == []
    assert svc.list(["personal"]) == []


def test_what_a_document_may_name(svc, path):
    with pytest.raises(DocumentError, match="cannot take an invoice"):
        svc.create(["acme"], "acme", invoice(lines=[{"description": "x", "amount": "1", "account_id": "acme_mkt"}]), ACTOR)
    with pytest.raises(DocumentError, match="no account"):
        svc.create(["acme"], "acme", invoice(lines=[{"description": "x", "amount": "1", "account_id": "me_rent"}]), ACTOR)
    with pytest.raises(DocumentError, match="more than zero"):
        svc.create(["acme"], "acme", invoice(lines=[{"description": "x", "amount": "-5", "account_id": "acme_fees_in"}]), ACTOR)
    with pytest.raises(DocumentError, match="future"):
        svc.create(["acme"], "acme", invoice(issued_on="2026-12-01", due_on=None), ACTOR)
    with pytest.raises(DocumentError, match="before the issue"):
        svc.create(["acme"], "acme", invoice(due_on="2026-11-01"), ACTOR)
    with pytest.raises(DocumentError, match="self-custody|cannot take"):
        svc.create(["acme"], "acme", invoice(lines=[{"description": "x", "amount": "1", "account_id": "dw"}]), ACTOR)
    with pytest.raises(DocumentError, match="not approved"):
        svc.create(["personal"], "acme", invoice(), ACTOR)
    db = store.connect(path)
    db.execute("UPDATE entities SET basis = 'accrual' WHERE id = 'acme'")
    db.commit()
    db.close()
    with pytest.raises(DocumentError, match="accrual"):
        svc.create(["acme"], "acme", invoice(), ACTOR)


def test_paying_an_invoice_files_the_income_on_the_day_paid(svc, path):
    doc = svc.create(["acme"], "acme", invoice(), ACTOR)["document"]
    preview = svc.pay(["acme"], doc["id"], "2026-11-28", "acme_bank", ACTOR, dry_run=True)
    assert preview["status"] == "preview" and preview["document"]["status"] == "paid"
    assert rows(path, "SELECT id FROM document_payments") == []
    paid = svc.pay(["acme"], doc["id"], "2026-11-28", "acme_bank", ACTOR)
    lines = {l["account_id"]: l["amount"] for l in paid["entry"]["lines"]}
    assert lines == {"acme_bank": "250", "acme_fees_in": "-200", "acme_reimb": "-50"}
    assert paid["entry"]["date"] == "2026-11-28" and paid["entry"]["kind"] == "deposit" and paid["entry"]["number"] == "INV-1"
    assert paid["document"]["status"] == "paid" and paid["document"]["balance"] == "0" and not paid["document"]["overdue"]
    assert balance(path, "acme_fees_in") == -200
    with pytest.raises(DocumentError, match="already paid"):
        svc.pay(["acme"], doc["id"], "2026-11-28", "acme_bank", ACTOR)
    assert {r["action"] for r in rows(path, "SELECT action FROM audit_log WHERE subject = ?", doc["id"])} == {"document_issue", "document_payment"}


def test_paid_in_parts_and_a_voided_payment_reopens_it(svc, path):
    acc = AccountingService(path, today=lambda: TODAY)
    doc = svc.create(["acme"], "acme", invoice(), ACTOR)["document"]
    first = svc.pay(["acme"], doc["id"], "2026-11-21", "acme_bank", ACTOR, amount="100")
    assert {l["account_id"]: l["amount"] for l in first["entry"]["lines"]} == {"acme_bank": "100", "acme_fees_in": "-80", "acme_reimb": "-20"}
    assert first["document"]["status"] == "partly_paid" and first["document"]["balance"] == "150"
    with pytest.raises(DocumentError, match="more than"):
        svc.pay(["acme"], doc["id"], "2026-11-22", "acme_bank", ACTOR, amount="151")
    rest = svc.pay(["acme"], doc["id"], "2026-11-22", "acme_bank", ACTOR)
    assert {l["account_id"]: l["amount"] for l in rest["entry"]["lines"]} == {"acme_bank": "150", "acme_fees_in": "-120", "acme_reimb": "-30"}
    assert rest["document"]["status"] == "paid" and [l["paid"] for l in rest["document"]["lines"]] == ["200", "50"]
    acc.void_entry(["acme"], rest["entry"]["id"], "bounced", ACTOR)
    again = svc.get(["acme"], doc["id"])
    assert again["status"] == "partly_paid" and again["balance"] == "150"
    assert [p["entry_status"] for p in again["payments"]] == ["posted", "void"]
    assert svc.pay(["acme"], doc["id"], "2026-11-23", "acme_bank", ACTOR)["document"]["status"] == "paid"


def test_a_bill_files_the_expense_and_clears_what_was_held_for_it(svc, path):
    bill = {"kind": "bill", "number": "S-7", "counterparty": "Supplier", "issued_on": "2026-11-29",
            "lines": [{"description": "Coins received before the bill", "amount": "37.123456789012", "account_id": "acme_unbilled"},
                      {"description": "PR campaign", "amount": "500.876543210988", "account_id": "acme_mkt"}]}
    doc = svc.create(["acme"], "acme", bill, ACTOR)["document"]
    assert doc["total"] == "538" and balance(path, "acme_mkt") == 0
    with pytest.raises(DocumentError, match="not an account money moves through"):
        svc.pay(["acme"], doc["id"], "2026-11-29", "acme_unbilled", ACTOR)
    paid = svc.pay(["acme"], doc["id"], "2026-11-29", "acme_bank", ACTOR)
    assert {l["account_id"]: l["amount"] for l in paid["entry"]["lines"]} == \
        {"acme_bank": "-538", "acme_unbilled": "37.123456789012", "acme_mkt": "500.876543210988"}
    assert paid["entry"]["kind"] == "payment" and balance(path, "acme_unbilled") == 0


def test_linking_an_entry_already_in_the_books(svc, path):
    doc = svc.create(["acme"], "acme", invoice(), ACTOR)["document"]
    db = store.connect(path)
    L = Ledger(db, actor="fixture")
    deposit = Entry("2026-11-27", "deposit", "feed:plaid", [Line("acme_bank", "250", "USD", "250"), Line("acme_fees_in", "-250")])
    L.post(deposit)
    other = Entry("2026-11-27", "deposit", "manual", [Line("chk", "250", "USD", "250"), Line("me_rent", "-250")])
    L.post(other)
    db.commit()
    db.close()
    with pytest.raises(DocumentError, match="No entry"):
        svc.link_payment(["acme", "personal"], doc["id"], other.id, ACTOR)
    assert svc.link_payment(["acme"], doc["id"], deposit.id, ACTOR, dry_run=True)["status"] == "preview"
    linked = svc.link_payment(["acme"], doc["id"], deposit.id, ACTOR)
    assert linked["document"]["status"] == "paid" and linked["document"]["payments"][0]["how"] == "linked"
    assert balance(path, "acme_fees_in") == -250            # the entry is not changed


def test_voiding_a_document(svc, path):
    doc = svc.create(["acme"], "acme", invoice(), ACTOR)["document"]
    svc.pay(["acme"], doc["id"], "2026-11-28", "acme_bank", ACTOR, amount="10")
    with pytest.raises(DocumentError, match="payment in the books"):
        svc.void(["acme"], doc["id"], "wrong client", ACTOR)
    fresh = svc.create(["acme"], "acme", invoice(number="INV-2"), ACTOR)["document"]
    voided = svc.void(["acme"], fresh["id"], "issued twice", ACTOR)
    assert voided["document"]["status"] == "void" and voided["document"]["balance"] == "0"
    with pytest.raises(DocumentError, match="void"):
        svc.pay(["acme"], fresh["id"], "2026-11-28", "acme_bank", ACTOR)
    assert svc.create(["acme"], "acme", invoice(number="INV-2", counterparty="Right client"), ACTOR)["status"] == "recorded"
    assert [d["number"] for d in svc.list(["acme"], status="void")] == ["INV-2"]
    assert {d["number"] for d in svc.list(["acme"], status="open")} == {"INV-1", "INV-2"}


def test_no_payment_in_a_closed_period(svc, path):
    doc = svc.create(["acme"], "acme", invoice(issued_on="2026-02-10", due_on=None), ACTOR)["document"]
    db = store.connect(path)
    db.execute("INSERT INTO periods (entity_id, closed_through) VALUES ('acme', '2026-03-31')")
    db.commit()
    db.close()
    with pytest.raises(AccountingError, match="closed"):
        svc.pay(["acme"], doc["id"], "2026-03-15", "acme_bank", ACTOR)
    assert rows(path, "SELECT id FROM document_payments") == []
    assert svc.pay(["acme"], doc["id"], "2026-04-02", "acme_bank", ACTOR)["document"]["status"] == "paid"


def test_mcp_tools_and_the_apps_listing(client, ledger):  # noqa: F811 (fixtures)
    _, issued = connect(client, books=("acme",), scopes=("books:read", "entries:write", "accounts:write"))
    access = issued["access_token"]
    bank = call(client, access, "account_create", {"book": "acme", "name": "Operating", "kind": "bank"}).json()["result"]["structuredContent"]
    fees = call(client, access, "account_create", {"book": "acme", "name": "Fees", "kind": "income_category"}).json()["result"]["structuredContent"]
    spec = {"kind": "invoice", "number": "A-1", "counterparty": "Client Co", "issued_on": "2026-03-01",
            "lines": [{"description": "Fee", "amount": "250.00", "account_id": fees["id"]}]}
    made = call(client, access, "document_issue", {"book": "acme", "document": spec}).json()["result"]
    assert not made.get("isError"), made
    doc = made["structuredContent"]["document"]
    listed = call(client, access, "documents_list", {"book": "acme", "status": "open"}).json()["result"]["structuredContent"]
    assert [d["number"] for d in listed["documents"]] == ["A-1"]
    paid = call(client, access, "document_pay", {"document_id": doc["id"], "paid_on": "2026-03-05", "account_id": bank["id"]}).json()["result"]
    assert not paid.get("isError"), paid
    assert paid["structuredContent"]["document"]["status"] == "paid"
    page = client.get("/api/v1/documents?book=acme&kind=invoice", headers=owner_headers(client)).json()["documents"]
    assert page[0]["status"] == "paid" and page[0]["payments"][0]["entry_status"] == "posted"
    assert client.get("/api/v1/documents?book=nope", headers=owner_headers(client)).status_code == 404
    _, reader = connect(client, books=("acme",), scopes=("books:read",))
    refused = call(client, reader["access_token"], "document_issue", {"book": "acme", "document": {**spec, "number": "A-2"}}).json()["result"]
    assert refused["isError"] and "entries:write" in refused["content"][0]["text"]
