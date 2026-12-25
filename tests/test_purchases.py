"""Purchases: itemised orders matched to card transactions from the bank feed and filed by their items — whichever
arrives first — with de-duplication, re-filing what a rule filed, asking about what the owner filed, shipments,
refunds, unknown categories and the checks on what is submitted."""

import copy
import json
from decimal import Decimal

import pytest

from finsoft.evidence import EvidenceStore
from finsoft.purchases.service import PurchaseError, PurchasesService
from test_plaid import balanced, rows, setup, status_of, tx

ACTOR = "mcp:Test agent"
ORDER = {"merchant": "Shopmart", "order_ref": "A-1", "ordered_on": "2026-04-01",
         "items": [{"name": "Apples", "amount": "30.00", "category": "Groceries"},
                   {"name": "Motor oil", "amount": "20.00", "category": "Auto:Fuel"}],
         "tax": "5.00", "total": "55.00", "payments": [{"amount": "55.00", "paid_on": "2026-04-02", "card_last4": "4242"}]}


@pytest.fixture
def world(tmp_path):
    ledger, secrets, plaid, feed = setup(tmp_path)
    feed.add_item("public-sandbox-123", {"name": "Test Bank"})
    feed.map_account("p-visa", "visa")
    feed.map_account("p-chk", "chk")
    service = PurchasesService(ledger, EvidenceStore(tmp_path / "data"), banks=feed, today=lambda: "2026-04-05")
    return ledger, plaid, feed, service


def charge(plaid, feed, tid="t-1", amount=55.00, day="2026-04-03", account="p-visa", name="SHOPMART*AB12 SEATTLE", merchant="Shopmart"):
    plaid.pages = [{"added": [tx(tid, account, day, amount, name, merchant)], "next_cursor": f"c-{tid}"}]
    feed.run()


def lines(ledger, tid):
    return sorted((r["name"], str(Decimal(r["amount"]).quantize(Decimal("0.01"))), r["memo"]) for r in rows(
        ledger, "SELECT a.name, l.amount, l.memo FROM bank_transactions t JOIN entries e ON e.id = t.entry_id JOIN lines l ON l.entry_id = e.id "
                "JOIN accounts a ON a.id = l.account_id WHERE t.id = ? AND e.status = 'posted' AND a.type = 'expense'", tid))


def payment(service, order_ref="A-1"):
    return service.status(["personal"], order_refs=[order_ref])[0]["payments"]


def test_order_first_then_the_charge_is_filed_by_its_items(world):
    ledger, plaid, feed, service = world
    result = service.submit(["personal"], [ORDER], ACTOR)["purchases"][0]
    assert result["outcome"] == "stored" and result["payments"][0]["status"] == "unmatched"
    charge(plaid, feed)
    assert status_of(ledger, "t-1") == "posted"
    assert lines(ledger, "t-1") == [("Fuel", "22.00", "Motor oil"), ("Groceries", "33.00", "Apples")]      # tax spread by amount
    entry = rows(ledger, "SELECT e.payee, e.memo, e.origin FROM bank_transactions t JOIN entries e ON e.id = t.entry_id WHERE t.id = 't-1'")[0]
    assert entry == {"payee": "Shopmart", "memo": "Shopmart order A-1", "origin": "feed:plaid"}
    paid = payment(service)[0]
    assert paid["status"] == "matched" and paid["charge"]["mask"] == "4242" and {f["category"] for f in paid["filed"]} == {"Groceries", "Fuel"}
    assert service.status(["personal"])[0]["status"] == "matched"
    assert balanced(ledger)


def test_charge_first_while_asked_is_filed_when_the_order_arrives(world):
    ledger, plaid, feed, service = world
    charge(plaid, feed)
    assert status_of(ledger, "t-1") == "question"
    qid = rows(ledger, "SELECT question_id FROM bank_transactions WHERE id = 't-1'")[0]["question_id"]
    service.submit(["personal"], [ORDER], ACTOR)
    assert status_of(ledger, "t-1") == "posted" and lines(ledger, "t-1")[1][:2] == ("Groceries", "33.00")
    assert rows(ledger, "SELECT status FROM questions WHERE id = ?", qid)[0]["status"] == "answered"
    assert payment(service)[0]["status"] == "matched"


