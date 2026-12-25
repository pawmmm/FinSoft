"""Private investments: an account valued by its positions and their dated marks (not by its ledger lines)."""

from decimal import Decimal

import pytest

from finsoft.books.service import BooksService
from finsoft.ledger import private, store
from finsoft.ledger.read import LedgerFile
from finsoft.ledger.store import LedgerError
from ledger_fixture import AS_OF, make_ledger
from test_books import NET_WORTH, find


@pytest.fixture
def ledger(tmp_path):
    path = make_ledger(tmp_path / "ledger.sqlite")
    db = store.connect(path)
    db.execute("INSERT INTO accounts (id, entity_id, type, subtype, name, is_financial, placement, asset_class, origin, created_at) "
               "VALUES ('angel', 'personal', 'asset', 'investment', 'Startups', 1, 'investments/unconventional', 'startups', 'manual', ?)",
               (store.now(),))
    ledger = store.Ledger(db, "test")
    # the platform account's lines carry cash flows (here a payout taken out), not value
    ledger.post(store.Entry("2025-08-01", "transfer", "manual", [store.Line("angel", "-200", "USD", "-200"), store.Line("chk", "200", "USD", "200")]))
    a = private.add_position(ledger, "angel", "Acme", "2024-01-10", "1000", "test", vehicle="Acme SPV", holder="PM")
    private.add_mark(ledger, a, "2025-03-01", "3000", "round", "test", rationale="Series A at 3x the entry price")
    b = private.add_position(ledger, "angel", "Bust Co", "2024-06-01", "500", "test", status="folded", exited_on="2025-06-30",
                             distributions="40")
    private.add_mark(ledger, b, "2025-06-30", "0", "fold", "test", rationale="wound down")
    private.add_position(ledger, "angel", "Fund I", "2024-06-01", "500", "test", kind="fund")
    db.commit()
    db.close()
    return path


def test_an_account_with_positions_is_valued_by_them(ledger):
    books = BooksService(LedgerFile(ledger), today=lambda: AS_OF)
    tree = books.tree("personal")
    angel = find(tree, "angel")[2]
    assert angel["balance"] == "3500.00"                     # Acme 3,000 + Fund I at cost 500; Bust Co folded; the -200 payout is not value
    assert Decimal(tree["net_worth"]) == NET_WORTH + 3500 + 200        # the payout reached checking
    snap = books.snapshot("personal", "angel")
    p = snap["positions"]
    assert [r["name"] for r in p["rows"]] == ["Acme", "Bust Co", "Fund I"]
    acme = p["rows"][0]
    assert acme["value"] == "3000.00" and acme["multiple"] == "3.00" and acme["mark"]["method"] == "round"
    assert acme["year_ends"]["2025"] == "3000.00" and acme["year_ends"]["2024"] == "1000.00"
    assert p["rows"][1]["value"] == "0.00" and p["rows"][1]["multiple"] == "0.08"
    assert p["totals"]["year_ends"] == {"2025": "3500.00", "2024": "2000.00"}
    assert p["years"] == ["2025", "2024"]
    assert {h["name"] for h in snap["holdings"]} == {"Acme", "Fund I"}
    # month ends follow the marks: before the Series A mark Acme is at cost
    values = books.run("personal", lambda ctx: {d: v.value for d, v in zip(ctx.months, ctx.monthly["angel"])})
    assert values["2024-01-31"] == Decimal("1000")                      # history starts with the first investment
    assert values["2025-02-28"] == Decimal("2000")                      # Acme, Bust Co and Fund I at cost
    assert values["2025-03-31"] - values["2025-02-28"] == Decimal("2000")


def test_an_account_can_count_its_ledger_cash(ledger):
    """Cash held at the platform, or payouts taken out but not yet assigned to an investment, counts when the account
    is listed in the setting private_ledger_cash."""
    db = store.connect(ledger)
    db.execute("INSERT INTO settings VALUES ('private_ledger_cash', '[\"angel\"]')")
    db.commit()
    db.close()
    books = BooksService(LedgerFile(ledger), today=lambda: AS_OF)
    assert find(books.tree("personal"), "angel")[2]["balance"] == "3300.00"     # 3,500 of positions, -200 paid out
    assert Decimal(books.tree("personal")["net_worth"]) == NET_WORTH + 3500


def test_marks_are_checked(ledger):
    db = store.connect(ledger)
    ledger_ = store.Ledger(db, "test")
    pid = db.execute("SELECT id FROM private_positions WHERE name = 'Acme'").fetchone()[0]
    with pytest.raises(LedgerError):
        private.add_mark(ledger_, pid, "2025-04-01", "-1", "round", "test")
    with pytest.raises(LedgerError):
        private.add_mark(ledger_, pid, "2025-04-01", "1", "guess", "test")
    with pytest.raises(LedgerError):
        private.add_position(ledger_, "visa", "X", "2025-01-01", "1", "test")      # not an asset account
    db.close()


def test_a_financial_account_line_needs_its_asset(ledger):
    db = store.connect(ledger)
    with pytest.raises(LedgerError):
        store.Ledger(db, "test").post(store.Entry("2026-01-01", "journal", "manual",
                                                  [store.Line("chk", "5"), store.Line("groceries", "-5")]))
    db.close()
