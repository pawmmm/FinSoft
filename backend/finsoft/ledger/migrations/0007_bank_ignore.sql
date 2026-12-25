-- A connected account can be ignored: it is not part of these books (e.g. a company's account on the same
-- sign-in as the owner's). Its transactions are kept as received but never classified or shown as pending work.
ALTER TABLE bank_accounts ADD COLUMN ignored INTEGER NOT NULL DEFAULT 0;