def test_a_charge_a_rule_filed_is_re_filed(world):
    ledger, plaid, feed, service = world
    charge(plaid, feed, tid="t-0", amount=12.00, day="2026-03-25")
    qid = rows(ledger, "SELECT question_id FROM bank_transactions WHERE id = 't-0'")[0]["question_id"]
    feed.answer(qid, {"action": "payment", "category_id": "groceries", "always": True})
    charge(plaid, feed)
    assert lines(ledger, "t-1") == [("Groceries", "55.00", None)]                    # the rule
    first = rows(ledger, "SELECT entry_id FROM bank_transactions WHERE id = 't-1'")[0]["entry_id"]
    service.submit(["personal"], [ORDER], ACTOR)
    assert rows(ledger, "SELECT status FROM entries WHERE id = ?", first)[0]["status"] == "void"
    assert lines(ledger, "t-1") == [("Fuel", "22.00", "Motor oil"), ("Groceries", "33.00", "Apples")]
    assert payment(service)[0]["status"] == "matched" and balanced(ledger)


@pytest.mark.parametrize("choice", ["accept", "reject"])
def test_a_charge_the_owner_filed_is_asked_about(world, choice):
    ledger, plaid, feed, service = world
    charge(plaid, feed)
    qid = rows(ledger, "SELECT question_id FROM bank_transactions WHERE id = 't-1'")[0]["question_id"]
    feed.answer(qid, {"action": "payment", "category_id": "auto"})
    service.submit(["personal"], [ORDER], ACTOR)
    assert lines(ledger, "t-1") == [("Auto", "55.00", None)]                         # not changed unasked
    ask = rows(ledger, "SELECT id, kind, payload FROM questions WHERE origin = 'purchases' AND status = 'open'")
    assert len(ask) == 1 and ask[0]["kind"] == "purchase_refile" and payment(service)[0]["status"] == "asked"
    service.answer(ask[0]["id"], {"action": choice})
    if choice == "accept":
        assert lines(ledger, "t-1") == [("Fuel", "22.00", "Motor oil"), ("Groceries", "33.00", "Apples")]
        assert payment(service)[0]["status"] == "matched"
    else:
        assert lines(ledger, "t-1") == [("Auto", "55.00", None)] and payment(service)[0]["status"] == "kept"
    assert balanced(ledger)


def test_unknown_categories_are_asked_with_the_split_suggested(world):
    ledger, plaid, feed, service = world
    order = copy.deepcopy(ORDER)
    order["items"][1]["category"] = "Car stuff"
    service.submit(["personal"], [order], ACTOR)
    charge(plaid, feed)
    assert status_of(ledger, "t-1") == "question" and payment(service)[0]["status"] == "asked"
    q = rows(ledger, "SELECT id, payload FROM questions WHERE origin = 'bank' AND status = 'open'")[0]
    suggestion = json.loads(q["payload"])["suggestion"]
    assert suggestion["splits"] == [{"category_id": "groceries", "amount": "33.00", "memo": "Apples"},
                                    {"category_id": None, "amount": "22.00", "memo": "Motor oil"}]
    feed.answer(q["id"], {"action": "payment", "splits": [{"category_id": "groceries", "amount": "33.00"}, {"category_id": "auto", "amount": "22.00"}]})
    feed.classify()
    assert payment(service)[0]["status"] == "matched"


def test_shipments_and_a_refund(world):
    ledger, plaid, feed, service = world
    order = copy.deepcopy(ORDER)
    order["items"] = [{"item_ref": "B1", "name": "Apples", "amount": "30.00", "category": "Groceries"},
                      {"item_ref": "B2", "name": "Motor oil", "amount": "20.00", "category": "Auto:Fuel"}]
    order["tax"], order["total"] = "0", "50.00"
    order["payments"] = [{"payment_ref": "s1", "amount": "30.00", "paid_on": "2026-04-02", "items": ["B1"]},
                         {"payment_ref": "s2", "amount": "20.00", "paid_on": "2026-04-03", "items": ["B2"]},
                         {"payment_ref": "r1", "kind": "refund", "amount": "20.00", "paid_on": "2026-04-04", "items": ["B2"]}]
    service.submit(["personal"], [order], ACTOR)
    plaid.pages = [{"added": [tx("t-a", "p-visa", "2026-04-02", 30.00, "SHOPMART", "Shopmart"),
                              tx("t-b", "p-visa", "2026-04-04", 20.00, "SHOPMART", "Shopmart"),
                              tx("t-r", "p-visa", "2026-04-05", -20.00, "SHOPMART REFUND", "Shopmart")], "next_cursor": "c9"}]
    feed.run()
    assert lines(ledger, "t-a") == [("Groceries", "30.00", "Apples")]
    assert lines(ledger, "t-b") == [("Fuel", "20.00", "Motor oil")]
    assert lines(ledger, "t-r") == [("Fuel", "-20.00", "Motor oil")]
    assert {p["payment_ref"]: p["status"] for p in payment(service)} == {"s1": "matched", "s2": "matched", "r1": "matched"}
    assert balanced(ledger)


