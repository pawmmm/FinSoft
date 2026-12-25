"""AI suggestions (docs/payees.md): a fake OpenAI answers; what is sent (the minimum, never owner names, the key only in
the header), how answers fill questions in, every field checked, the cache, the monthly cap, errors that change nothing,
the owner's answer teaching the suggested alias, the acceptance record, and the key kept out of the database."""

import json
import sqlite3
from datetime import datetime, timezone

import pytest

from finsoft.suggest.openai_client import URL
from finsoft.suggest.service import SuggestionService
from test_mcp import client, ledger, owner_headers  # noqa: F401 (fixtures)
from test_plaid import rows, setup, tx

KEY = "sk-test-" + "0123456789abcdefghijklmnop"          # a test value only
CLOCK = lambda: datetime(2026, 4, 5, 12, tzinfo=timezone.utc)


class FakeOpenAI:
    """OpenAI's Responses API: ``answer(transaction) -> item`` gives each transaction's suggestion."""

    def __init__(self, answer=None, status=200, error=None):
        self.calls, self.answer, self.status, self.error = [], answer, status, error

    def __call__(self, url, body, headers):
        self.calls.append((url, body, headers))
        if self.error:
            return self.status, {"error": self.error}
        request = json.loads(body["input"])
        items = [{"id": t["id"], "payee_id": None, "new_payee_name": None, "memo": None, "alias_pattern": None, "category_id": None,
                  "confidence": 0.5, "reason": "test", **(self.answer(t, request) or {})} for t in request["transactions"]]
        return 200, {"status": "completed", "output": [
            {"type": "reasoning", "summary": []},
            {"type": "message", "content": [{"type": "output_text", "text": json.dumps({"items": items})}]}],
            "usage": {"input_tokens": 1000, "output_tokens": 200}}


def cafe(t, request):
    if "BLUEDOOR" in t["wording"]:
        return {"new_payee_name": "Bluedoor Cafe", "alias_pattern": "Bluedoor", "category_id": "groceries", "confidence": 0.9}
    return None


@pytest.fixture
def world(tmp_path):
    ledger, secrets, plaid, feed = setup(tmp_path)
    feed.add_item("public-sandbox-123", {"institution_id": "ins_1", "name": "Test Bank"})
    feed.map_account("p-visa", "visa")
    fake = FakeOpenAI(cafe)
    feed.suggester = SuggestionService(ledger, secrets.app, fake, clock=CLOCK)
    return ledger, secrets, plaid, feed, fake


def arrive(plaid, feed, *txs, cursor="c"):
    plaid.pages = [{"added": list(txs), "next_cursor": cursor}]
    return feed.run()


def payload_of(ledger, tid):
    q = rows(ledger, "SELECT q.id, q.payload FROM questions q JOIN bank_transactions t ON t.question_id = q.id WHERE t.id = ?", tid)[0]
    return q["id"], json.loads(q["payload"])


def test_nothing_is_sent_without_a_key_or_when_off(world):
    ledger, secrets, plaid, feed, fake = world
    assert arrive(plaid, feed, tx("t-1", "p-visa", "2026-04-02", 21.35, "SQ *BLUEDOOR Cafe"))["suggestions"] == {}
    feed.suggester.set_key(KEY)
    feed.suggester.set_settings(enabled=False)
    feed.run()
    assert fake.calls == [] and "ai" not in payload_of(ledger, "t-1")[1]
    with pytest.raises(ValueError, match="begins with sk-"):
        feed.suggester.set_key("not-a-key-at-all-1234567890")


