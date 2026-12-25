"""The bank feed with payees (docs/payees.md): a question offers the payee the wording means or a new one, an answer
teaches the wording to its payee, an institution's own charge is paid to the institution with the charge as its memo, a
rule follows the payee whatever its wording, the books' history pools every wording of a payee, and entries keep the
bank's wording apart from the memo."""

import json

import pytest

from finsoft.ledger import store
from test_plaid import rows, setup, status_of, tx


@pytest.fixture
def world(tmp_path):
    ledger, secrets, plaid, feed = setup(tmp_path)
    feed.add_item("public-sandbox-123", {"institution_id": "ins_1", "name": "Test Bank"})
    feed.map_account("p-visa", "visa")
    feed.map_account("p-chk", "chk")
    return ledger, plaid, feed


def arrive(plaid, feed, *txs, cursor="c"):
    plaid.pages = [{"added": list(txs), "next_cursor": cursor}]
    feed.run()


def question(ledger, tid):
    q = rows(ledger, "SELECT q.id, q.payload FROM questions q JOIN bank_transactions t ON t.question_id = q.id WHERE t.id = ?", tid)[0]
    return q["id"], json.loads(q["payload"])


def entry(ledger, tid):
    return rows(ledger, "SELECT e.payee, e.payee_id, e.memo, e.description FROM entries e JOIN bank_transactions t ON t.entry_id = e.id "
                        "WHERE t.id = ?", tid)[0]


def test_an_answer_names_the_payee_and_teaches_the_wording(world):
    ledger, plaid, feed = world
    arrive(plaid, feed, tx("t-1", "p-visa", "2026-04-02", 21.35, "SQ *BLUEDOOR Cafe"))
    qid, payload = question(ledger, "t-1")
    assert payload["bank"]["payee"] == {"id": None, "name": "Bluedoor Cafe", "how": "unresolved", "memo": None, "processor": "Square"}
    feed.answer(qid, {"action": "payment", "new_category": "Dining", "payee": "Bluedoor Cafe", "memo": "", "always": True})
    e = entry(ledger, "t-1")
    payee_id = store.Payees(store.connect(ledger)).find("bluedoor cafe")
    assert e == {"payee": "Bluedoor Cafe", "payee_id": payee_id, "memo": None, "description": "SQ *BLUEDOOR CAFE"}
    assert rows(ledger, "SELECT kind, pattern FROM payee_aliases WHERE payee_id = ?", payee_id) == [{"kind": "text", "pattern": "bluedoor cafe"}]
    rule = json.loads(rows(ledger, "SELECT params FROM rules WHERE kind = 'bank_payee'")[0]["params"])
    assert rule["key"] == "payee:" + payee_id
    # another store of the same cafe, other wording: the alias finds the payee and its rule files it
    arrive(plaid, feed, tx("t-2", "p-visa", "2026-04-03", 9.40, "Sq *Bluedoor Cafe 2 Springfield IL"), cursor="c2")
    assert status_of(ledger, "t-2") == "posted"
    assert entry(ledger, "t-2") == {"payee": "Bluedoor Cafe", "payee_id": payee_id, "memo": None, "description": "SQ *BLUEDOOR CAFE 2 SPRINGFIELD IL"}


def test_an_institutions_own_charge(world):
    ledger, plaid, feed = world
    arrive(plaid, feed, tx("t-fee", "p-visa", "2026-04-02", 95, "ANNUAL MEMBERSHIP FEE JANE DOE", category="BANK_FEES"))
    qid, payload = question(ledger, "t-fee")
    suggestion = payload["bank"]["payee"]
    assert (suggestion["name"], suggestion["how"], suggestion["memo"]) == ("Test Bank", "institution", "Annual membership fee")
    feed.answer(qid, {"action": "payment", "new_category": "Bank fees", "payee": "Test Bank", "memo": "Annual membership fee"})
    e = entry(ledger, "t-fee")
    assert (e["payee"], e["memo"], e["description"]) == ("Test Bank", "Annual membership fee", "ANNUAL MEMBERSHIP FEE JANE DOE")
    assert rows(ledger, "SELECT count(*) n FROM payee_aliases")[0]["n"] == 0        # an institution's charge needs no alias