def test_resubmitting_is_safe_and_a_change_re_files(world):
    ledger, plaid, feed, service = world
    service.submit(["personal"], [ORDER], ACTOR)
    charge(plaid, feed)
    first = rows(ledger, "SELECT entry_id FROM bank_transactions WHERE id = 't-1'")[0]["entry_id"]
    assert service.submit(["personal"], [ORDER], ACTOR)["purchases"][0]["outcome"] == "unchanged"
    assert rows(ledger, "SELECT entry_id FROM bank_transactions WHERE id = 't-1'")[0]["entry_id"] == first
    changed = copy.deepcopy(ORDER)
    changed["items"][1]["category"] = "Groceries"
    assert service.submit(["personal"], [changed], ACTOR)["purchases"][0]["outcome"] == "updated"
    assert rows(ledger, "SELECT status FROM entries WHERE id = ?", first)[0]["status"] == "void"
    assert lines(ledger, "t-1") == [("Groceries", "55.00", "Apples; Motor oil")]
    assert rows(ledger, "SELECT count(*) n FROM purchases")[0]["n"] == 1 and rows(ledger, "SELECT count(*) n FROM purchase_items")[0]["n"] == 2
    assert balanced(ledger)


def test_several_fitting_charges_are_not_guessed(world):
    ledger, plaid, feed, service = world
    plaid.pages = [{"added": [tx("t-x", "p-visa", "2026-04-03", 55.00, "SHOPMART", "Shopmart"),
                              tx("t-y", "p-visa", "2026-04-03", 55.00, "SHOPMART", "Shopmart")], "next_cursor": "c5"}]
    feed.run()
    service.submit(["personal"], [ORDER], ACTOR)
    assert payment(service)[0]["status"] == "ambiguous"
    assert status_of(ledger, "t-x") == "question" and status_of(ledger, "t-y") == "question"


def test_only_the_approved_books_charges_match(world):
    ledger, plaid, feed, service = world
    service.submit(["acme"], [ORDER], ACTOR)
    charge(plaid, feed)
    assert status_of(ledger, "t-1") == "question"                          # a personal card: not the company's order
    assert service.status(["personal"]) == []


def test_gift_cards_and_card_digits(world):
    ledger, plaid, feed, service = world
    order = copy.deepcopy(ORDER)
    order["payments"] = [{"amount": "50.00", "paid_on": "2026-04-02", "card_last4": "0000"},
                         {"amount": "5.00", "paid_on": "2026-04-02", "method": "gift_card"}]
    service.submit(["personal"], [order], ACTOR)
    charge(plaid, feed, amount=50.00)
    assert status_of(ledger, "t-1") == "question"                          # ••0000 is the checking account, not card ••4242
    assert {p["method"]: p["status"] for p in payment(service)} == {"card": "unmatched", "gift_card": "not_banked"}


@pytest.mark.parametrize("change, message", [
    ({"total": "56.00"}, "not the total"),
    ({"payments": [{"amount": "60.00", "paid_on": "2026-04-02"}]}, "more than the total"),
    ({"payments": [{"amount": "55.00", "paid_on": "2026-04-02", "card_last4": "42"}]}, "last 4 digits"),
    ({"payments": [{"amount": "55.00", "paid_on": "2026-04-02", "items": ["9"]}]}, "not in the order"),
    ({"ordered_on": "2026-05-01"}, "future"),
    ({"items": []}, "1 to 300"),
    ({"tax": "1.234"}, "two decimals"),
    ({"url": "javascript:x"}, "http"),
])
def test_orders_are_checked_one_by_one(world, change, message):
    ledger, plaid, feed, service = world
    bad = {**copy.deepcopy(ORDER), **change, "order_ref": "BAD"}
    results = service.submit(["personal"], [bad, ORDER], ACTOR)["purchases"]
    assert results[0]["outcome"] == "rejected" and message in results[0]["reason"]
    assert results[1]["outcome"] == "stored"


