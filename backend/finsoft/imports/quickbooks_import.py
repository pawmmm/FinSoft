"""One-time import of a company's QuickBooks Online books into the ledger of record.

Reads the Journal exports (every transaction with its lines) and the Chart of Accounts export of a folder, creates the
company's accounts (banks, cards, receivables and payables, fixed assets, investments, equity, income and expense
categories with their sub-categories), and posts every transaction as a balanced entry, filed (closed) years included.

Where FinSoft already keeps its own records for part of the books (a company's crypto, from the day FinSoft accounts
for it), the configuration names QuickBooks' accounts for those holdings and their results, the day FinSoft's records
start, and two FinSoft accounts:
- before that day, QuickBooks' figures are imported (holdings at QuickBooks' cost, in their own accounts); on that
  day their balance moves to ``opening_account`` (FinSoft's opening of those holdings), so the difference between
  QuickBooks' cost and FinSoft's stays visible there;
- from that day, QuickBooks' entries that only move those holdings or their results are left out (FinSoft's records
  are the record); an entry that also touches a bank, card or other balance account keeps those lines and puts the
  rest through ``settlement_account`` (FinSoft's account for the dollars of those holdings).

Nothing is written unless ``post`` is true: a dry run posts inside a transaction, checks, and rolls back.
Configuration: a JSON file (the owner's choices are data; see docs/imports.md).
"""

import csv
import hashlib
import json
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from ..ledger import store
from ..ledger.store import Entry, Ledger, Line, new_id, now
from . import quickbooks as qb

ORIGIN = "import:quickbooks"

KIND = {"Expense": "payment", "Check": "payment", "Bill Payment (Check)": "payment", "Bill Payment (Credit Card)": "payment",
        "Credit Card Credit": "refund", "Deposit": "deposit", "Payment": "deposit", "Sales Receipt": "deposit",
        "Transfer": "transfer", "Credit Card Payment": "transfer", "Journal Entry": "journal", "Invoice": "invoice",
        "Bill": "bill", "Credit Memo": "credit_memo", "Vendor Credit": "credit_memo", "Refund": "refund"}

# QuickBooks account type → (FinSoft type, subtype, financial)
TYPES = {
    "Bank": ("asset", "bank", 1),
    "Credit Card": ("liability", "credit_card", 1),
    "Accounts receivable (A/R)": ("asset", "receivable", 1),
    "Accounts payable (A/P)": ("liability", "payable", 1),
    "Other Current Assets": ("asset", "other_asset", 1),
    "Fixed Assets": ("asset", "asset", 1),
    "Other Assets": ("asset", "investment", 1),
    "Other Current Liabilities": ("liability", "payable", 1),
    "Long Term Liabilities": ("liability", "loan", 1),
    "Equity": ("equity", None, 0),
    "Income": ("income", "category", 0),
    "Other Income": ("income", "category", 0),
    "Cost of Goods Sold": ("expense", "category", 0),
    "Expenses": ("expense", "category", 0),
    "Other Expense": ("expense", "category", 0),
}
BALANCE = {"asset", "liability", "equity"}


def chart(path):
    """The Chart of Accounts export: {name: (QuickBooks type, detail type)}."""
    with open(path, encoding="utf-8-sig", newline="") as f:
        return {r["Account name"].strip(): (r["Account type"].strip(), (r.get("Detail type") or "").strip()) for r in csv.DictReader(f)}


def deleted(name):
    return name.endswith(" (deleted)")


def plain(name):
    return name[:-len(" (deleted)")] if deleted(name) else name


