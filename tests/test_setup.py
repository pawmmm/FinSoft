"""First-time set-up: a new installation gets its books once, from answers where only a name is needed."""

import io
import json
import sqlite3
import threading
from datetime import date

import pytest
from fastapi.testclient import TestClient

from finsoft import __main__ as cli
from finsoft.api import create_app
from finsoft.feeds.plaid.feed import HINTS, fits
from finsoft.feeds.scheduler import Scheduler
from finsoft.ledger import store
from finsoft.security.secrets import memory_secrets
from finsoft.setup.answers import EXAMPLE, SetupAnswers, parse
from finsoft.setup.service import AlreadySetUp, SetupService
from finsoft.setup import starter
from ledger_fixture import make_ledger

TODAY = date(2026, 3, 31)
FULL = {
    "name": "Sam Example", "book_name": "Household",
    "accounts": [{"name": "Checking", "kind": "bank", "balance": "1250.10", "as_of": "2026-01-01"},
                 {"name": "Card", "kind": "credit_card", "balance": "99.90"}, {"name": "Savings", "kind": "bank"}],
    "companies": [{"name": "Example Studio, LLC", "kind": "s_corp", "basis": "accrual", "fiscal_year_start": "07-01", "ownership_percent": "62.5",
                   "accounts": [{"name": "Business checking", "kind": "bank", "balance": "1000"}]},
                  {"name": "Personal", "ownership_percent": "0", "starter_categories": False}],
}


def service(tmp_path, **kw):
    return SetupService(tmp_path / "data" / "finsoft.sqlite", today=lambda: TODAY, **kw)


def rows(path, sql, *args):
    db = store.connect(path, readonly=True)
    try:
        return [tuple(r) for r in db.execute(sql, args)]
    finally:
        db.close()


@pytest.fixture
def client(tmp_path):
    secrets = memory_secrets()
    app = create_app(tmp_path / "data", ledger_path=tmp_path / "data/finsoft.sqlite", ingestion_database=tmp_path / "sync.sqlite",
                     run_worker=False, secrets=secrets)
    with TestClient(app, client=("127.0.0.1", 50000)) as c:
        c.headers.update({"Origin": "http://testserver", "X-Finsoft-Token": c.get("/api/v1/session").json()["token"]})
        c.secrets = secrets
        yield c


# ---- creating the books ------------------------------------------------------------------------------
def test_a_name_is_enough(tmp_path):
    woken = []
    s = service(tmp_path, after=lambda: woken.append(1))
    assert s.status()["needed"] and not s.path.exists()              # looking creates nothing
    made = s.create(parse({"name": "  Sam   Example "}))
    assert [(b["id"], b["name"], b["kind"], [a["name"] for a in b["accounts"]]) for b in made["books"]] == [
        ("personal", "Personal", "personal", ["Cash"])]
    assert rows(s.path, "SELECT id, name, kind, taxable, basis, fiscal_year_start FROM entities") == [
        ("personal", "Sam Example", "individual", 1, "cash", "01-01")]
    assert rows(s.path, "SELECT count(*) FROM entries") == [(0,)] and rows(s.path, "SELECT count(*) FROM settings") == [(0,)]
    assert rows(s.path, "SELECT name FROM accounts WHERE catch_all = 1") == [("Miscellaneous",)]
    assert not s.status()["needed"] and woken == [1]
    assert s.path.stat().st_mode & 0o077 == 0 and sorted(p.name for p in s.path.parent.iterdir()) == ["finsoft.sqlite"]


def test_companies_accounts_and_balances(tmp_path):
    s = service(tmp_path)
    made = s.create(parse(FULL), actor="setup")
    assert [b["id"] for b in made["books"]] == ["personal", "example-studio-llc", "personal-2"]
    assert rows(s.path, "SELECT id, kind, basis, fiscal_year_start FROM entities WHERE id != 'personal' ORDER BY id") == [
        ("example-studio-llc", "s_corp", "accrual", "07-01"), ("personal-2", "company", "cash", "01-01")]
    assert json.loads(rows(s.path, "SELECT value FROM settings WHERE name = 'company_ownership'")[0][0]) == {
        "personal": {"example-studio-llc": "0.625"}}                 # a share of 0 keeps the company out
    lines = rows(s.path, "SELECT e.occurred_on, e.kind, a.name, l.amount FROM lines l JOIN entries e ON e.id = l.entry_id "
                         "JOIN accounts a ON a.id = l.account_id WHERE a.is_financial = 1 ORDER BY a.name")
    assert lines == [("2026-03-31", "opening", "Business checking", "1000"), ("2026-03-31", "opening", "Card", "-99.9"),
                     ("2026-01-01", "opening", "Checking", "1250.1")]
    assert rows(s.path, "SELECT name FROM accounts WHERE entity_id = 'personal-2' ORDER BY name") == [
        ("Cash",), ("Owner contributions",), ("Owner distributions",)]
    assert {r[0] for r in rows(s.path, "SELECT DISTINCT actor FROM audit_log")} == {"setup"}
    assert rows(s.path, "SELECT count(*) FROM audit_log WHERE action = 'setup'") == [(1,)]