def test_unmatched_charges_and_categories(world):
    ledger, plaid, feed, service = world
    plaid.pages = [{"added": [tx("t-u", "p-visa", "2026-04-03", 19.99, "AMZ MKTP SHOPMART", None),
                              tx("t-v", "p-visa", "2026-04-03", 8.00, "COFFEE", "Coffee")], "next_cursor": "c7"}]
    feed.run()
    found = service.unmatched_charges(["personal"], "Shopmart")
    assert [(c["date"], c["amount"], c["card_last4"]) for c in found] == [("2026-04-03", "19.99", "4242")]
    assert service.unmatched_charges(["acme"], "Shopmart") == []
    cats = service.categories(["personal"])
    assert {"id": "fuel", "name": "Fuel", "path": "Auto:Fuel", "type": "expense", "book": "personal"} in cats
    with pytest.raises(PurchaseError):
        service.categories(["personal"], book="acme")


def test_large_charges_are_still_asked(world):
    ledger, plaid, feed, service = world
    feed.set_review_above("50", book="personal")
    service.submit(["personal"], [ORDER], ACTOR)
    charge(plaid, feed)
    assert status_of(ledger, "t-1") == "question" and payment(service)[0]["status"] == "asked"
    q = rows(ledger, "SELECT payload FROM questions WHERE origin = 'bank' AND status = 'open'")[0]
    assert [s["category_id"] for s in json.loads(q["payload"])["suggestion"]["splits"]] == ["groceries", "fuel"]


def test_unknown_card_digits_do_not_block_a_match(world):
    ledger, plaid, feed, service = world
    order = copy.deepcopy(ORDER)
    order["payments"][0]["card_last4"] = "9191"                           # a number FinSoft does not know (a virtual card)
    service.submit(["personal"], [order], ACTOR)
    charge(plaid, feed)
    assert lines(ledger, "t-1") == [("Fuel", "22.00", "Motor oil"), ("Groceries", "33.00", "Apples")]
    assert payment(service)[0]["status"] == "matched"


def test_another_card_number_singles_out_the_card(world):
    ledger, plaid, feed, service = world
    charge(plaid, feed, tid="t-0", amount=12.00, day="2026-03-25")
    qid = rows(ledger, "SELECT question_id FROM bank_transactions WHERE id = 't-0'")[0]["question_id"]
    feed.answer(qid, {"action": "payment", "category_id": "groceries", "always": True})   # a rule files Shopmart
    plaid.pages = [{"added": [tx("t-v", "p-visa", "2026-04-03", 55.00, "SHOPMART", "Shopmart"),
                              tx("t-c", "p-chk", "2026-04-03", 55.00, "SHOPMART", "Shopmart")], "next_cursor": "c9"}]
    feed.run()
    assert lines(ledger, "t-v") == [("Groceries", "55.00", None)] and lines(ledger, "t-c") == [("Groceries", "55.00", None)]
    order = copy.deepcopy(ORDER)
    order["payments"][0]["card_last4"] = "9191"
    service.submit(["personal"], [order], ACTOR)
    assert payment(service)[0]["status"] == "ambiguous"                   # unknown digits, two cards fit: not guessed
    out = feed.card_number("p-visa", "9191", "virtual card", actor="owner")
    feed.classify()
    visa = next(a for i in out["items"] for a in i["accounts"] if a["id"] == "p-visa")
    assert visa["card_numbers"][0]["last4"] == "9191" and visa["card_numbers"][0]["note"] == "virtual card"
    assert lines(ledger, "t-v") == [("Fuel", "22.00", "Motor oil"), ("Groceries", "33.00", "Apples")]
    assert lines(ledger, "t-c") == [("Groceries", "55.00", None)]
    assert payment(service)[0]["status"] == "matched" and balanced(ledger)
    assert rows(ledger, "SELECT actor FROM audit_log WHERE action = 'bank_card_number'")[0]["actor"] == "owner"
    # ••9191 is now the visa's: the checking account no longer fits it
    order2 = {**copy.deepcopy(ORDER), "order_ref": "A-2"}
    order2["payments"][0]["card_last4"] = "9191"
    service.submit(["personal"], [order2], ACTOR)
    charge(plaid, feed, tid="t-c2", account="p-chk", day="2026-04-04")
    assert payment(service, "A-2")[0]["status"] == "unmatched"
    cards = service.cards(["personal"])
    assert {(c["name"], c["last4"]): [n["last4"] for n in c["other_numbers"]] for c in cards}[("Visa Signature", "4242")] == ["9191"]
    feed.card_number("p-visa", "9191", remove=True)
    assert service.cards(["personal"])[[c["last4"] for c in cards].index("4242")]["other_numbers"] == []


