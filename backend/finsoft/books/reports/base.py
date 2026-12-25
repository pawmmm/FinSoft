from decimal import Decimal

REPORTS = {}


def report(cls):
    """Register a report class by its ``id``."""
    REPORTS[cls.id] = cls()
    return cls


def window(days, months):
    """Indexes of the last ``months`` entries (all when months is 0 or None)."""
    start = 0 if not months else max(0, len(days) - months)
    return range(start, len(days))


def parts(ctx, rows, labels):
    """Pie-ready parts: amount and share of the positive total; negative amounts are flagged."""
    positive = sum((v for v in rows.values() if v > 0), Decimal(0))
    out = []
    for key, name in labels:
        amount = rows.get(key, Decimal(0))
        out.append({"id": key, "name": name, "amount": f"{amount:.2f}",
                    "share": f"{amount / positive * 100:.2f}" if positive and amount > 0 else None,
                    "negative": amount < 0})
    total = sum(rows.values(), Decimal(0))
    return {"as_of": ctx.as_of, "total": f"{total:.2f}", "parts": out}