def test_a_suggestion_fills_the_question_in_and_the_answer_teaches_its_alias(world):
    ledger, secrets, plaid, feed, fake = world
    feed.suggester.set_key(KEY)
    out = arrive(plaid, feed, tx("t-1", "p-visa", "2026-04-02", 21.35, "SQ *BLUEDOOR Cafe Springfield IL"))
    assert out["suggestions"] == {"suggested": 1}
    (url, body, headers), = fake.calls
    assert url == URL and headers == {"Authorization": f"Bearer {KEY}"} and body["store"] is False
    assert body["model"] == "gpt-6.2-sol" and body["text"]["format"]["strict"] is True
    sent = json.loads(body["input"])
    assert sent["book"] == "personal" and {"id": "groceries", "name": "Groceries", "type": "expense"} in sent["categories"]
    assert sent["transactions"] == [{"id": "t0", "wording": "SQ *BLUEDOOR CAFE SPRINGFIELD IL", "direction": "paid", "amount": "21.35",
                                     "date": "2026-04-02", "plaid_merchant": None, "plaid_category": "GENERAL_MERCHANDISE_OTHER",
                                     "institution": "Test Bank", "account_type": "credit_card"}]
    assert "Me" not in body["input"] and KEY not in body["input"]                       # no owner names, no key
    qid, payload = payload_of(ledger, "t-1")
    assert payload["bank"]["payee"]["how"] == "ai" and payload["bank"]["payee"]["name"] == "Bluedoor Cafe"
    assert payload["bank"]["payee"]["processor"] == "Square"
    assert payload["suggestion"] == {"action": "payment", "category_id": "groceries", "source": "ai"}
    assert payload["ai"]["alias"] == "bluedoor" and payload["ai"]["applied"] == ["payee", "category"]
    usage = rows(ledger, "SELECT model, items, input_tokens, output_tokens, cost_usd, outcome FROM ai_usage")
    assert usage == [{"model": "gpt-6.2-sol", "items": 1, "input_tokens": 1000, "output_tokens": 200, "cost_usd": "0.004", "outcome": "ok"}]
    # the owner keeps it: the suggested alias (not the whole wording) is learned, and the outcome recorded
    feed.answer(qid, {"action": "payment", "category_id": "groceries", "payee": "Bluedoor Cafe", "always": True})
    payee = rows(ledger, "SELECT payee_id FROM entries WHERE payee = 'Bluedoor Cafe'")[0]["payee_id"]
    assert rows(ledger, "SELECT pattern FROM payee_aliases WHERE payee_id = ? AND kind = 'text'", payee) == [{"pattern": "bluedoor"}]
    assert rows(ledger, "SELECT payee_kept, category_kept FROM ai_outcomes") == [{"payee_kept": 1, "category_kept": 1}]
    status = feed.suggester.status()
    assert status["acceptance"] == {"payees_suggested": 1, "payees_kept": 1, "categories_suggested": 1, "categories_kept": 1}
    assert status["spent_this_month_usd"] == "0.004" and status["calls_this_month"] == 1 and status["key_set"]
    # another store of the cafe: the learned alias and the rule file it; nothing is sent
    arrive(plaid, feed, tx("t-2", "p-visa", "2026-04-03", 8.10, "SQ *BLUEDOOR #2 BOULDER CO"), cursor="c2")
    assert len(fake.calls) == 1 and rows(ledger, "SELECT status FROM bank_transactions WHERE id = 't-2'")[0]["status"] == "posted"


def test_the_same_wording_is_sent_once_and_changed_answers_are_recorded(world):
    ledger, secrets, plaid, feed, fake = world
    feed.suggester.set_key(KEY)
    arrive(plaid, feed, tx("t-1", "p-visa", "2026-04-02", 21.35, "SQ *BLUEDOOR Cafe"),
           tx("t-2", "p-visa", "2026-04-03", 11.00, "SQ *BLUEDOOR Cafe"))
    assert len(fake.calls) == 1 and len(json.loads(fake.calls[0][1]["input"])["transactions"]) == 2
    feed.run()
    assert len(fake.calls) == 1                                                         # already suggested: not again
    qid, payload = payload_of(ledger, "t-2")
    assert payload["ai"]["payee_name"] == "Bluedoor Cafe"
    feed.answer(qid, {"action": "payment", "category_id": "fuel", "payee": "Another Name"})
    assert rows(ledger, "SELECT payee_kept, category_kept FROM ai_outcomes") == [{"payee_kept": 0, "category_kept": 0}]