@pytest.mark.parametrize("account, last4, message", [
    ("p-visa", "4242", "already this account's number"),
    ("p-visa", "0000", "already the number of Plaid Checking"),
    ("p-visa", "12a4", "last 4 digits"),
    ("p-sav", "5555", "Map the account"),
])
def test_card_numbers_are_checked(world, account, last4, message):
    ledger, plaid, feed, service = world
    with pytest.raises(ValueError, match=message):
        feed.card_number(account, last4)
    feed.card_number("p-chk", "3333")
    with pytest.raises(ValueError, match="already the number of Plaid Checking"):
        feed.card_number("p-visa", "3333")


def test_a_charge_already_filed_as_its_items_is_linked_not_asked(world):
    ledger, plaid, feed, service = world
    charge(plaid, feed)
    qid = rows(ledger, "SELECT question_id FROM bank_transactions WHERE id = 't-1'")[0]["question_id"]
    feed.answer(qid, {"action": "payment", "category_id": "groceries"})               # the owner files it
    order = {**copy.deepcopy(ORDER), "items": [{"name": "Apples", "amount": "50.00", "category": "Groceries"}], "total": "55.00"}
    service.submit(["personal"], [order], ACTOR)
    assert rows(ledger, "SELECT count(*) AS n FROM questions WHERE origin = 'purchases'")[0]["n"] == 0
    paid = payment(service)[0]
    assert paid["status"] == "matched" and paid["reason"] == "already filed as its items"
    assert lines(ledger, "t-1") == [("Groceries", "55.00", None)]                    # the owner's entry, unchanged


def test_an_open_refile_question_closes_once_the_filing_matches(world):
    ledger, plaid, feed, service = world
    charge(plaid, feed)
    qid = rows(ledger, "SELECT question_id FROM bank_transactions WHERE id = 't-1'")[0]["question_id"]
    feed.answer(qid, {"action": "payment", "category_id": "auto"})
    order = {**copy.deepcopy(ORDER), "items": [{"name": "Apples", "amount": "50.00", "category": "Groceries"}]}
    service.submit(["personal"], [order], ACTOR)
    ask = rows(ledger, "SELECT id, external_id FROM questions WHERE origin = 'purchases' AND status = 'open'")
    assert len(ask) == 1
    from finsoft.purchases import matching
    import sqlite3
    db = sqlite3.connect(ledger)
    db.row_factory = sqlite3.Row
    view = matching.refile_view(db, ask[0]["external_id"])
    assert view["tax"] == "5.00" and view["items"][0]["category"] == "Groceries"
    assert view["proposed"] == [{"category": "Groceries", "amount": "55.00"}]
    # the owner moves the charge to Groceries in the register: the question has nothing left to ask
    entry = rows(ledger, "SELECT entry_id FROM bank_transactions WHERE id = 't-1'")[0]["entry_id"]
    db.execute("UPDATE lines SET account_id = 'groceries' WHERE entry_id = ? AND account_id = 'auto'", (entry,))
    db.commit()
    feed.classify()
    assert rows(ledger, "SELECT status FROM questions WHERE id = ?", ask[0]["id"])[0]["status"] == "dismissed"
    assert payment(service)[0]["status"] == "matched"


def test_an_order_without_payments_expects_its_total(world):
    ledger, plaid, feed, service = world
    order = {k: v for k, v in copy.deepcopy(ORDER).items() if k != "payments"}
    service.submit(["personal"], [order], ACTOR)
    expected = payment(service)
    assert [(p["payment_ref"], p["amount"], p["paid_on"], p["status"]) for p in expected] == [("expected:total", "55.00", "2026-04-01", "unmatched")]
    charge(plaid, feed, day="2026-04-20")                                           # charged on shipping, weeks later
    assert lines(ledger, "t-1") == [("Fuel", "22.00", "Motor oil"), ("Groceries", "33.00", "Apples")]
    assert payment(service)[0]["status"] == "matched" and service.status(["personal"])[0]["status"] == "matched"