def test_never_touches_a_ledger_with_books(tmp_path):
    path = make_ledger(tmp_path / "finsoft.sqlite")
    before = rows(path, "SELECT count(*), max(id) FROM audit_log")
    s = SetupService(path)
    assert not s.status()["needed"]
    with pytest.raises(AlreadySetUp):
        s.create(parse(FULL))
    assert rows(path, "SELECT count(*), max(id) FROM audit_log") == before
    assert rows(path, "SELECT count(*) FROM books") == [(3,)]


def test_fills_an_empty_ledger_and_undoes_a_failure(tmp_path, monkeypatch):
    s = service(tmp_path)
    store.create(s.path).close()                                     # finsoft ledger init, or a user added first
    assert s.status()["needed"]
    monkeypatch.setattr(starter, "COMPANY_EQUITY", (("Twice", "equity", "contributions", None),) * 2)
    with pytest.raises(sqlite3.IntegrityError):
        s.create(parse(FULL))
    assert s.status()["needed"] and rows(s.path, "SELECT count(*) FROM accounts") == [(0,)]
    monkeypatch.undo()
    assert len(s.create(parse(FULL))["books"]) == 3


def test_a_failure_leaves_no_ledger(tmp_path, monkeypatch):
    s = service(tmp_path)
    monkeypatch.setattr(starter, "COMPANY_EQUITY", (("Twice", "equity", "contributions", None),) * 2)
    with pytest.raises(sqlite3.IntegrityError):
        s.create(parse(FULL))
    assert list(s.path.parent.iterdir()) == []


def test_only_one_of_two_set_ups_wins(tmp_path):
    results = []
    def run():
        try:
            results.append(len(service(tmp_path).create(parse(FULL))["books"]))
        except (AlreadySetUp, sqlite3.OperationalError):
            results.append("refused")
    threads = [threading.Thread(target=run) for _ in range(2)]
    [t.start() for t in threads], [t.join() for t in threads]
    assert sorted(map(str, results)) == ["3", "refused"] and rows(service(tmp_path).path, "SELECT count(*) FROM books") == [(3,)]


# ---- answers -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("change, problem", [
    ({"name": "   "}, "name"), ({"name": None}, "name"), ({"plaid_secret": "x"}, "plaid_secret"),
    ({"accounts": [{"name": "A", "kind": "bank", "balance": 12.5}]}, "balance"),
    ({"accounts": [{"name": "A", "kind": "bank", "balance": "1.234"}]}, "balance"),
    ({"accounts": [{"name": "A", "kind": "wallet"}]}, "kind"),
    ({"accounts": [{"name": "A", "kind": "bank", "balance": "1", "as_of": "2026-02-30"}]}, "as_of"),
    ({"accounts": [{"name": "A", "kind": "bank", "as_of": "2026-02-01"}]}, "a day needs a balance"),
    ({"accounts": [{"name": "A", "kind": "bank"}, {"name": "a", "kind": "cash"}]}, "its own name"),
    ({"companies": [{"name": "C", "ownership_percent": "100.5"}]}, "0 to 100"),
    ({"companies": [{"name": "C", "fiscal_year_start": "02-30"}]}, "MM-DD"),
    ({"companies": [{"name": "C", "basis": "other"}]}, "basis"),
])
def test_answers_are_checked(change, problem):
    with pytest.raises(ValueError, match=problem):
        parse({"name": "Sam", **change})


def test_problems_never_repeat_a_value():
    with pytest.raises(ValueError) as error:
        parse({"name": "Sam", "accounts": [{"name": "A", "kind": "SENTINEL-1", "balance": "SENTINEL-2"}], "key": "SENTINEL-3"})
    assert "SENTINEL" not in str(error.value)


