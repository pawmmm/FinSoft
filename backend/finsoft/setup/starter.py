"""The categories and accounts new books start with. They are ordinary ledger data afterwards: the owner renames, adds and
retires them. Names carry the words the bank feed looks for when it suggests a category (``feeds/plaid/feed.py`` HINTS)."""

CATCH_ALL = "Miscellaneous"                  # where spending nobody chose a category for lands

# (name, type, subtype, statement line)
_category = "category"
PERSONAL = tuple((name, "income", _category, None) for name in (
    "Salary", "Interest income", "Dividend income", "Tax refunds", "Gifts received", "Other income",
)) + tuple((name, "expense", _category, None) for name in (
    "Groceries", "Dining", "Fuel", "Auto", "Parking and tolls", "Travel", "Entertainment", "Subscriptions", "Clothing", "Shopping",
    "Medical", "Personal care", "Utilities", "Rent", "Home", "Donations and gifts", "Education", "Insurance", "Taxes",
    "Services", "Interest expense", "Bank fees", CATCH_ALL,
))
COMPANY = (
    ("Sales", "income", _category, None),
    ("Interest income", "income", _category, "other_income"),
    ("Other income", "income", _category, "other_income"),
    ("Cost of goods sold", "expense", _category, "cogs"),
) + tuple((name, "expense", _category, None) for name in (
    "Advertising and marketing", "Bank fees", "Contractors", "Education", "Insurance", "Interest expense", "Legal and accounting",
    "Meals", "Office supplies", "Payroll", "Rent", "Software and subscriptions", "Taxes and licenses", "Travel", "Utilities",
    "Vehicle and fuel", CATCH_ALL,
))
# what a company's owners put in and take out; the feeds file owner money here (``store.owner_equity_account``)
COMPANY_EQUITY = (
    ("Owner contributions", "equity", "contributions", None),
    ("Owner distributions", "equity", "distributions", None),
)

# Accounts set-up can create: kind → (type, subtype, label). Wallets, exchanges and connected bank accounts come from Sources.
ACCOUNT_KINDS = {
    "bank": ("asset", "bank", "Bank account"),
    "cash": ("asset", "cash", "Cash"),
    "credit_card": ("liability", "credit_card", "Credit card"),
    "loan": ("liability", "loan", "Loan or mortgage"),
    "investment": ("asset", "investment", "Investment account"),
}
