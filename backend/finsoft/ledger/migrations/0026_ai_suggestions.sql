-- AI suggestions (docs/payees.md, "AI suggestions"): a model suggests the payee and category of bank wording the rules,
-- aliases and the books' history could not decide. A suggestion only fills in a question; the owner's answer decides.
-- Each wording is sent once per owner (the cache); every call is logged with its tokens and estimated cost (never the
-- wording); every answered question records whether the suggestion was kept.
CREATE TABLE ai_suggestions (
  id TEXT PRIMARY KEY,
  entity_id TEXT NOT NULL REFERENCES entities(id),
  wording_key TEXT NOT NULL,         -- direction, cleaned wording and Plaid's merchant name
  result TEXT NOT NULL,              -- JSON: the validated suggestion (payee_id | new_payee_name, memo, alias, category_id, confidence, reason)
  model TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE (entity_id, wording_key)
);

CREATE TABLE ai_usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL,
  model TEXT NOT NULL,
  items INTEGER NOT NULL,
  input_tokens INTEGER NOT NULL DEFAULT 0,
  output_tokens INTEGER NOT NULL DEFAULT 0,
  cost_usd TEXT NOT NULL DEFAULT '0',  -- estimated from the settings' prices
  outcome TEXT NOT NULL              -- 'ok', 'capped', 'error: <code>', 'invalid'
);
CREATE INDEX ai_usage_at ON ai_usage(at);

CREATE TABLE ai_outcomes (
  question_id TEXT PRIMARY KEY REFERENCES questions(id),
  suggestion_id TEXT REFERENCES ai_suggestions(id),
  payee_suggested INTEGER NOT NULL,
  payee_kept INTEGER,
  category_suggested INTEGER NOT NULL,
  category_kept INTEGER,
  at TEXT NOT NULL
);
