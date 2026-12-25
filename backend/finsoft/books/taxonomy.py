"""Declarative structure shared by the account tree, reports and the browser.

Add a group, sub-group, asset class or allocation bucket here; classification rules live in
``classify`` and ``settings``."""

from dataclasses import dataclass


@dataclass(frozen=True)
class SubGroup:
    id: str
    name: str


@dataclass(frozen=True)
class Group:
    id: str
    name: str
    subgroups: tuple[SubGroup, ...]


GROUPS = (
    Group("banking", "Banking", (SubGroup("cash", "Cash"), SubGroup("credit_cards", "Credit Cards"),
                                 SubGroup("other", "Other"))),
    Group("investments", "Investments", (SubGroup("conventional", "Conventional"), SubGroup("crypto", "Crypto"),
                                         SubGroup("retirement", "Retirement"),
                                         SubGroup("unconventional", "Unconventional"))),
    Group("property", "Property", (SubGroup("assets", "Assets"), SubGroup("liabilities", "Liabilities"))),
)

# What a holding is, regardless of which account holds it. Property is counted as equity: real estate and other
# property (vehicles, companies owned, equipment…), each less the loans secured by it, so the classes add up to net worth.
ASSET_CLASSES = (
    ("cash", "Cash"),
    ("stocks", "Stocks"),
    ("crypto", "Crypto"),
    ("gold", "Gold"),
    ("startups", "Startups"),
    ("art", "Art"),
    ("real_estate", "Real estate"),
    ("other_property", "Other property"),
)

# Where wealth sits: liquid, real estate equity, other property, retirement.
ALLOCATION_BUCKETS = (
    ("liquid", "Liquid assets"),
    ("property_equity", "Real estate equity"),
    ("other_property", "Other property"),
    ("retirement", "Retirement accounts"),
)


def subgroup_name(group_id, subgroup_id):
    for group in GROUPS:
        if group.id == group_id:
            for sub in group.subgroups:
                if sub.id == subgroup_id:
                    return sub.name
    raise KeyError((group_id, subgroup_id))


# Where an account appears on the company statements: (id, name, account type). An account's line is set on the
# account (``accounts.report_line``) or else follows its type and subtype (``default_report_line``).
REPORT_LINES = (
    ("income", "Income", "income"),
    ("other_income", "Other Income", "income"),
    ("cogs", "Cost of Goods Sold", "expense"),
    ("expense", "Expenses", "expense"),
    ("other_expense", "Other Expenses", "expense"),
    ("bank", "Bank Accounts", "asset"),
    ("receivable", "Accounts Receivable", "asset"),
    ("other_current_asset", "Other Current Assets", "asset"),
    ("fixed_asset", "Fixed Assets", "asset"),
    ("other_asset", "Other Assets", "asset"),
    ("credit_card", "Credit Cards", "liability"),
    ("payable", "Accounts Payable", "liability"),
    ("other_current_liability", "Other Current Liabilities", "liability"),
    ("long_term_liability", "Long-Term Liabilities", "liability"),
    ("equity", "Equity", "equity"),
)
LINE_NAMES = {i: n for i, n, _ in REPORT_LINES}

DEFAULT_LINES = {
    "income": {"realized_gain": "other_income", "derivatives": "other_income", "retirement_gain": "other_income"},
    "expense": {},
    "asset": {"bank": "bank", "cash": "bank", "receivable": "receivable", "due_from": "receivable",
              "clearing": "other_current_asset", "in_transit": "other_current_asset", "other_asset": "other_current_asset",
              "asset": "fixed_asset", "property": "fixed_asset", "vehicle": "fixed_asset", "equipment": "fixed_asset",
              "gold": "other_asset"},
    "liability": {"credit_card": "credit_card", "loan": "long_term_liability"},
    "equity": {},
}
DEFAULT_BY_TYPE = {"income": "income", "expense": "expense", "asset": "other_asset", "liability": "other_current_liability",
                   "equity": "equity"}


def report_lines_for(account_type):
    return {i for i, _, t in REPORT_LINES if t == account_type}


def report_line(account):
    """The statement line of an account (a dict with type, subtype and report_line)."""
    line = account.get("report_line")
    if line and line in report_lines_for(account["type"]):
        return line
    return DEFAULT_LINES.get(account["type"], {}).get(account.get("subtype") or "") or DEFAULT_BY_TYPE.get(account["type"])


# The profit and loss statement's sections in order (gross profit, net operating income, net other income and net
# income are computed between them; see books/statements.py).
PROFIT_AND_LOSS = ("income", "cogs", "expense", "other_income", "other_expense")

# The balance sheet: a tree of headings whose leaves are statement lines. Retained earnings and net income are computed
# under Equity.
BALANCE_SHEET = (
    ("assets", "Assets", (
        ("current_assets", "Current Assets", ("bank", "receivable", "other_current_asset")),
        "fixed_asset",
        "other_asset",
    )),
    ("liabilities_and_equity", "Liabilities and Equity", (
        ("liabilities", "Liabilities", (
            ("current_liabilities", "Current Liabilities", ("credit_card", "payable", "other_current_liability")),
            "long_term_liability",
        )),
        "equity",
    )),
)
