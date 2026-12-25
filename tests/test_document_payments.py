"""Bank transactions that pay an open bill or invoice: recorded by the bank feed split by the document's lines when the
wording names it (its counterparty or number), offered on the question when only the amount fits, answered from the
question, never for another amount or a paid document — and a question asked before the bill was recorded is settled
once it is."""

import json

import pytest

from finsoft.accounting.service import AccountingService
from finsoft.documents.service import DocumentsService
from test_plaid import rows, setup, status_of, tx

ACTOR = "mcp:Test accountant"


@pytest.fixture
def world(tmp_path):
    ledger, secrets, plaid, feed = setup(tmp_path)
    feed.add_item("public-sandbox-123", {"institution_id": "ins_1", "name": "Test Bank"})
    feed.map_account("p-chk", "chk")
    docs = DocumentsService(ledger, AccountingService(ledger, today=lambda: "2026-04-05"), today=lambda: "2026-04-05")
    return ledger, plaid, feed, docs


def bill(docs, number="ACME-77", total=("100.00", "50.00"), counterparty="Acme Supplies, LLC", kind="bill"):
    accounts = ("groceries", "fuel") if kind == "bill" else ("salary", "salary")
    spec = {"kind": kind, "number": number, "counterparty": counterparty, "issued_on": "2026-03-25",
            "lines": [{"description": f"Line {n}", "amount": a, "account_id": c} for n, (a, c) in enumerate(zip(total, accounts), 1)]}
    return docs.create(["personal"], "personal", spec, ACTOR)["document"]["id"]


def arrive(plaid, feed, *txs, cursor="c"):
    plaid.pages = [{"added": list(txs), "next_cursor": cursor}]
    feed.run()


def lines(ledger, tid):
    return sorted((r["account_id"], r["amount"]) for r in rows(
        ledger, "SELECT l.account_id, l.amount FROM bank_transactions t JOIN lines l ON l.entry_id = t.entry_id WHERE t.id = ?", tid))


def status(docs, doc):
    return docs.get(["personal"], doc)["status"]


def test_a_payment_naming_the_bill_is_recorded_by_its_lines(world):
    ledger, plaid, feed, docs = world
    doc = bill(docs)
    arrive(plaid, feed, tx("t-1", "p-chk", "2026-04-01", 150, "ACME SUPPLIES ONLINE PMT"))
    assert status_of(ledger, "t-1") == "posted"
    assert lines(ledger, "t-1") == [("chk", "-150"), ("fuel", "50"), ("groceries", "100")]
    e = rows(ledger, "SELECT e.payee, e.memo, e.number, e.description, e.payee_id FROM entries e JOIN bank_transactions t "
                     "ON t.entry_id = e.id WHERE t.id = 't-1'")[0]
    assert (e["payee"], e["memo"], e["number"], e["description"]) == ("Acme Supplies, LLC", "Bill ACME-77 paid", "ACME-77",
                                                                      "ACME SUPPLIES ONLINE PMT") and e["payee_id"]
    assert status(docs, doc) == "paid"
    assert rows(ledger, "SELECT how FROM document_payments") == [{"how": "posted"}]


def test_the_number_alone_names_it_and_an_invoice_is_paid_into_the_bank(world):
    ledger, plaid, feed, docs = world
    bill(docs)
    inv = bill(docs, number="INV-2026-004", total=("200.00", "50.00"), counterparty="Client Co", kind="invoice")
    arrive(plaid, feed, tx("t-1", "p-chk", "2026-04-01", 150, "Invoice ACME-77; Merchant name: Somebody"),
           tx("t-2", "p-chk", "2026-04-02", -250, "DEPOSIT INV 2026 004"))
    assert status_of(ledger, "t-1") == "posted" and status_of(ledger, "t-2") == "posted"
    assert lines(ledger, "t-2") == [("chk", "250"), ("salary", "-200"), ("salary", "-50")]
    assert status(docs, inv) == "paid"


def test_only_the_amount_fits_the_question_offers_the_bill(world):
    ledger, plaid, feed, docs = world
    doc = bill(docs)
    arrive(plaid, feed, tx("t-1", "p-chk", "2026-04-01", 150, "ONLINE PAYMENT 8812"),
           tx("t-2", "p-chk", "2026-04-01", 149.99, "ACME SUPPLIES ONLINE PMT"))       # another amount: not this bill
    q = rows(ledger, "SELECT q.id, q.payload FROM questions q JOIN bank_transactions t ON t.question_id = q.id WHERE t.id = 't-1'")[0]
    payload = json.loads(q["payload"])
    assert payload["options"][0] == "document" and payload["suggestion"] == {"action": "document", "document_id": doc}
    assert payload["document"]["number"] == "ACME-77" and payload["document"]["sure"] is False
    other = json.loads(rows(ledger, "SELECT q.payload FROM questions q JOIN bank_transactions t ON t.question_id = q.id "
                                    "WHERE t.id = 't-2'")[0]["payload"])
    assert "document" not in other["options"] and "document" not in other
    with pytest.raises(ValueError, match="still owes exactly"):
        feed.answer(q["id"], {"action": "document", "document_id": "doc_nope"})
    feed.answer(q["id"], {"action": "document", "document_id": doc})
    assert status_of(ledger, "t-1") == "posted" and status(docs, doc) == "paid"
    assert lines(ledger, "t-1") == [("chk", "-150"), ("fuel", "50"), ("groceries", "100")]


def test_a_question_asked_before_the_bill_was_recorded_is_settled_by_it(world):
    ledger, plaid, feed, docs = world
    arrive(plaid, feed, tx("t-1", "p-chk", "2026-04-01", 150, "ACME SUPPLIES ONLINE PMT"))
    assert status_of(ledger, "t-1") == "question"
    doc = bill(docs)
    feed.classify()
    assert status_of(ledger, "t-1") == "posted" and status(docs, doc) == "paid"
    answer = json.loads(rows(ledger, "SELECT q.answer FROM questions q JOIN bank_transactions t ON t.question_id = q.id "
                                     "WHERE t.id = 't-1'")[0]["answer"])
    assert answer == {"action": "document", "document_id": doc, "by_rule": True}


def test_a_paid_bill_is_not_paid_again_and_a_part_payment_is_asked(world):
    ledger, plaid, feed, docs = world
    doc = bill(docs)
    arrive(plaid, feed, tx("t-1", "p-chk", "2026-04-01", 150, "ACME SUPPLIES ONLINE PMT"),
           tx("t-2", "p-chk", "2026-04-03", 150, "ACME SUPPLIES ONLINE PMT"),           # the same again: the bill is paid
           tx("t-3", "p-chk", "2026-04-03", 75, "ACME SUPPLIES ONLINE PMT"))            # a part: asked, not guessed
    assert status_of(ledger, "t-1") == "posted" and status(docs, doc) == "paid"
    assert status_of(ledger, "t-2") == "question" and status_of(ledger, "t-3") == "question"
    assert len(rows(ledger, "SELECT id FROM document_payments")) == 1
