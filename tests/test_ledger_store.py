"""The ledger of record: migrations and posting rules (balance per entity, closed periods, no double
posting, exact decimals)."""

import json

import pytest

from finsoft.ledger import store
from finsoft.ledger.store import Entry, Ledger, LedgerError, Line


@pytest.fixture
def ledger(tmp_path):
    db = store.create(tmp_path / "ledger.sqlite")
    now = store.now()
    db.executemany("INSERT INTO entities (id, name, kind, created_at) VALUES (?,?,?,?)",
                   [("home", "Household", "individual", now), ("acme", "Acme", "s_corp", now)])
    db.executemany("INSERT INTO accounts (id, entity_id, type, subtype, name, is_financial, origin, created_at) VALUES (?,?,?,?,?,?,?,?)", [
        ("chk", "home", "asset", "bank", "Checking", 1, "manual", now),
        ("food", "home", "expense", "category", "Groceries", 0, "manual", now),
        ("acme_bank", "acme", "asset", "bank", "Acme bank", 1, "manual", now),
        ("acme_rev", "acme", "income", "category", "Revenue", 0, "manual", now)])
    db.execute("INSERT INTO assets (id, kind, symbol) VALUES ('USD', 'currency', 'USD')")
    db.execute("INSERT INTO periods VALUES ('home', '2025-12-31', 'filed')")
    db.commit()
    return Ledger(db, actor="test")


def test_migrations_are_recorded_and_create_refuses_existing(tmp_path):
    db = store.create(tmp_path / "x.sqlite")
    assert [tuple(r) for r in db.execute("SELECT version FROM schema_migrations")] == [(1,), (2,), (3,), (4,), (5,), (6,), (7,), (8,), (9,), (10,), (11,), (12,), (13,), (14,), (15,), (16,), (17,), (18,), (19,), (20,), (21,), (22,), (23,), (24,), (25,), (26,), (27,)]
    assert store.migrate(db) == 27                       # idempotent
    with pytest.raises(FileExistsError):
        store.create(tmp_path / "x.sqlite")


def test_balanced_entries_post_and_unbalanced_are_refused(ledger):
    entry_id = ledger.post(Entry("2026-02-01", "payment", "manual", [
        Line("food", "12.30"), Line("chk", "-12.30", "USD", "-12.30")], payee="Market"))
    assert ledger.db.execute("SELECT count(*) FROM lines WHERE entry_id = ?", (entry_id,)).fetchone()[0] == 2
    with pytest.raises(LedgerError, match="does not balance"):
        ledger.post(Entry("2026-02-01", "payment", "manual", [Line("food", "12.30"), Line("chk", "-12.29", "USD", "-12.29")]))
    # each entity must balance on its own, even if the entry's total is zero
    with pytest.raises(LedgerError, match="does not balance"):
        ledger.post(Entry("2026-02-02", "transfer", "manual", [Line("chk", "-50", "USD", "-50"), Line("acme_bank", "50", "USD", "50")]))
    ledger.post(Entry("2026-02-02", "sale", "manual", [Line("acme_bank", "50", "USD", "50"), Line("acme_rev", "-50"),
                                                        Line("chk", "5", "USD", "5"), Line("food", "-5")]))


def test_posting_rules(ledger):
    with pytest.raises(LedgerError, match="closed period"):
        ledger.post(Entry("2025-06-01", "payment", "manual", [Line("food", "1"), Line("chk", "-1", "USD", "-1")]))
    ledger.post(Entry("2025-06-01", "payment", "import:test", [Line("food", "1"), Line("chk", "-1", "USD", "-1")]), allow_closed=True)
    ledger.post(Entry("2026-03-01", "payment", "feed:bank", [Line("food", "2"), Line("chk", "-2", "USD", "-2")], external_id="tx-1"))
    with pytest.raises(LedgerError, match="already posted"):
        ledger.post(Entry("2026-03-01", "payment", "feed:bank", [Line("food", "2"), Line("chk", "-2", "USD", "-2")], external_id="tx-1"))
    with pytest.raises(LedgerError, match="USD line"):
        ledger.post(Entry("2026-03-02", "payment", "manual", [Line("food", "2"), Line("chk", "-2", "USD", "-3")]))
    with pytest.raises(TypeError):
        ledger.post(Entry("2026-03-02", "payment", "manual", [Line("food", 0.1), Line("chk", -0.1, "USD", -0.1)]))
    with pytest.raises(LedgerError, match="unknown account"):
        ledger.post(Entry("2026-03-02", "payment", "manual", [Line("nope", "1"), Line("chk", "-1", "USD", "-1")]))
    # exact decimals are stored canonically; long fractions balance exactly
    ledger.post(Entry("2026-03-03", "payment", "manual", [
        Line("food", "0.1000000000000000000000000000001"), Line("chk", "-0.1000000000000000000000000000001", "USD",
                                                                   "-0.1000000000000000000000000000001")]))
    assert ledger.db.execute("SELECT amount FROM lines WHERE account_id = 'food' ORDER BY rowid DESC LIMIT 1").fetchone()[0] == \
        "0.1000000000000000000000000000001"
    assert ledger.db.execute("SELECT count(*) FROM audit_log WHERE action = 'post'").fetchone()[0] == 3   # refused posts leave nothing


def test_finsofts_own_accounts_are_found_after_a_rename(tmp_path):
    import sqlite3
    from finsoft.ledger.store import Editor, system_account
    from ledger_fixture import make_ledger
    path = make_ledger(tmp_path / "l.sqlite")
    db = sqlite3.connect(path)
    fees = system_account(db, "personal", "expense", "fees", "Network and exchange fees", "feed")
    db.commit()
    Editor(path).rename_account(fees, "Gas and trading fees")
    assert system_account(db, "personal", "expense", "fees", "Network and exchange fees", "feed") == fees      # still found
    assert db.execute("SELECT count(*) FROM accounts WHERE subtype = 'fees' AND entity_id = 'personal'").fetchone()[0] == 1
    mine = system_account(db, "personal", "expense", "category", "Software", "feed")                       # an owner's category
    db.commit()
    Editor(path).rename_account(mine, "Apps")
    assert system_account(db, "personal", "expense", "category", "Software", "feed") != mine                  # by name only
