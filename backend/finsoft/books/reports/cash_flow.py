from collections import defaultdict
from decimal import Decimal

from ..context import money
from .base import report, window


@report
class IncomeVsExpenses:
    id = "income-vs-expenses"
    title = "Income vs. expenses"

    def build(self, ctx, months=24):
        """Amounts posted to the book's categories by month. Transfers post to no category and are left
        out. Expenses are shown as positive spending (refunds reduce them)."""
        income, expenses = defaultdict(Decimal), defaultdict(Decimal)
        accounts = ctx.data.category_accounts
        for day, account_id, amount in ctx.data.categories:
            if accounts[account_id]["type"] == "income":
                income[day[:7]] -= amount
            else:
                expenses[day[:7]] += amount
        rows = []
        for i in window(ctx.months, months):
            m = ctx.months[i][:7]
            inc, exp = income.get(m, Decimal(0)), expenses.get(m, Decimal(0))
            rows.append({"month": m, "income": money(inc), "expenses": money(exp), "net": money(inc - exp)})
        return {"as_of": ctx.as_of, "rows": rows,
                "income_categories": sorted({a["name"] for a in accounts.values() if a["type"] == "income" and a["parent_id"] is None})}
