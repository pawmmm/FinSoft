"""Dated values of property accounts (the repository: loading and the value in force). See migration 0015."""

import json
from bisect import bisect_right
from dataclasses import dataclass
from decimal import Decimal

METHODS = ("estimate", "appraisal", "sale", "judgement")

# Property accounts: financial asset accounts placed under Property (real estate, vehicles, gold, equipment)
PROPERTY = ("a.type = 'asset' AND a.is_financial = 1 AND (a.placement LIKE 'property/assets%' "
            "OR (a.placement IS NULL AND a.subtype IN ('property', 'vehicle', 'gold', 'asset')))")


@dataclass
class Valuation:
    id: str
    account_id: str
    as_of: str
    value: Decimal
    low: Decimal | None
    high: Decimal | None
    source: str
    method: str
    url: str | None
    evidence: dict | None
    status: str
    origin: str
    created_at: str
    updated_at: str


def _dec(value):
    return None if value is None else Decimal(value)


def row_to_valuation(r):
    return Valuation(r["id"], r["account_id"], r["as_of"], Decimal(r["value"]), _dec(r["low"]), _dec(r["high"]), r["source"], r["method"],
                     r["url"], json.loads(r["evidence"]) if r["evidence"] else None, r["status"], r["origin"], r["created_at"],
                     r["updated_at"])


def load(db, account_ids=None):
    """account id → [Valuation] by day (then by when recorded), every status."""
    sql, params = "SELECT * FROM account_valuations", []
    if account_ids is not None:
        if not account_ids:
            return {}
        sql += f" WHERE account_id IN ({','.join('?' * len(account_ids))})"
        params = list(account_ids)
    out = {}
    for r in db.execute(sql + " ORDER BY as_of, created_at, rowid", params):
        out.setdefault(r["account_id"], []).append(row_to_valuation(r))
    return out


def in_force(valuations, day, exclude=None):
    """The active valuation on or before the day (the latest), else None."""
    active = [v for v in valuations or () if v.status == "active" and v.id != exclude]
    i = bisect_right([v.as_of for v in active], day)
    return active[i - 1] if i else None
