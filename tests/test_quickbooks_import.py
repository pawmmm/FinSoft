"""The one-time QuickBooks import: journal exports in periods (no gaps), accounts by QuickBooks type, every entry
balanced, filed years included; holdings FinSoft records are imported at QuickBooks' cost until FinSoft's records start
and handed over to FinSoft's opening then; after that, entries that only move them are left out and a deposit of a
FinSoft withdrawal is bridged through the settlement account. A dry run writes nothing; the import runs once."""

import sqlite3

import openpyxl
import pytest

from finsoft.imports.quickbooks_import import QuickBooksImport
from finsoft.ledger import store
from finsoft.ledger.store import Entry, Ledger, Line
from ledger_fixture import make_ledger


def journal(path, period, rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Acme"]); ws.append(["Journal"]); ws.append([period]); ws.append([])
    ws.append([None, "Date", "Transaction Type", "Num", "Name", "Memo/Description", "Account", "Debit", "Credit"])
    total = 0
    for day, kind, name, memo, lines in rows:
        for i, (account, debit, credit) in enumerate(lines):
            ws.append([None, day if i == 0 else None, kind if i == 0 else None, None, name if i == 0 else None, memo, account, debit, credit])
            total += debit or 0
        ws.append([None] * 7 + [sum(d or 0 for _, d, _ in lines), sum(c or 0 for _, _, c in lines)])
    ws.append(["TOTAL", None, None, None, None, None, None, total, total])
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


def rows(path, sql, *args):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in db.execute(sql, args)]
    finally:
        db.close()


@pytest.fixture
def setup(tmp_path):
    ledger = make_ledger(tmp_path / "finsoft.sqlite")
    db = store.connect(ledger)
    with db:
        for aid, kind, sub, name in (("settle", "asset", "clearing", "Crypto trade settlement"), ("open", "equity", "opening_balance", "Opening")):
            db.execute("INSERT INTO accounts (id, entity_id, type, subtype, name, origin, created_at) VALUES (?, 'acme', ?, ?, ?, 'seed', '2026-01-01')",
                       (aid, kind, sub, name))
        db.execute("INSERT INTO periods VALUES ('acme', '2025-12-31', 'filed')")
        # FinSoft's own record: coins sold, $900 withdrawn toward the bank
        Ledger(db, "t").post(Entry("2026-02-01", "withdrawal", "seed:crypto", [Line("settle", "900", role="counter"), Line("open", "-900", role="counter")]))
    db.close()
    folder = tmp_path / "qb"
    (folder).mkdir()
    (folder / "ChartOfAccounts.csv").write_text("Account number,Account name,Account type,Detail type\n"
        ",Checking,Bank,Checking\n,Visa,Credit Card,Credit Card\n,Coins,Other Assets,Other Long-term Assets\n"
        ",Owner's Draw,Equity,Owner's Equity\n,Sales,Income,Service/Fee Income\n,Gains,Other Expense,Other Miscellaneous Expense\n"
        ",Travel,Expenses,Other\n,Travel:Airfare,Expenses,Other\n")
    journal(folder / "2024-2025" / "Journal.xlsx", "January 1, 2024 - December 31, 2025", [
        ("03/01/2024", "Deposit", "Client", "invoice 1", [("Checking", 1000, None), ("Sales", None, 1000)]),
        ("03/02/2024", "Expense", "Airline", None, [("Travel:Airfare", 300, None), ("Visa", None, 300)]),
        ("06/01/2025", "Journal Entry", None, "coins bought", [("Coins", 500, None), ("Checking", None, 500)]),
        ("07/01/2025", "Check", None, "void", [("Checking", 0, None), ("Travel", None, 0)]),
    ])
    journal(folder / "2026" / "Journal.xlsx", "January 1, 2026 - November 1, 2026", [
        ("02/02/2026", "Deposit", "Coins", None, [("Checking", 900, None), ("Sales", None, 900)]),      # really FinSoft's withdrawal
        ("03/01/2026", "Journal Entry", None, "coin gain", [("Coins", 50, None), ("Gains", None, 50)]),  # FinSoft's record
        ("04/01/2026", "Expense", "Shop", None, [("Travel", 20, None), ("Checking", None, 20)]),
    ])
    config = {"entity": "acme", "holdings": ["Coins"], "holding_results": ["Gains"], "records_from": "2026-01-01",
              "settlement_account": "settle", "opening_account": "open",
              "checks": {"2025-12-31": {"Checking": "500", "Visa": "300", "Coins": "500"}, "2026-11-01": {"Checking": "1380"}}}
    return ledger, folder, config


def test_quickbooks_import(setup):
    ledger, folder, config = setup
    dry = QuickBooksImport(ledger, folder, config).run()
    assert (dry["entries"], dry["skipped"], dry["bridged"], dry["checks_failed"], dry["unbalanced_entries"]) == (5, 1, 1, 0, 0)
    assert not rows(ledger, "SELECT * FROM entries WHERE origin = 'import:quickbooks'")           # a dry run writes nothing
    out = QuickBooksImport(ledger, folder, config).run(post=True)
    assert out["checks_failed"] == 0 and out["posted"]
    accounts = {r["name"]: r for r in rows(ledger, "SELECT * FROM accounts WHERE entity_id = 'acme'")}
    assert accounts["Checking"]["is_financial"] == 1 and accounts["Visa"]["subtype"] == "credit_card"
    assert accounts["Airfare"]["parent_id"] == accounts["Travel"]["id"]                            # a sub-category
    assert accounts["Coins (QuickBooks, at cost)"]["subtype"] == "clearing"
    bal = lambda aid: sum(float(r["amount"]) for r in rows(ledger, "SELECT l.amount FROM lines l JOIN entries e ON e.id = l.entry_id "
                                                               "WHERE l.account_id = ? AND e.status = 'posted'", aid))
    assert bal(accounts["Coins (QuickBooks, at cost)"]["id"]) == 0                                 # handed over on 2026-01-01
    assert bal("open") == -900 + 500                                                              # QuickBooks' cost moved to FinSoft's opening
    assert bal("settle") == 0                                                                     # the deposit came from FinSoft's withdrawal
    assert bal(accounts["Sales"]["id"]) == -1000                                                  # not counted again as revenue
    assert not rows(ledger, "SELECT * FROM lines WHERE account_id = ?", accounts["Gains"]["id"]) if "Gains" in accounts else True
    assert rows(ledger, "SELECT count(*) n FROM audit_log WHERE action = 'import'")[0]["n"] == 1
    with pytest.raises(ValueError):
        QuickBooksImport(ledger, folder, config).run(post=True)                                    # once


def test_a_gap_between_exports_is_refused(setup):
    ledger, folder, config = setup
    journal(folder / "2026" / "Journal.xlsx", "February 1, 2026 - November 1, 2026", [])
    with pytest.raises(ValueError, match="gap"):
        QuickBooksImport(ledger, folder, config).run()