def test_a_future_balance_is_refused(tmp_path):
    with pytest.raises(ValueError, match="in the future"):
        service(tmp_path).create(parse({"name": "Sam", "accounts": [{"name": "A", "kind": "bank", "balance": "1", "as_of": "2026-04-01"}]}))


def test_starter_categories_answer_the_bank_feeds_hints():
    names = {t: [n for n, type_, _, _ in starter.PERSONAL if type_ == t] for t in ("income", "expense")}
    missing = [key for key, words in HINTS if "CAPITAL_GAIN" not in key
               and not any(fits(n, w) for w in words for n in names["income" if key.startswith("INCOME") else "expense"])]
    assert missing == []


# ---- over HTTP ---------------------------------------------------------------------------------------
def test_first_run_in_the_browser(client):
    assert client.get("/api/v1/setup").json()["needed"] is True
    refused = client.get("/api/v1/books")
    assert refused.status_code == 503 and "not set up yet" in refused.json()["detail"]
    assert client.get("/api/v1/health").json()["ledger_schema_version"] is None
    assert client.post("/api/v1/setup", json=FULL, headers={"X-Finsoft-Token": "wrong"}).status_code == 403
    assert client.post("/api/v1/setup", json=FULL, headers={"Origin": "https://elsewhere.test"}).status_code == 403
    assert client.post("/api/v1/setup", json={"name": ""}).status_code == 422
    assert client.get("/api/v1/setup").json()["needed"] is True
    assert client.post("/api/v1/setup", json=FULL).status_code == 201
    assert client.get("/api/v1/setup").json()["needed"] is False
    assert client.post("/api/v1/setup", json=FULL).status_code == 409
    assert [b["name"] for b in client.get("/api/v1/books").json()["books"]] == ["Household", "Example Studio, LLC", "Personal"]
    assert client.get("/api/v1/health").json()["ledger_schema_version"] >= 27
    period = {"start": "2026-01-01", "end": "2026-12-31", "date": "2026-12-31"}
    for book in ("personal", "example-studio-llc", "personal-2"):         # every page of books with no history yet
        for page in ("accounts", "account-list", "categories", "home", "reports", "saved-reports", "statements/income-expense",
                     "statements/profit-and-loss", "statements/balance-sheet", "statements/trial-balance", "statements/net-worth-change",
                     "statements/capital-gains"):
            answer = client.get(f"/api/v1/books/{book}/{page}", params=period if page.startswith("statements/") else {})
            assert answer.status_code == 200, (book, page, answer.text)
    assert client.get("/api/v1/connections?book=personal").status_code == 200


def test_set_up_serves_only_this_computer(tmp_path):
    app = create_app(tmp_path, ledger_path=tmp_path / "finsoft.sqlite", ingestion_database=tmp_path / "sync.sqlite", run_worker=False,
                     secrets=memory_secrets())
    with TestClient(app, client=("203.0.113.9", 50000)) as remote:
        assert remote.get("/api/v1/setup").status_code == 403
        assert remote.post("/api/v1/setup", json=FULL).status_code == 403
    assert not (tmp_path / "finsoft.sqlite").exists()


def test_the_first_chain_key_of_a_new_installation(client):
    client.post("/api/v1/setup", json={"name": "Sam"})
    chains = lambda: {c["id"]: c["key"] for c in client.get("/api/v1/connections?book=personal").json()["categories"][0]["connections"]}
    assert chains() == {"chain:infura": {"required": True, "configured": False, "fragment": None}}
    # wallets added before the key wait for it on one credential; the key starts them
    for n, name in (("4a", "First"), ("5b", "Second")):
        added = client.post("/api/v1/feeds/wallets", json={"book": "personal", "name": name, "address": "0x" + n * 20,
                                                           "networks": ["ethereum"]}).json()
        assert added["not_started"] == []
    repository = client.app.state.ingestion.repository
    sources = repository.sources()
    assert len({s["credential_id"] for s in sources}) == 1 and len(sources) == 2
    for s in sources:
        client.app.state.ingestion.step(repository.jobs(s["id"])[0]["id"])
        assert repository.jobs(s["id"])[0]["error_code"] == "credentials_missing"
    assert client.put("/api/v1/connections/chain:infura/key", json={"key": "synthetic-key-0001"}).json()["key"]["fragment"] == "…0001"
    assert chains()["chain:infura"] == {"required": True, "configured": True, "fragment": "…0001"}
    assert {repository.jobs(s["id"])[0]["status"] for s in sources} == {"queued"}
    assert client.put("/api/v1/connections/institution:plaid/key", json={"key": "synthetic-key-0001"}).status_code == 404


