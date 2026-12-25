"""Private investments: positions (a startup, a fund, the fees a fund kept) held in an account, and their dated
valuations ("marks"). There is no market price for these: a mark records what a position is worth from a day on,
how that was decided (a priced round, an exit, a shutdown, a platform's estimate, a judgement from an update) and
why. An account with positions is valued by them; its ledger lines keep cost and cash flows.

Valuation rules, strongest evidence first: an exit, shutdown or IPO; a priced round (the new price against the entry
price, or a SAFE's cap against the new round's valuation); clear signs in investor updates (down round, pay-to-play,
no news); the platform's estimate; otherwise cost."""

import json
from bisect import bisect_right
from dataclasses import dataclass, field
from decimal import Decimal

from .store import LedgerError, new_id, now, text

METHODS = ("cost", "round", "exit", "fold", "update", "platform", "judgement", "year_end")
STATUSES = ("active", "acquired", "folded", "ipo", "exited")
KINDS = ("company", "fund", "fees")


@dataclass
class Mark:
    as_of: str
    value: Decimal
    method: str
    source: str | None = None
    rationale: str | None = None
    inputs: dict | None = None
    id: str | None = None


@dataclass
class Position:
    id: str
    account_id: str
    name: str
    name_at_investment: str | None
    vehicle: str | None
    holder: str | None
    kind: str
    status: str
    invested_on: str
    exited_on: str | None
    invested: Decimal
    distributions: Decimal
    details: dict
    marks: list = field(default_factory=list)        # [Mark] by day, then in the order recorded

    def mark_on(self, day):
        """The mark in force on the day: the last one on or before it; None before the investment. Without a mark,
        the position is at cost."""
        if day < self.invested_on:
            return None
        days = [m.as_of for m in self.marks]
        i = bisect_right(days, day)
        return self.marks[i - 1] if i else Mark(self.invested_on, self.invested, "cost")

    def value_on(self, day):
        mark = self.mark_on(day)
        return None if mark is None else mark.value


def load(db, account_ids):
    """account id → [Position] (with marks), for the accounts given."""
    if not account_ids:
        return {}
    marks = ",".join("?" * len(account_ids))
    positions = {}
    for r in db.execute(f"SELECT * FROM private_positions WHERE account_id IN ({marks}) ORDER BY invested_on, rowid", list(account_ids)):
        positions[r["id"]] = Position(r["id"], r["account_id"], r["name"], r["name_at_investment"], r["vehicle"], r["holder"],
                                      r["kind"], r["status"], r["invested_on"], r["exited_on"], Decimal(r["invested"]),
                                      Decimal(r["distributions"]), json.loads(r["details"]) if r["details"] else {})
    if positions:
        ids = ",".join("?" * len(positions))
        for r in db.execute(f"SELECT * FROM private_marks WHERE position_id IN ({ids}) ORDER BY as_of, rowid", list(positions)):
            positions[r["position_id"]].marks.append(Mark(r["as_of"], Decimal(r["value"]), r["method"], r["source"], r["rationale"],
                                                          json.loads(r["inputs"]) if r["inputs"] else None, r["id"]))
    out = {}
    for p in positions.values():
        out.setdefault(p.account_id, []).append(p)
    return out


def _day(value, what):
    if not isinstance(value, str) or len(value) != 10 or value[4] != "-" or value[7] != "-":
        raise LedgerError(f"{what} must be a day (YYYY-MM-DD)")
    return value


def add_position(ledger, account_id, name, invested_on, invested, origin, *, name_at_investment=None, vehicle=None, holder=None,
                 kind="company", status="active", exited_on=None, distributions="0", details=None, external_ref=None):
    """Record a position in an account (an asset account of its owner); returns its id."""
    db = ledger.db
    account = db.execute("SELECT type FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if account is None or account[0] != "asset":
        raise LedgerError("A position is held in an asset account")
    if kind not in KINDS or status not in STATUSES:
        raise LedgerError("Unknown position kind or status")
    position_id = new_id("pos")
    db.execute("INSERT INTO private_positions (id, account_id, name, name_at_investment, vehicle, holder, kind, status, invested_on, "
               "exited_on, invested, distributions, details, origin, external_ref, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (position_id, account_id, name, name_at_investment, vehicle, holder, kind, status, _day(invested_on, "The investment date"),
                None if exited_on is None else _day(exited_on, "The exit date"), text(Decimal(invested)), text(Decimal(distributions)),
                json.dumps(details, sort_keys=True) if details else None, origin, external_ref, now()))
    ledger.log("position", position_id, {"account": account_id, "name": name, "invested_on": invested_on, "invested": str(invested),
                                         "origin": origin})
    return position_id


def add_mark(ledger, position_id, as_of, value, method, origin, *, source=None, rationale=None, inputs=None, log=True):
    """Record what a position is worth from a day on; returns the mark's id."""
    if method not in METHODS:
        raise LedgerError(f"Unknown valuation method {method!r}")
    value = Decimal(value)
    if value < 0:
        raise LedgerError("A position's value is not negative")
    if ledger.db.execute("SELECT 1 FROM private_positions WHERE id = ?", (position_id,)).fetchone() is None:
        raise KeyError(position_id)
    mark_id = new_id("mark")
    ledger.db.execute("INSERT INTO private_marks (id, position_id, as_of, value, method, source, rationale, inputs, origin, created_at) "
                      "VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (mark_id, position_id, _day(as_of, "The valuation date"), text(value), method, source, rationale,
                       json.dumps(inputs, sort_keys=True) if inputs else None, origin, now()))
    if log:
        ledger.log("mark", position_id, {"as_of": as_of, "value": str(value), "method": method, "rationale": rationale})
    return mark_id
