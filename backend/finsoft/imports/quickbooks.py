"""Reading QuickBooks Online report exports (Excel): the Journal (every transaction with its lines), and the
Trial Balance, Balance Sheet and General Ledger used to check an import. Report layout: a title block (company,
report name, period), a header row, the rows, and a footer with the run time and basis."""

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

import openpyxl

MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august", "september",
                                      "october", "november", "december"], 1)}


def money(value):
    """An amount as an exact decimal (QuickBooks writes floats with at most two decimals)."""
    if value is None or value == "":
        return Decimal(0)
    return Decimal(str(value)).quantize(Decimal("0.01"))


def day(text):
    if isinstance(text, (datetime, date)):
        return text if isinstance(text, date) and not isinstance(text, datetime) else text.date()
    m, d, y = (int(x) for x in str(text).split("/"))
    return date(y, m, d)


def period(text):
    """'January 1, 2021 - December 31, 2025' or 'January 2006 - December 2010' → (start, end); 'As of …' → (None, end)."""
    def one(part, end):
        words = re.sub(r",", " ", part.strip()).split()
        month = MONTHS[words[0].lower()]
        if len(words) == 3:
            return date(int(words[2]), month, int(words[1]))
        year = int(words[1])
        if not end:
            return date(year, month, 1)
        nxt = date(year + month // 12, month % 12 + 1, 1)
        return date.fromordinal(nxt.toordinal() - 1)
    text = str(text).strip()
    if text.lower().startswith("as of "):
        return None, one(text[6:], True)
    start, end = text.split(" - ")
    return one(start, False), one(end, True)


@dataclass
class Line:
    account: str
    debit: Decimal
    credit: Decimal
    name: str | None = None
    memo: str | None = None

    @property
    def amount(self):
        """Debit positive, credit negative (the ledger's sign)."""
        return self.debit - self.credit


@dataclass
class Transaction:
    day: date
    kind: str
    number: str | None
    name: str | None
    memo: str | None
    lines: list = field(default_factory=list)
    row: int = 0                       # the sheet row it starts on

    @property
    def total(self):
        return sum((l.debit for l in self.lines), Decimal(0))

    def balanced(self):
        return sum((l.amount for l in self.lines), Decimal(0)) == 0


@dataclass
class Report:
    company: str
    title: str
    start: date | None
    end: date
    basis: str | None
    rows: list


def _read(path):
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    rows = list(wb.worksheets[0].iter_rows(values_only=True))
    wb.close()
    company, title, when = (rows[i][0] for i in range(3))
    start, end = period(when)
    footer = next((r[0] for r in reversed(rows) if r and r[0]), "")
    basis = footer.rsplit(" - ", 1)[1].strip() if " - " in str(footer) and str(footer).rstrip().endswith("Basis") else None
    return Report(company, title, start, end, basis, rows)


def journal(path):
    """The Journal report: (report, transactions, stated total)."""
    report = _read(path)
    header = next(i for i, r in enumerate(report.rows) if r and r[1] == "Date")
    out, current, total = [], None, None
    for i, r in enumerate(report.rows[header + 1:], header + 2):
        first, d, kind, num, name, memo, account, debit, credit = (list(r) + [None] * 9)[:9]
        if first == "TOTAL":
            total = (money(debit), money(credit))
            break
        if d is not None:
            current = Transaction(day(d), kind, None if num is None else str(num).removesuffix(".0"), name, memo, row=i)
            out.append(current)
        if account is None:
            continue                                   # the transaction's total row, or a blank
        current.lines.append(Line(account, money(debit), money(credit), name, memo))
    return report, out, total


def balances(path):
    """A Trial Balance (debit and credit columns) or Balance Sheet (one total column): (report, {account: amount}),
    amounts with the ledger's sign (debit positive)."""
    report = _read(path)
    header = next(i for i, r in enumerate(report.rows) if r and any(c in ("Debit", "Total") for c in r[1:] if c))
    out = {}
    for r in report.rows[header + 1:]:
        name = r[0]
        if not name or str(name).strip().upper().startswith("TOTAL") or len(r) < 2:
            continue
        if report.title == "Trial Balance":
            if r[1] is None and (len(r) < 3 or r[2] is None):
                continue
            out[str(name).strip()] = money(r[1]) - money(r[2] if len(r) > 2 else None)
        elif r[1] is not None:
            out[str(name).strip()] = money(r[1])
    return report, out
