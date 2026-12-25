-- Payees (docs/payees.md): who an entry paid or was paid by, named one way. The purchases' merchants become the payee
-- registry; their payee patterns become text aliases. An alias says which payee a bank wording or Plaid merchant
-- means; an entry keeps its payee (payee_id, with its name in payee) and, apart, the source's own wording (description).
ALTER TABLE merchants RENAME TO payees;
ALTER TABLE payees ADD COLUMN merged_into TEXT REFERENCES payees(id);   -- a payee merged into another one points to it

CREATE TABLE payee_aliases (
  id TEXT PRIMARY KEY,
  payee_id TEXT NOT NULL REFERENCES payees(id),
  kind TEXT NOT NULL CHECK (kind IN ('merchant', 'text')),
  pattern TEXT NOT NULL,             -- merchant: Plaid's merchant_entity_id; text: normalised words the wording contains
  memo TEXT,                         -- what the wording says was bought (e.g. a plan or product), for the entry's memo
  origin TEXT NOT NULL,              -- 'purchases', 'question:<id>', 'mcp:<client>', 'feed:plaid', the app user, 'backfill'
  created_at TEXT NOT NULL,
  UNIQUE (kind, pattern)
);
CREATE INDEX payee_aliases_payee ON payee_aliases(payee_id);

INSERT OR IGNORE INTO payee_aliases (id, payee_id, kind, pattern, memo, origin, created_at)
  SELECT 'pa_' || lower(hex(randomblob(8))), p.id, 'text', j.value, NULL, 'purchases', p.created_at
  FROM payees p, json_each(p.payee_patterns) j WHERE j.value != '';
ALTER TABLE payees DROP COLUMN payee_patterns;

ALTER TABLE entries ADD COLUMN payee_id TEXT REFERENCES payees(id);
ALTER TABLE entries ADD COLUMN description TEXT;   -- the source's own wording (bank descriptor, imported payee), never edited
CREATE INDEX entries_payee ON entries(payee_id);