def test_every_field_is_checked(world):
    ledger, secrets, plaid, feed, fake = world
    fake.answer = lambda t, r: {"payee_id": "pay_invented", "new_payee_name": "x" * 200, "alias_pattern": "not in the wording",
                                "category_id": "acme_sales", "memo": "  a   memo ", "confidence": 7}
    feed.suggester.set_key(KEY)
    out = arrive(plaid, feed, tx("t-1", "p-visa", "2026-04-02", 21.35, "SQ *BLUEDOOR Cafe"))
    assert out["suggestions"] == {"invalid": 1}                                         # nothing usable is left
    payload = payload_of(ledger, "t-1")[1]
    assert payload["ai"]["applied"] == [] and payload["bank"]["payee"]["how"] == "unresolved"
    assert rows(ledger, "SELECT outcome FROM ai_usage") == [{"outcome": "invalid"}]
    feed.run()
    assert len(fake.calls) == 1                                                         # kept: the wording is not sent again
    v = SuggestionService.validate({"new_payee_name": "Cafe", "memo": "  a   memo ", "confidence": 7, "category_id": None,
                                    "alias_pattern": "Bluedoor Cafe"}, {"wording": "SQ *BLUEDOOR CAFE", "plaid_merchant": None},
                                   {}, set(), type("R", (), {"display": {}, "names": {}})())
    assert (v["payee_name"], v["memo"], v["confidence"], v["alias"]) == ("Cafe", "a memo", 1.0, "bluedoor cafe")


def test_errors_and_the_cap_change_nothing(world):
    ledger, secrets, plaid, feed, fake = world
    feed.suggester.set_key(KEY)
    fake.status, fake.error = 500, {"code": "server_error", "message": "Try again"}
    out = arrive(plaid, feed, tx("t-1", "p-visa", "2026-04-02", 21.35, "SQ *BLUEDOOR Cafe"))
    assert out["suggestions"] == {"errors": 1} and "ai" not in payload_of(ledger, "t-1")[1]
    assert rows(ledger, "SELECT outcome FROM ai_usage") == [{"outcome": "error: server_error"}]
    assert feed.suggester.status()["last_problem"]["outcome"] == "error: server_error"
    assert feed.suggester.status()["paused"] is None
    fake.error = None
    feed.suggester.set_settings(monthly_cap_usd="0")
    assert feed.run()["suggestions"] == {"capped": 1} and len(fake.calls) == 1
    feed.suggester.set_settings(monthly_cap_usd="5")
    assert feed.run()["suggestions"] == {"suggested": 1}


def test_a_refused_request_pauses_until_the_owner_changes_something(world):
    ledger, secrets, plaid, feed, fake = world
    feed.suggester.set_key(KEY)
    fake.status, fake.error = 404, {"code": "model_not_found", "message": "The model does not exist"}
    out = arrive(plaid, feed, tx("t-1", "p-visa", "2026-04-02", 21.35, "SQ *BLUEDOOR Cafe"))
    assert out["suggestions"] == {"errors": 1, "paused": 1}
    status = feed.suggester.status()
    assert status["paused"] == {"at": "2026-04-05T12:00:00+00:00", "problem": "OpenAI refused: model_not_found"}
    assert status["enabled"] and status["last_problem"]["outcome"] == "error: model_not_found"
    for _ in range(3):
        feed.run()
    assert len(fake.calls) == 1                                                         # no retry every minute
    fake.error = None
    status = feed.suggester.set_settings(model="gpt-next", price_input_per_mtok="1.5", price_output_per_mtok="6")
    assert status["paused"] is None and (status["price_input_per_mtok"], status["price_output_per_mtok"]) == ("1.5", "6")
    assert feed.run()["suggestions"] == {"suggested": 1} and fake.calls[-1][1]["model"] == "gpt-next"
    assert rows(ledger, "SELECT cost_usd FROM ai_usage WHERE outcome = 'ok'") == [{"cost_usd": "0.0027"}]   # the new prices
    with pytest.raises(ValueError, match="between"):
        feed.suggester.set_settings(price_input_per_mtok="5000")
    # a bad key pauses too; a new key resumes
    fake.status, fake.error = 401, {"code": "invalid_api_key", "message": "Incorrect API key provided"}
    arrive(plaid, feed, tx("t-2", "p-visa", "2026-04-03", 9.00, "SQ *BLUEDOOR CAFE BOULDER"), cursor="c2")
    assert feed.suggester.status()["paused"]["problem"] == "OpenAI refused: invalid_api_key"
    fake.error = None
    assert feed.suggester.set_key(KEY)["paused"] is None and feed.run()["suggestions"] == {"suggested": 1}