def test_the_schedule_waits_for_set_up(tmp_path):
    ran = threading.Event()
    s = Scheduler(tmp_path / "finsoft.sqlite", None, None, None, tick=0.01)
    s.run_due = lambda: ran.set()
    s.start()
    try:
        assert not ran.wait(0.1) and s.thread.is_alive()
        service_ = SetupService(tmp_path / "finsoft.sqlite")
        service_.create(parse({"name": "Sam"}))
        assert ran.wait(5)
    finally:
        s.stop()


# ---- the command line --------------------------------------------------------------------------------
@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("FINSOFT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FINSOFT_SECRETS", "file")
    for name in ("FINSOFT_LEDGER", "FINSOFT_INGESTION_DATABASE", "FINSOFT_SECRET_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def test_command_with_answers(env, capsys, monkeypatch):
    cli.main(["setup", "--example"])
    assert json.loads(capsys.readouterr().out) == EXAMPLE and parse(EXAMPLE)
    cli.main(["setup", "--schema"])
    assert json.loads(capsys.readouterr().out)["required"] == ["name"] == SetupAnswers.model_json_schema()["required"]
    file = env / "answers.json"
    file.write_text(json.dumps(EXAMPLE))
    cli.main(["setup", "--answers", str(file), "--dry-run"])
    assert json.loads(capsys.readouterr().out)["dry_run"] and not (env / "data").exists()
    cli.main(["setup", "--status"])
    assert json.loads(capsys.readouterr().out)["needed"] is True
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(EXAMPLE)))
    cli.main(["setup", "--answers", "-"])
    assert [b["id"] for b in json.loads(capsys.readouterr().out)["books"]] == ["personal", "example-studio-llc"]
    with pytest.raises(SystemExit, match="already has its books"):
        cli.main(["setup", "--answers", str(file)])
    file.write_text("{")
    monkeypatch.setenv("FINSOFT_DATA_DIR", str(env / "other"))
    with pytest.raises(SystemExit, match="could not be read"):
        cli.main(["setup", "--answers", str(file)])


def test_command_asks_in_a_terminal(env, capsys, monkeypatch):
    class Terminal(io.StringIO):
        isatty = lambda self: True
    typed = iter(["", "Sam Example", "y", "Checking", "", "$1,250.00", "n",
                  "y", "Example Studio", "llc", "s_corp", "", "", "50%", "n", "n"])
    monkeypatch.setattr("sys.stdin", Terminal())
    monkeypatch.setattr("builtins.input", lambda prompt="": next(typed))
    cli.main(["setup"])
    path = env / "data/finsoft.sqlite"
    assert rows(path, "SELECT id, kind FROM entities ORDER BY id") == [("example-studio", "s_corp"), ("personal", "individual")]
    assert rows(path, "SELECT l.amount FROM lines l JOIN accounts a ON a.id = l.account_id WHERE a.name = 'Checking'") == [("1250",)]


def test_keys_are_typed_never_passed(env, capsys, monkeypatch):
    from finsoft.security.secrets import EncryptedFileStore
    monkeypatch.setenv("FINSOFT_SECRET_KEY", EncryptedFileStore.new_key())
    monkeypatch.setattr("sys.stdin", io.StringIO("synthetic-key-0001\n"))
    with pytest.raises(SystemExit):
        cli.main(["keys", "set", "infura"])                          # no ledger yet
    cli_file = env / "answers.json"
    cli_file.write_text('{"name": "Sam"}')
    cli.main(["setup", "--answers", str(cli_file)])
    with pytest.raises(SystemExit, match="never accepted"):
        cli.main(["keys", "set", "infura"])
    class Terminal(io.StringIO):
        isatty = lambda self: True
    monkeypatch.setattr("sys.stdin", Terminal())
    typed = iter(["synthetic-key-0001", "syntheticclient01", "syntheticsecret01", "sk-" + "x" * 24])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(typed))
    capsys.readouterr()
    cli.main(["keys", "set", "infura"])
    cli.main(["keys", "set", "plaid", "--environment", "sandbox"])
    cli.main(["keys", "set", "openai"])
    out = capsys.readouterr().out
    assert out.count("Saved the") == 3 and "synthetic" not in out
    raw = (env / "data/secrets.enc").read_bytes() if (env / "data/secrets.enc").exists() else b""
    assert b"synthetic" not in raw