def test_a_new_plaid_merchant_and_the_history_of_a_payee(world):
    ledger, plaid, feed = world
    # two wordings of one service, answered with the same payee; Plaid's merchant is remembered for it
    arrive(plaid, feed, tx("t-a", "p-visa", "2026-03-02", 17.99, "HLU*HULU 111-U", "Hulu", "ENTERTAINMENT", entity="m-hulu"),
           tx("t-b", "p-visa", "2026-03-20", 12.99, "HULUPLUS", None, "ENTERTAINMENT"))
    qa, pa = question(ledger, "t-a")
    assert (pa["bank"]["payee"]["name"], pa["bank"]["payee"]["how"]) == ("Hulu", "plaid")
    feed.answer(qa, {"action": "payment", "category_id": "groceries", "payee": "Hulu"})
    hulu = entry(ledger, "t-a")["payee_id"]
    qb, pb = question(ledger, "t-b")
    feed.answer(qb, {"action": "payment", "category_id": "groceries", "payee": "Hulu", "memo": "Hulu Plus"})
    assert rows(ledger, "SELECT kind, pattern FROM payee_aliases WHERE payee_id = ? ORDER BY kind, pattern", hulu) == [
        {"kind": "merchant", "pattern": "m-hulu"}, {"kind": "text", "pattern": "huluplus"}]
    assert entry(ledger, "t-b") == {"payee": "Hulu", "payee_id": hulu, "memo": "Hulu Plus", "description": "HULUPLUS"}
    # a third wording: the merchant alias finds Hulu, and the books filed Hulu the same way twice: filed without asking
    arrive(plaid, feed, tx("t-c", "p-visa", "2026-04-02", 17.99, "HLU*HULU 999-U", "Hulu", "ENTERTAINMENT", entity="m-hulu"), cursor="c2")
    assert status_of(ledger, "t-c") == "posted"
    assert entry(ledger, "t-c") == {"payee": "Hulu", "payee_id": hulu, "memo": None, "description": "HLU*HULU 999-U"}


def test_unresolved_wording_filed_by_a_rule_keeps_plaids_text(world):
    ledger, plaid, feed = world
    arrive(plaid, feed, tx("t-x", "p-visa", "2026-04-01", 41.5, "CORNER MARKET 17", "Corner Market", entity="m-corner"))
    qid, _ = question(ledger, "t-x")
    feed.answer(qid, {"action": "payment", "category_id": "groceries"})     # no payee given: the wording's own, resolved
    e = entry(ledger, "t-x")
    assert (e["payee"], e["description"]) == ("Corner Market", "CORNER MARKET 17") and e["payee_id"]


def test_a_merge_takes_the_payees_rules_along(world):
    ledger, plaid, feed = world
    arrive(plaid, feed, tx("t-1", "p-visa", "2026-04-02", 21.35, "SQ *BLUEDOOR Cafe"))
    qid, _ = question(ledger, "t-1")
    feed.answer(qid, {"action": "payment", "category_id": "groceries", "payee": "Bluedoor", "always": True})
    db = store.connect(ledger)
    payees = store.Payees(db, "test")
    old, new = payees.find("Bluedoor"), payees.ensure("Bluedoor Cafe", "test")
    with db:
        payees.merge(old, new)
    db.close()
    assert json.loads(rows(ledger, "SELECT params FROM rules WHERE kind = 'bank_payee'")[0]["params"])["key"] == "payee:" + new
    arrive(plaid, feed, tx("t-2", "p-visa", "2026-04-03", 8.25, "SQ *BLUEDOOR CAFE"), cursor="c2")
    assert status_of(ledger, "t-2") == "posted" and entry(ledger, "t-2")["payee"] == "Bluedoor Cafe"


def test_an_older_rules_payee_name_does_not_split_a_known_payee(world):
    ledger, plaid, feed = world
    db = store.connect(ledger)
    payees = store.Payees(db, "test")
    with db:
        payees.add_alias(payees.ensure("Amazon", "test"), "merchant", "m-pv", "test")
    db.close()
    feed.set_payee_rule("merchant:m-pv", "groceries", payee="Amazon Prime Video")     # made before payees: an old name
    arrive(plaid, feed, tx("t-pv", "p-visa", "2026-04-05", 8.99, "Prime Video Channels", "Prime Video", entity="m-pv"))
    assert status_of(ledger, "t-pv") == "posted"
    assert entry(ledger, "t-pv")["payee"] == "Amazon"                                   # the registry's payee
    assert not rows(ledger, "SELECT 1 FROM payees WHERE name = 'Amazon Prime Video'")


def test_a_bare_account_movement_offers_no_new_payee(world):
    ledger, plaid, feed = world
    arrive(plaid, feed, tx("t-tr", "p-chk", "2026-04-06", -108, "ONLINE TRANSFER FROM SMITH J REF #IB0123"))
    _, payload = question(ledger, "t-tr")
    assert payload["bank"]["payee"]["name"] is None and payload["bank"]["payee"]["id"] is None