def test_the_merchants_payments_replace_the_expected_charge(world):
    ledger, plaid, feed, service = world
    order = {k: v for k, v in copy.deepcopy(ORDER).items() if k != "payments"}
    service.submit(["personal"], [order], ACTOR)
    service.submit(["personal"], [ORDER], ACTOR)
    assert [p["payment_ref"] for p in payment(service)] == ["charge:2026-04-02:55.00"]


def test_orders_stored_without_payments_are_matched_when_the_feed_runs(world):
    ledger, plaid, feed, service = world
    charge(plaid, feed, tid="t-0", amount=12.00, day="2026-03-25")
    qid = rows(ledger, "SELECT question_id FROM bank_transactions WHERE id = 't-0'")[0]["question_id"]
    feed.answer(qid, {"action": "payment", "category_id": "groceries", "always": True})
    charge(plaid, feed)                                                             # a rule files it
    order = {k: v for k, v in copy.deepcopy(ORDER).items() if k != "payments"}
    service.submit(["personal"], [order], ACTOR)
    import sqlite3
    db = sqlite3.connect(ledger)
    db.execute("DELETE FROM purchase_payments")                                     # as stored before FinSoft expected totals
    db.commit()
    feed.classify()
    assert lines(ledger, "t-1") == [("Fuel", "22.00", "Motor oil"), ("Groceries", "33.00", "Apples")]
    assert payment(service)[0]["status"] == "matched"


def test_fees_are_spread_over_the_items(world):
    ledger, plaid, feed, service = world
    order = {**copy.deepcopy(ORDER), "tax": "4.00", "fees": "1.00"}
    service.submit(["personal"], [order], ACTOR)
    charge(plaid, feed)
    assert lines(ledger, "t-1") == [("Fuel", "22.00", "Motor oil"), ("Groceries", "33.00", "Apples")]
    assert service.status(["personal"])[0]["fees"] == "1.00"


def test_a_fee_sent_as_an_item_is_an_order_fee(world):
    ledger, plaid, feed, service = world
    order = copy.deepcopy(ORDER)
    order["items"].append({"name": "CO Retail Delivery Fees", "amount": "0.31", "category": "Misc"})
    order["tax"], order["total"] = "4.69", "55.00"
    order["payments"][0]["items"] = ["1", "2", "3"]
    service.submit(["personal"], [order], ACTOR)
    stored = service.status(["personal"])[0]
    assert [i["name"] for i in stored["items"]] == ["Apples", "Motor oil"] and stored["fees"] == "0.31"
    charge(plaid, feed)
    assert lines(ledger, "t-1") == [("Fuel", "22.00", "Motor oil"), ("Groceries", "33.00", "Apples")]
    # the same order again is unchanged; an order of nothing but a fee keeps it as its item
    assert service.submit(["personal"], [order], ACTOR)["purchases"][0]["outcome"] == "unchanged"
    only = {"merchant": "Shopmart", "order_ref": "FEE", "ordered_on": "2026-04-01", "total": "0.31",
            "items": [{"name": "Bag fee", "amount": "0.31", "category": "Misc"}]}
    assert service.submit(["personal"], [only], ACTOR)["purchases"][0]["outcome"] == "stored"


def test_a_card_of_another_book_is_not_waited_for(world):
    ledger, plaid, feed, service = world
    feed.map_account("p-biz", new={"name": "Acme checking", "entity_id": "acme"})      # the company's account, ••4343
    order = copy.deepcopy(ORDER)
    order["payments"][0]["card_last4"] = "4343"
    service.submit(["personal"], [order], ACTOR)
    paid = payment(service)[0]
    assert paid["status"] == "elsewhere" and "Acme checking ••4343" in paid["reason"]
    assert service.status(["personal"])[0]["status"] == "matched"                 # nothing left to wait for
    charge(plaid, feed, account="p-biz")
    assert payment(service)[0]["status"] == "elsewhere"                          # the company's charge stays the company's
    # approved for the company's book too: matched there
    service.submit(["personal", "acme"], [order], ACTOR)
    assert payment(service)[0]["status"] in ("matched", "asked", "unmatched") and payment(service)[0]["status"] != "elsewhere"


