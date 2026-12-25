# One-time imports

## QuickBooks Online (company books)

```
python -m finsoft import-quickbooks <folder>            # dry run: posts inside a transaction, checks, rolls back
python -m finsoft import-quickbooks <folder> --post     # once: writes the ledger (refused if already imported)
```

The folder holds QuickBooks' **Journal** report exported to Excel, in as many periods as QuickBooks allows (each in its
own sub-folder; the periods must join without a gap), the **Chart of Accounts** (CSV), and `import.json`:

| Key | Meaning |
|---|---|
| `entity` | the ledger owner (entity) the company's books belong to |
| `types` | QuickBooks type and detail type of accounts the chart no longer lists (deleted accounts) |
| `holdings`, `holding_results` | QuickBooks accounts for holdings FinSoft records itself (e.g. crypto), and their results |
| `records_from` | the day FinSoft's own records of those holdings start |
| `settlement_account`, `opening_account` | FinSoft accounts for the holdings' dollars and their opening |
| `checks` | QuickBooks' balances by day and account (accrual), compared with the ledger after posting |

Accounts are created by QuickBooks type (banks, cards, loans, fixed assets, investments as financial accounts;
receivables, payables and other current items as balance accounts; equity; income and expense categories, "Parent:Child"
as sub-categories). Every transaction becomes one balanced entry (origin `import:quickbooks`), closed periods included.
Before `records_from`, QuickBooks' holdings are imported at its cost and handed over to `opening_account` on that day;
from then, entries that only move the holdings or their results are left out, and deposits of FinSoft's withdrawals of
them are posted against `settlement_account`. The report (`dry-run-report.json`, `import-report.json`) lists what was
created, left out and bridged, and each check. Keep the report with the installation's records.
