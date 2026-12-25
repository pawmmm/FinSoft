from decimal import Decimal

from ..context import money
from .base import report, window


@report
class NetWorthByMonth:
    id = "net-worth-by-month"
    title = "Net worth by month"

    def build(self, ctx, months=24):
        """Assets (accounts with a positive value), liabilities (negative) and net worth at each month end. An account
        under a parent in the book (accumulated depreciation under its equipment) counts with its parent, so a contra
        account reduces the asset it belongs to instead of showing as a liability."""
        top = lambda a: ctx.accounts[a].get("parent_id") if ctx.accounts[a].get("parent_id") in ctx.accounts else a
        rows = []
        for i in window(ctx.months, months):
            assets = liabilities = Decimal(0)
            values = {}
            for a in ctx.valuers:
                v = ctx.monthly[a][i]
                if v.value is not None:
                    values[top(a)] = values.get(top(a), Decimal(0)) + v.value
            for value in values.values():
                if value >= 0:
                    assets += value
                else:
                    liabilities += value
            day = ctx.months[i]
            rows.append({"month": day[:7], "day": day, "assets": money(assets), "liabilities": money(liabilities),
                         "net_worth": money(assets + liabilities)})
        return {"as_of": ctx.as_of, "rows": rows, "available_months": len(ctx.months)}