@pytest.mark.parametrize("marked_first", [True, False])
def test_a_charge_filed_to_a_catch_all_is_re_filed_without_asking(world, marked_first):
    from finsoft.ledger.store import Editor
    ledger, plaid, feed, service = world
    charge(plaid, feed)
    qid = rows(ledger, "SELECT question_id FROM bank_transactions WHERE id = 't-1'")[0]["question_id"]
    feed.answer(qid, {"action": "payment", "category_id": "auto"})               # the owner filed it to Auto
    editor = Editor(ledger)
    if marked_first:
        editor.set_catch_all("auto", True)
    service.submit(["personal"], [ORDER], ACTOR)
    if not marked_first:
        assert payment(service)[0]["status"] == "asked"
        editor.set_catch_all("auto", True)
        feed.classify()                                                        # the open question resolves itself
    assert lines(ledger, "t-1") == [("Fuel", "22.00", "Motor oil"), ("Groceries", "33.00", "Apples")]
    assert payment(service)[0]["status"] == "matched"
    assert rows(ledger, "SELECT count(*) AS n FROM questions WHERE origin = 'purchases' AND status = 'open'")[0]["n"] == 0
    assert balanced(ledger)


def test_only_categories_are_catch_alls(world):
    from finsoft.ledger.store import Editor, LedgerError
    ledger, plaid, feed, service = world
    with pytest.raises(LedgerError, match="Only a category"):
        Editor(ledger).set_catch_all("chk", True)


def test_a_charge_from_before_the_feed_start_is_posted_again_when_re_filed(world):
    from finsoft.ledger.store import Editor
    import sqlite3
    ledger, plaid, feed, service = world
    charge(plaid, feed)
    qid = rows(ledger, "SELECT question_id FROM bank_transactions WHERE id = 't-1'")[0]["question_id"]
    feed.answer(qid, {"action": "payment", "category_id": "auto"})
    db = sqlite3.connect(ledger)                                    # as if imported: the feed starts after this charge
    db.execute("UPDATE bank_accounts SET start = '2026-05-01' WHERE id = 'p-visa'")
    db.execute("UPDATE entries SET origin = 'seed:test' WHERE id = (SELECT entry_id FROM bank_transactions WHERE id = 't-1')")
    db.execute("UPDATE bank_transactions SET status = 'covered' WHERE id = 't-1'")
    db.commit()
    Editor(ledger).set_catch_all("auto", True)
    service.submit(["personal"], [ORDER], ACTOR)
    assert status_of(ledger, "t-1") == "posted"
    assert lines(ledger, "t-1") == [("Fuel", "22.00", "Motor oil"), ("Groceries", "33.00", "Apples")]
    assert payment(service)[0]["status"] == "matched" and balanced(ledger)
    feed.classify()                                                 # and stays posted on the next runs
    assert status_of(ledger, "t-1") == "posted" and payment(service)[0]["status"] == "matched"


def test_a_released_charge_is_posted_even_when_the_order_was_resolved_without_the_feed(world):
    """The catch-all is marked with no feed attached: the question is answered, the charge released; the next feed run
    posts it from the order (it is never left out of the books)."""
    from finsoft.ledger.store import Editor
    import sqlite3
    ledger, plaid, feed, service = world
    charge(plaid, feed)
    qid = rows(ledger, "SELECT question_id FROM bank_transactions WHERE id = 't-1'")[0]["question_id"]
    feed.answer(qid, {"action": "payment", "category_id": "auto"})
    db = sqlite3.connect(ledger)
    db.execute("UPDATE bank_accounts SET start = '2026-05-01' WHERE id = 'p-visa'")
    db.execute("UPDATE entries SET origin = 'seed:test' WHERE id = (SELECT entry_id FROM bank_transactions WHERE id = 't-1')")
    db.execute("UPDATE bank_transactions SET status = 'covered' WHERE id = 't-1'")
    db.commit()
    PurchasesService(ledger, None, today=lambda: "2026-04-05").submit(["personal"], [ORDER], ACTOR)    # no feed: asked
    Editor(ledger).set_catch_all("auto", True)
    feed.classify()
    feed.classify()
    assert status_of(ledger, "t-1") == "posted"
    assert lines(ledger, "t-1") == [("Fuel", "22.00", "Motor oil"), ("Groceries", "33.00", "Apples")]
    assert balanced(ledger)


def books_charge(ledger, day, amount, category, payee="Shopmart.com", account="visa"):
    """A card charge in the books with no bank feed transaction (as imported from an earlier program)."""
    from finsoft.ledger.store import Entry, Ledger, Line
    import sqlite3
    db = sqlite3.connect(ledger)
    db.row_factory = sqlite3.Row
    with db:
        entry = Ledger(db, "seed").post(Entry(day, "payment", "seed:test", [Line(account, -Decimal(amount), "USD", -Decimal(amount), "cash"),
                                                                           Line(category, Decimal(amount), role="counter")], payee=payee))
    return entry


