-- The book an institution connection belongs to (the Sources page it was connected from): its accounts not mapped
-- yet, or ignored, are listed there only. Existing connections: the book of the accounts they are mapped to.
ALTER TABLE bank_items ADD COLUMN book_id TEXT;
UPDATE bank_items SET book_id = (
  SELECT be.book_id FROM bank_accounts b JOIN accounts a ON a.id = b.account_id JOIN book_entities be ON be.entity_id = a.entity_id
  WHERE b.item_id = bank_items.id ORDER BY b.rowid LIMIT 1);
