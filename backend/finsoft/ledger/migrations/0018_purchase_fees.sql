-- An order's fees beside tax and shipping (a state retail delivery fee, a bag or recycling fee): order-level charges,
-- spread over the items with tax and shipping when a payment is filed, never an item of their own.
ALTER TABLE purchases ADD COLUMN fees TEXT NOT NULL DEFAULT '0';