def test_a_transfer_nothing_matched_is_suggested_too(world):
    ledger, secrets, plaid, feed, fake = world
    feed.suggester.set_key(KEY)
    fake.answer = lambda t, r: ({"new_payee_name": "Maple Mining", "memo": "Foreign tax withheld", "category_id": "auto",
                                 "confidence": 0.8} if "MAPLE" in t["wording"] else None)
    arrive(plaid, feed, tx("t-1", "p-visa", "2026-04-02", 3.99, "MAPLE MINING CO F - EXPENSE", category="TRANSFER_OUT",
                           detailed="TRANSFER_OUT_ACCOUNT_TRANSFER"))
    qid, payload = payload_of(ledger, "t-1")
    assert rows(ledger, "SELECT kind FROM questions WHERE id = ?", qid) == [{"kind": "bank_transfer"}]
    sent = json.loads(fake.calls[0][1]["input"])["transactions"]
    assert [t["plaid_category"] for t in sent] == ["TRANSFER_OUT_ACCOUNT_TRANSFER"]
    assert payload["suggestion"] == {"action": "payment", "category_id": "auto", "source": "ai"}
    assert payload["bank"]["payee"]["name"] == "Maple Mining" and payload["ai"]["applied"] == ["payee", "category"]


def test_the_key_stays_out_of_the_database(world):
    ledger, secrets, plaid, feed, fake = world
    feed.suggester.set_key(KEY)
    assert secrets.app.get("org.finsoft.server", "openai.key") == KEY
    dump = "\n".join(sqlite3.connect(ledger).iterdump())
    assert KEY not in dump
    detail = json.loads(rows(ledger, "SELECT detail FROM audit_log WHERE action = 'ai_key'")[0]["detail"])
    assert detail == {"set": True, "ends": "…" + KEY[-4:]}                              # the audit log keeps its last characters
    feed.suggester.clear_key()
    assert not feed.suggester.status()["key_set"] and not feed.suggester.status()["enabled"]


def test_routes(client):  # noqa: F811
    headers = owner_headers(client)
    assert client.get("/api/v1/ai").json()["key_set"] is False
    assert client.put("/api/v1/ai/settings", json={"enabled": True}, headers=headers).status_code == 422   # no key yet
    assert client.put("/api/v1/ai/key", json={"key": "nope-nope-nope-nope-nope"}, headers=headers).status_code == 422
    assert client.put("/api/v1/ai/key", json={"key": KEY}).status_code == 403                               # the owner's only
    got = client.put("/api/v1/ai/key", json={"key": KEY}, headers=headers).json()
    assert got["key_set"] and got["enabled"] and KEY not in json.dumps(got)
    got = client.put("/api/v1/ai/settings", json={"model": "gpt-6-luna", "monthly_cap_usd": "2.50", "price_input_per_mtok": "0.10",
                                                  "price_output_per_mtok": "0.50"}, headers=headers).json()
    assert (got["model"], got["monthly_cap_usd"], got["price_input_per_mtok"], got["price_output_per_mtok"]) == ("gpt-6-luna", "2.5", "0.1", "0.5")
    assert client.put("/api/v1/ai/settings", json={"price_input_per_mtok": "-1"}, headers=headers).status_code == 422
    assert client.delete("/api/v1/ai/key", headers=headers).json()["key_set"] is False


def test_the_schedule_suggests_for_questions_asked_between_syncs(world, tmp_path):
    from finsoft.feeds.scheduler import Scheduler
    ledger, secrets, plaid, feed, fake = world
    arrive(plaid, feed, tx("t-1", "p-visa", "2026-04-02", 21.35, "SQ *BLUEDOOR Cafe"))     # asked before a key was entered
    feed.suggester.set_key(KEY)

    class Engine:
        def run(self):
            return {}
    scheduler = Scheduler(ledger, Engine(), None, None, banks=feed)
    scheduler.due = lambda now=None: ["feed"]
    assert scheduler.run_due()["suggestions"] == {"suggested": 1} and len(fake.calls) == 1
    assert "suggestions" not in scheduler.run_due()                                     # nothing new: no call