def entry_lines(ledger, entry_id):
    return sorted((r["name"], str(Decimal(r["amount"]).quantize(Decimal("0.01"))), r["memo"]) for r in rows(
        ledger, "SELECT a.name, l.amount, l.memo FROM lines l JOIN accounts a ON a.id = l.account_id WHERE l.entry_id = ? AND a.type = 'expense'",
        entry_id))


def test_a_charge_only_in_the_books_is_re_filed_from_a_catch_all(world):
    from finsoft.ledger.store import Editor
    ledger, plaid, feed, service = world
    Editor(ledger).set_catch_all("auto", True)
    old = books_charge(ledger, "2026-04-03", "55.00", "auto")
    service.submit(["personal"], [ORDER], ACTOR)
    paid = payment(service)[0]
    assert paid["status"] == "matched" and paid["charge"]["date"] == "2026-04-03"
    new = rows(ledger, "SELECT entry_id FROM purchase_payments")[0]["entry_id"]
    assert new != old and rows(ledger, "SELECT status FROM entries WHERE id = ?", old)[0]["status"] == "void"
    assert entry_lines(ledger, new) == [("Fuel", "22.00", "Motor oil"), ("Groceries", "33.00", "Apples")]
    card = rows(ledger, "SELECT l.amount, e.occurred_on FROM lines l JOIN entries e ON e.id = l.entry_id WHERE l.entry_id = ? AND l.account_id = 'visa'", new)[0]
    assert (Decimal(card["amount"]), card["occurred_on"]) == (Decimal("-55"), "2026-04-03") and balanced(ledger)
    assert service.submit(["personal"], [ORDER], ACTOR)["purchases"][0]["outcome"] == "unchanged"
    feed.classify()
    assert payment(service)[0]["status"] == "matched"                              # nothing moves again


def test_a_charge_only_in_the_books_is_linked_asked_or_left(world):
    ledger, plaid, feed, service = world
    same = books_charge(ledger, "2026-04-03", "10.00", "groceries")
    order = {"merchant": "Shopmart", "order_ref": "S-1", "ordered_on": "2026-04-01", "total": "10.00",
             "items": [{"name": "Apples", "amount": "10.00", "category": "Groceries"}],
             "payments": [{"amount": "10.00", "paid_on": "2026-04-02"}]}
    owner = books_charge(ledger, "2026-04-03", "55.00", "auto")                   # the owner chose Auto: asked
    service.submit(["personal"], [order, ORDER], ACTOR)
    assert payment(service, "S-1")[0]["status"] == "matched" and rows(ledger, "SELECT status FROM entries WHERE id = ?", same)[0]["status"] == "posted"
    ask = rows(ledger, "SELECT id FROM questions WHERE origin = 'purchases' AND status = 'open'")
    assert len(ask) == 1 and payment(service)[0]["status"] == "asked"
    service.answer(ask[0]["id"], {"action": "accept"}, actor="owner")
    new = rows(ledger, "SELECT entry_id FROM purchase_payments pp JOIN purchases pu ON pu.id = pp.purchase_id WHERE pu.order_ref = 'A-1'")[0]["entry_id"]
    assert new != owner and entry_lines(ledger, new) == [("Fuel", "22.00", "Motor oil"), ("Groceries", "33.00", "Apples")]
    assert payment(service)[0]["status"] == "matched" and balanced(ledger)


def test_several_charges_in_the_books_are_not_guessed_and_other_merchants_are_not_taken(world):
    ledger, plaid, feed, service = world
    books_charge(ledger, "2026-04-03", "55.00", "auto")
    books_charge(ledger, "2026-04-04", "55.00", "auto", payee="Other store")      # not the merchant
    service.submit(["personal"], [ORDER], ACTOR)
    assert payment(service)[0]["status"] == "asked"
    import sqlite3
    db = sqlite3.connect(ledger)
    db.execute("DELETE FROM questions"); db.execute("UPDATE purchase_payments SET status = 'unmatched', entry_id = NULL"); db.commit()
    books_charge(ledger, "2026-04-01", "55.00", "auto")                          # as close as the Apr 3 one
    feed.classify()
    assert payment(service)[0]["status"] == "ambiguous"
