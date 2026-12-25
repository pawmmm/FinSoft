-- Invoices (what an owner is owed: it billed someone) and bills (what an owner owes: it was billed), as documents
-- (docs/books.md, "Invoices and bills"). For a cash-basis owner a document is not a ledger entry: it changes no balance
-- and no statement until it is paid. Its payment is an entry (posted here, or one already in the books linked to it)
-- that records the income or expense on the day the money moves, split by the document's lines. A document is paid
-- when its payments' entries (posted ones only) add up to its total; nothing here is deleted, a wrong one is voided.
CREATE TABLE documents (
  id TEXT PRIMARY KEY,
  entity_id TEXT NOT NULL REFERENCES entities(id),
  kind TEXT NOT NULL CHECK (kind IN ('invoice', 'bill')),
  number TEXT NOT NULL,              -- the document's number as issued (an invoice's own, a bill's as the supplier gave it)
  counterparty TEXT NOT NULL,        -- who is billed (invoice) or who billed (bill)
  issued_on TEXT NOT NULL,
  due_on TEXT,
  memo TEXT,
  note TEXT,                         -- why: the evidence or the owner's decision
  total TEXT NOT NULL,               -- the lines' sum, positive
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'void')),   -- paid / partly paid are worked out from payments
  void_reason TEXT,
  origin TEXT NOT NULL,              -- 'mcp:<client>' or the app user
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX documents_number ON documents(entity_id, kind, number) WHERE status != 'void';
CREATE INDEX documents_entity ON documents(entity_id, kind, issued_on);

CREATE TABLE document_lines (
  id TEXT PRIMARY KEY,
  document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  position INTEGER NOT NULL,
  description TEXT NOT NULL,
  amount TEXT NOT NULL,              -- positive
  account_id TEXT NOT NULL REFERENCES accounts(id)   -- where the line goes when paid: an invoice's income, a bill's expense
);
CREATE INDEX document_lines_document ON document_lines(document_id, position);

CREATE TABLE document_payments (
  id TEXT PRIMARY KEY,
  document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  entry_id TEXT NOT NULL REFERENCES entries(id),
  paid_on TEXT NOT NULL,
  amount TEXT NOT NULL,              -- positive: how much of the document this entry paid
  allocations TEXT NOT NULL,         -- JSON {document line id: amount}: the part of each line it paid
  how TEXT NOT NULL CHECK (how IN ('posted', 'linked')),   -- posted with the payment, or an entry already in the books
  created_at TEXT NOT NULL,
  UNIQUE (document_id, entry_id)
);
CREATE INDEX document_payments_entry ON document_payments(entry_id);