class QuickBooksImport:
    def __init__(self, ledger_path, folder, config):
        self.ledger_path, self.folder = Path(ledger_path), Path(folder)
        self.config = config
        self.entity = config["entity"]
        self.crypto = set(config.get("holdings", []))                  # QuickBooks accounts for holdings FinSoft records
        self.crypto_results = set(config.get("holding_results", []))   # their results (gains, mining, fees)
        self.records_from = date.fromisoformat(config["records_from"]) if config.get("records_from") else None
        self.types = chart(self.folder / config.get("chart", "ChartOfAccounts.csv"))
        self.types.update({k: tuple(v) for k, v in config.get("types", {}).items()})   # deleted accounts the chart no longer lists

    # ---- reading ---------------------------------------------------------------------------------------
    def journal(self):
        txs, periods = [], []
        for path in sorted(self.folder.glob(self.config.get("journals", "*/Journal.xlsx"))):
            report, rows, total = qb.journal(path)
            periods.append((report.start, report.end, path.parent.name, len(rows), total))
            txs += rows
        periods.sort()
        for (s1, e1, *_), (s2, *_rest) in zip(periods, periods[1:]):
            if s2 != e1 + timedelta(days=1):
                raise ValueError(f"The journal exports leave a gap or overlap between {e1} and {s2}")
        return txs, periods

    # ---- accounts --------------------------------------------------------------------------------------
    def _account(self, name, qtype, detail):
        """(FinSoft type, subtype, financial, extra fields) for a QuickBooks account."""
        if name in self.crypto:
            return "asset", "clearing", 0, {}
        if qtype not in TYPES:
            raise ValueError(f"QuickBooks account {name}: unknown account type {qtype!r}")
        kind, subtype, financial = TYPES[qtype]
        extra = {}
        if qtype == "Bank" and "cash" in name.lower().split(" (")[0].lower():
            subtype = "cash"
        if qtype in ("Accounts receivable (A/R)", "Accounts payable (A/P)", "Other Current Assets", "Other Current Liabilities"):
            extra["placement"] = "banking/other"
        if qtype == "Other Current Assets" and "undeposited" in name.lower():
            subtype, financial, extra = "clearing", 0, {}
        if qtype == "Fixed Assets":
            extra["placement"] = "property/assets"
        if qtype == "Other Assets":
            extra.update(placement="investments/unconventional", asset_class="startups")
        if qtype == "Equity":
            d = detail.lower()
            subtype = ("opening_balance" if "opening" in d else "retained_earnings" if "retained" in d else
                       "distributions" if "draw" in name.lower() or "distribution" in name.lower() else "contributions")
        return kind, subtype, financial, extra

    def accounts(self, db, used, final=None):
        """Create the accounts the journal uses (and the parents of sub-categories). Returns {QuickBooks name: id}.
        A deleted account, or one with nothing left on it and unused for three years, is created inactive (closed)."""
        final = final or {}
        existing = {(r["type"], r["parent_id"] or "", r["name"]): r["id"] for r in db.execute(
            "SELECT id, type, parent_id, name FROM accounts WHERE entity_id = ?", (self.entity,))}
        out, created = {}, []

        def make(name, kind, subtype, financial, parent=None, extra=None, first=None, last=None, closed=False):
            key = (kind, parent or "", name)
            if key in existing:
                return existing[key]
            aid = new_id("a")
            extra = extra or {}
            db.execute("INSERT INTO accounts (id, entity_id, parent_id, type, subtype, name, is_financial, custody, opened_on, closed_on, "
                       "is_hidden, placement, asset_class, origin, origin_ref, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (aid, self.entity, parent, kind, subtype, name, financial, None, first, last if closed else None,
                        1 if closed else 0, extra.get("placement"), extra.get("asset_class"), ORIGIN, None, now()))
            existing[key] = aid
            created.append((name, kind, subtype, financial, closed))
            return aid

        for name, (first, last) in sorted(used.items()):
            qtype, detail = self.types.get(name, (None, None))
            if qtype is None:
                raise ValueError(f"QuickBooks account {name!r} is not in the chart of accounts; add its type to the configuration")
            kind, subtype, financial, extra = self._account(name, qtype, detail)
            label = plain(name)
            if name in self.crypto:
                label = f"{label} (QuickBooks, at cost)"
            if subtype == "category" and ":" in label:
                parent_name, child = label.rsplit(":", 1)
                parent = None
                for part in parent_name.split(":"):
                    parent = make(part.strip(), kind, "category", 0, parent)
                out[name] = make(child.strip(), kind, "category", 0, parent)
            else:
                stale = final.get(name, Decimal(0)) == 0 and (date.today() - last).days > 3 * 365
                out[name] = make(label.replace(":", " — "), kind, subtype, financial, extra=extra, first=first.isoformat(),
                                 last=last.isoformat(), closed=financial == 1 and (deleted(name) or stale))
        return out, created

    # ---- entries ---------------------------------------------------------------------------------------
    def plan(self, txs, ids, financial, withdrawals=()):
        """Entries to post, and what was left out or bridged. ``ids``: QuickBooks name → account id. ``withdrawals``: the
        dollars FinSoft's records moved out of the holdings (day, amount) on the settlement account, from records_from:
        a QuickBooks deposit of that amount within five days came from there, whatever QuickBooks booked it against."""
        seen, entries, skipped, bridged = Counter(), [], [], []
        settlement = self.config.get("settlement_account")
        open_withdrawals = list(withdrawals)

        def claim(t, amount):
            for i, (d, a) in enumerate(open_withdrawals):
                if a == amount and abs((d - t.day).days) <= 5:
                    return open_withdrawals.pop(i)
            return None

        for t in txs:
            lines = [(l, l.amount) for l in t.lines if l.amount != 0]
            if not lines:
                continue
            ours = self.records_from and t.day >= self.records_from and any(l.account in self.crypto for l, _ in lines)
            if self.records_from and t.day >= self.records_from and not ours:
                banks = [(l, a) for l, a in lines if self.types[l.account][0] == "Bank"]
                others = [(l, a) for l, a in lines if self.types[l.account][0] not in BALANCE_TYPES]
                if len(banks) == 1 and len(banks) + len(others) == len(lines) and banks[0][1] > 0 and claim(t, banks[0][1]):
                    bridged.append((t, -banks[0][1]))
                    lines = banks + [(None, -banks[0][1])]
                    ours = True
            elif ours:
                for l, a in lines:
                    if self.types[l.account][0] == "Bank" and a > 0:
                        claim(t, a)
            if ours and all(l is not None for l, _ in lines):
                keep = [(l, a) for l, a in lines if l.account not in self.crypto | self.crypto_results
                        and self.types[l.account][0] in BALANCE_TYPES]
                if not keep:
                    skipped.append(t)
                    continue
                rest = -sum((a for _, a in keep), Decimal(0))
                bridged.append((t, rest))
                lines = keep + ([(None, rest)] if rest else [])
            sig = "|".join([t.day.isoformat(), t.kind or "", t.number or "", t.name or ""] +
                           [f"{l.account if l else '-'}={a}" for l, a in lines])
            digest = hashlib.sha1(sig.encode()).hexdigest()[:20]
            seen[digest] += 1
            out = []
            for l, a in lines:
                account = settlement if l is None else ids[l.account]
                memo = None if l is None or l.memo == t.memo else l.memo
                if account in financial:
                    out.append(Line(account, a, "USD", a, "cash", memo=memo))
                else:
                    out.append(Line(account, a, role="counter", memo=memo))
            entries.append(Entry(t.day.isoformat(), KIND.get(t.kind, "journal"), ORIGIN, out, payee=t.name, memo=t.memo,
                                 number=t.number, note=f"QuickBooks: {t.kind}" + (" (its crypto lines are in FinSoft's records)" if ours else ""),
                                 external_id=f"{digest}:{seen[digest]}"))
        return entries, skipped, bridged

    def handover(self, db, ids):
        """On the day FinSoft's records start: QuickBooks' cost of the holdings moves to FinSoft's opening of them."""
        if not self.records_from or not self.crypto:
            return None
        day_before = (self.records_from - timedelta(days=1)).isoformat()
        lines = []
        for name in sorted(self.crypto):
            if name not in ids:
                continue
            bal = sum((Decimal(r[0]) for r in db.execute(
                "SELECT l.amount FROM lines l JOIN entries e ON e.id = l.entry_id WHERE l.account_id = ? AND e.status = 'posted' "
                "AND e.occurred_on <= ?", (ids[name], day_before))), Decimal(0))
            if bal:
                lines.append(Line(ids[name], -bal, role="counter"))
        if not lines:
            return None
        total = -sum((Decimal(str(l.amount)) for l in lines), Decimal(0))
        lines.append(Line(self.config["opening_account"], total, role="counter"))
        return Entry(self.records_from.isoformat(), "adjustment", ORIGIN, lines, memo="QuickBooks' cost of the holdings moves to "
                     "FinSoft's opening of them; the difference to FinSoft's cost stays on the opening account",
                     note="QuickBooks import: hand-over to FinSoft's records", external_id="handover")

    # ---- run -------------------------------------------------------------------------------------------
    def run(self, post=False, actor="import"):
        txs, periods = self.journal()
        used, final = {}, defaultdict(Decimal)
        for t in txs:
            for l in t.lines:
                first, last = used.get(l.account, (t.day, t.day))
                used[l.account] = (min(first, t.day), max(last, t.day))
                final[l.account] += l.amount
        db = store.connect(self.ledger_path)
        try:
            if db.execute("SELECT 1 FROM entries WHERE origin = ? LIMIT 1", (ORIGIN,)).fetchone():
                raise ValueError("QuickBooks entries are already in the ledger; this import runs once")
            db.execute("BEGIN")
            ids, created = self.accounts(db, used, final)
            financial = {r[0] for r in db.execute("SELECT id FROM accounts WHERE entity_id = ? AND is_financial = 1", (self.entity,))}
            withdrawals = []
            if self.records_from and self.config.get("settlement_account"):
                withdrawals = [(date.fromisoformat(d), Decimal(a)) for d, a in db.execute(
                    "SELECT e.occurred_on, l.amount FROM lines l JOIN entries e ON e.id = l.entry_id WHERE l.account_id = ? "
                    "AND e.status = 'posted' AND e.kind = 'withdrawal' AND e.occurred_on >= ? AND CAST(l.amount AS REAL) > 0 "
                    "ORDER BY e.occurred_on", (self.config["settlement_account"], self.records_from.isoformat()))]
            entries, skipped, bridged = self.plan(txs, ids, financial, withdrawals)
            ledger = Ledger(db, actor)
            for e in entries:
                ledger.post(e, allow_closed=True, log=False)
            hand = self.handover(db, ids)
            if hand:
                ledger.post(hand, allow_closed=True, log=False)
            report = self.report(db, ids, txs, periods, entries, skipped, bridged, created, hand)
            if post:
                ledger.log("import", self.entity, {"system": "quickbooks", "folder": str(self.folder), "entries": len(entries),
                                                   "skipped": len(skipped), "bridged": len(bridged), "accounts": len(created)})
                db.execute("COMMIT")
            else:
                db.execute("ROLLBACK")
            report["posted"] = post
            return report
        except Exception:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        finally:
            db.close()

    def balances(self, db, ids, on):
        """Ledger balances of the imported accounts on a day, by QuickBooks name (debit positive)."""
        out = {}
        for name, aid in ids.items():
            out[name] = sum((Decimal(r[0]) for r in db.execute(
                "SELECT l.amount FROM lines l JOIN entries e ON e.id = l.entry_id WHERE l.account_id = ? AND e.status = 'posted' "
                "AND e.occurred_on <= ? AND e.origin = ?", (aid, on, ORIGIN))), Decimal(0))
        return out

    def report(self, db, ids, txs, periods, entries, skipped, bridged, created, hand):
        checks = []
        for day, expected in sorted((self.config.get("checks") or {}).items()):
            got = self.balances(db, ids, day)
            for name, value in expected.items():
                sign = -1 if self.types.get(name, ("",))[0] in ("Credit Card", "Accounts payable (A/P)", "Other Current Liabilities",
                                                              "Long Term Liabilities", "Equity") else 1
                have = got.get(name, Decimal(0)) * sign
                checks.append({"day": day, "account": name, "quickbooks": value, "ledger": store.text(have),
                               "equal": have == Decimal(str(value))})
        unbalanced = db.execute("SELECT count(*) FROM (SELECT e.id FROM entries e JOIN lines l ON l.entry_id = e.id WHERE e.origin = ? "
                                "GROUP BY e.id HAVING sum(CAST(l.amount AS REAL)) > 0.005 OR sum(CAST(l.amount AS REAL)) < -0.005)",
                                (ORIGIN,)).fetchone()[0]
        return {"periods": [{"from": str(s), "to": str(e), "file": f, "transactions": n, "stated_total": [str(x) for x in t]}
                            for s, e, f, n, t in periods],
                "transactions": len(txs), "entries": len(entries), "skipped": len(skipped), "bridged": len(bridged),
                "accounts_created": [{"name": n, "type": k, "subtype": s, "financial": bool(f), "closed": c} for n, k, s, f, c in created],
                "handover": None if hand is None else [(l.account_id, store.text(Decimal(str(l.amount)))) for l in hand.lines],
                "skipped_list": [{"day": str(t.day), "kind": t.kind, "memo": t.memo, "lines": [(l.account, str(l.amount)) for l in t.lines]}
                                 for t in skipped],
                "bridged_list": [{"day": str(t.day), "kind": t.kind, "memo": t.memo, "settlement": str(r)} for t, r in bridged],
                "checks": checks, "checks_failed": sum(1 for c in checks if not c["equal"]), "unbalanced_entries": unbalanced}


BALANCE_TYPES = {k for k, v in TYPES.items() if v[0] in BALANCE}


def load_config(path):
    return json.loads(Path(path).read_text())
