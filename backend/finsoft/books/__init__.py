"""Books: owner-facing views over the master ledger.

A *book* is a set of ledger owners viewed together (Personal, a company). Modules:

- ``taxonomy``   the account groups, asset classes and allocation buckets (declarative)
- ``settings``   books and classification defaults, plus optional local overrides
- ``classify``   account → group/sub-group, holding → asset class, category → income/expense
- ``data``       the only SQL: reads one book's accounts, legs, lots and prices
- ``valuation``  holdings and values of accounts on any date (register, crypto ledger)
- ``groupings``  the account tree with balances
- ``snapshots``  holdings of one account or a rolled-up set of accounts
- ``reports``    registry of chart-ready reports (net worth, income vs expenses, allocations)
- ``service``    builds and caches a book's context; ``api`` is the HTTP transport
"""
