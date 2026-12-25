-- Where an account appears on the company statements (books/taxonomy.py REPORT_LINES): profit and loss — income,
-- cost of goods sold, expenses, other income, other expenses; balance sheet — bank accounts, accounts receivable, other
-- current assets, fixed assets, other assets, credit cards, accounts payable, other current liabilities, long-term
-- liabilities, equity. NULL: the default for the account's type and subtype.
ALTER TABLE accounts ADD COLUMN report_line TEXT;
