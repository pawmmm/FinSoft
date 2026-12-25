# Payees

How FinSoft names who was paid or who paid: one payee per company, recognised by the many ways banks write it.
Past entries (from an import) are named in owner-approved batches ([below](#naming-past-entries)).

## What a payee is

An entry's payee is **who was paid or who paid**: the company that bills the charge, named one way. What was
bought goes in the memo. The bank's own wording is kept unchanged in a field of its own.

| Bank wording | Payee | Memo |
|---|---|---|
| `HLU*Hulu 000000000000-U`, `Hlu Huluplus` | Hulu | Hulu Plus |
| `Prime Video Channels - 0000`, `Amazon Prime Video` | Amazon | Prime Video Channels |
| `ANNUAL MEMBERSHIP FEE …`, `Member Fee - 0000` | the card's institution | Annual membership fee |
| `SQ *BLUEDOOR Cafe` | Bluedoor Cafe | (the processor, Square, is noted apart) |

Rule for "who": the company you would contact about the charge. A brand billed by a parent company goes
under the parent (Prime Video → Amazon). A business with separate accounts and invoices keeps its own payee
(Amazon Web Services). A transfer between the owner's own accounts has no payee.

## Model

- **`payees`**: id, name (unique, case-insensitive, 1 to 120 characters), created_at, merged_into (a merged payee
  points to the payee that absorbed it). The purchases' merchants are payees (`purchases.merchant_id`). Payees are
  shared by all books (Amazon is Amazon in every book); a book's list shows the payees its entries use and those no
  entry uses yet. Filing rules stay per owner.
- **`payee_aliases`**: id, payee_id, kind, pattern (unique per kind), memo (optional product label, e.g. "Prime
  Video Channels"), origin (`question:<id>`, `feed:plaid`, `mcp:<client>`, the owner, `backfill`), created_at. Kinds:
  - `merchant`: Plaid's `merchant_entity_id`, the most stable key;
  - `text`: a run of normalized words that the wording must contain (`hulu`, `prime video channels`).
- **`entries.payee_id`**: the payee, when known. **`entries.payee`** is the payee's name, kept equal to it by the
  store on every rename or merge, so searches and reports that read the text keep working. Entries without a
  payee id keep their text.
- **`entries.description`**: the bank's or source's original wording, never edited. Register search includes it.

Every change is in the audit log: `payee_create`, `payee_rename`, `payee_merge` (moves aliases, entries, purchases
and the payee's filing rules), `payee_alias_add`, `payee_alias_memo`, `payee_alias_remove`, `payee_assign`,
`payee_backfill`.

## Resolving a wording

`payees/resolve.py` is pure logic with no database writes (`payees.Registry` loads the registry and calls it). Given
the wording, Plaid's `merchant_name` and `merchant_entity_id`, and the account's institution, it tries these in
order:

1. A `merchant` alias for the `merchant_entity_id`.
2. A `text` alias matched against the cleaned wording. The longest match wins, and a tie is no match.
   Cleaning lowercases the text and removes:
   - a card processor's prefix (`SQ *`, `TST*`, `SP *`, `PAYPAL *`, `ADY*`, `IN *`…; Square and Toast also without the
     star), a generic list kept in code. A merchant's own abbreviation (`HLU*`, `NFI*`, `AMZN Mktp`) is not a
     processor: an alias names it;
   - words containing digits (store numbers, order refs, card ends);
   - phone numbers, and a trailing city and state.
3. Institution charges and interest: a wording made only of fee or interest words (annual or membership fee, late fee,
   interest charge, foreign transaction fee, interest paid or earned…), after the institution's own name, resolves to
   the account's institution. The memo is the fee
   wording in sentence case. Card-holder names after the fee words are dropped. The bank feed files such a charge
   by its wording first (interest paid, an annual fee), not by everything done with the institution
   ([feeds](feeds.md#banks-and-cards-plaid)).
4. Plaid's merchant name, or the whole cleaned wording, is already a payee's name: that payee.
5. Plaid's `merchant_entity_id` with a `merchant_name`, but no alias: the payee is created (or one with the same name
   reused) and the `merchant` alias added, origin `feed:plaid`.
6. Nothing matches: **unresolved**, with a suggested name (the cleaned wording in title case). The bank question asks
   for the payee; the answer saves a `text` alias, so the wording is never asked about again.

The memo comes from the alias's `memo` (or the institution charge's label). A memo the owner wrote is never
replaced.

## Where payees are used

| Area | How |
|---|---|
| Bank feed (`feeds/plaid/feed.py`) | Every transaction is resolved. A posted entry gets the payee, the alias's memo (with no payee, the bank's wording) and the wording as its description. Payee rules are keyed `payee:<id>` first, so one rule covers every variant; older keys (Plaid merchant id, words) still match. A question shows the payee the wording means, or the suggested new name; answering with a payee saves the alias. See [feeds](feeds.md#banks-and-cards-plaid). |
| Bills and invoices | A payment the feed matches to an open document is posted with the document's counterparty as payee ([feeds](feeds.md#banks-and-cards-plaid)). |
| Crypto answers (`feeds/engine.py`) | A payee given in an answer goes through the registry. |
| Purchases (`purchases/`) | The purchase's merchant is a payee; its `payee_aliases` become `text` aliases. |
| Agents (`accounting/service.py`, MCP) | `entry_post` resolves the payee name; the preview warns when it would create a payee. Tools: `payees_list`, `payees_unresolved` (`books:read`); `payee_create`, `payee_rename`, `payee_merge`, `payee_alias_add`, `payee_alias_remove` (`entries:write`). See [mcp](mcp.md). |
| Register | Editing an entry's description picks from the book's payees (or names a new one); the bank's wording shows beside the payee when it differs. |
| Payees page (`/b/<book>/payees`) | The book's payees, most used first, searched on the server by name or wording: rename, merge (into a payee found by name), add or remove wording; and the bank wording no payee is known for yet, to name — not bare account movements (an ATM withdrawal, a deposited check, an online transfer: `resolve.no_payee`), which have no company. HTTP: `GET /api/v1/payees`, `GET /api/v1/payees/unresolved`, `POST /api/v1/payees`, `PUT /api/v1/payees/{id}`, `POST /api/v1/payees/{id}/merge`, `POST /api/v1/payees/{id}/aliases`, `POST /api/v1/payees/aliases/{alias_id}/remove` (writes: the signed-in owner). |
| Reports | Group by the payee's text, which every linked entry carries, so renamed and merged payees pool. |

## AI suggestions (OpenAI)

Rules, aliases and the books' own history decide first. When they cannot, one model call suggests the
**payee and the category together**. A suggestion is never posted on its own: it fills in the question, and
the owner's answer decides (saving the alias and, with "always", the filing rule).

**When it is called.** For open bank questions about a payment or a deposit (not payments the question offers to match
to a document) whose payee is unresolved, whose category has no suggestion, or both; and for a transfer question whose
other account nothing found (no suggestion) and whose wording names no known payee, since the bank may call a fee or a
tax withheld a transfer (the model is told to give neither payee nor category for a real move between the owner's
accounts): after every bank sync, and each minute from the schedule for questions asked in between (an
answer, an account mapped). Calls are batched (up to 20 transactions) and cached by wording and owner, so the same
wording is never sent twice. Questions are created without waiting; the suggestion is added when the call returns,
and a failed call leaves the question as it was. An answer with nothing usable is kept as well, so that wording is not
sent again. When OpenAI refuses the request itself (HTTP 400, 401, 403 or 404, or an unknown model, a bad key, no quota),
suggestions pause: no call is made until the owner changes the model or the key or turns suggestions back on, and the
Questions and Match rules pages say why. Other failures (OpenAI unreachable, its server errors) are tried again.

**What is sent (the minimum):**
- the wording, Plaid's merchant name and category, the amount and its direction, the date, the account type
  (checking, credit card…) and the institution;
- the book's kind (personal or company), never owner names or account numbers;
- the owner's category list (ids and names, with parent names);
- up to 30 candidate payees: existing payees whose names or aliases are closest to the wording, each with the
  category the books file it to most often.

Requests use the Responses API with `store: false`.

**What comes back** (a strict JSON schema): for each transaction, `payee_id` or a new payee name, `memo`,
`alias_pattern`, `category_id` (one from the list sent, or null), `confidence` (0–1) and `reason` (one line).
FinSoft checks every field — the category must be the owner's, the alias must be words found in the wording, a name
has 1 to 120 characters — and drops anything invalid. The question shows the suggestion and its reason.

**Where it lives:** `finsoft/suggest/`, apart from feeds and the ledger:
- `openai_client.py`: transport only, plain HTTPS with a timeout and no SDK; the transport can be replaced (tests
  and the synthetic installations use a fake).
- `service.py`: builds the request, checks the answer, keeps the cache (`ai_suggestions`), the usage log
  (`ai_usage`) and whether each suggestion was kept (`ai_outcomes`).
- `routes.py`: `GET /api/v1/ai`, `PUT /api/v1/ai/settings`, `PUT /api/v1/ai/key`, `DELETE /api/v1/ai/key`.

**Settings** (the Match rules page, "AI suggestions"; see [configuration](configuration.md)):
- The API key goes in the secret store under `openai.key` (service `org.finsoft.server`), pasted on the Match rules
  page. It is never written to the database, logs or `finsoft.env`; the audit log keeps its last four characters.
- The `ai_suggestions` setting: on or off (off until a key is entered, on once it is), the model (default
  `gpt-6.2-sol`), the monthly cap (default $5), the model's prices per million tokens for the estimate (defaults:
  $2.00 in, $10.00 out; set them with the model, from OpenAI's pricing page) and, once OpenAI refused a request,
  when and why suggestions paused. Calls stop once the month's estimated spend reaches the cap. OpenAI shuts models down
  (its deprecations page gives the dates): a model it no longer serves pauses suggestions until another is chosen.
- Usage log: one row per call (time, model, transactions, tokens, estimated cost, outcome), with no wording in it.

**Measuring it:** every answered question records whether the suggested payee and category were kept; the Match
rules page shows how often. Nothing is filed on a suggestion alone.

## Naming past entries

Imported entries carry their wording as payee. `scripts/payees_backfill.py` names them in batches the owner
reviews, never by rebuilding the ledger (files in `<data dir>/payees-backfill/`):

1. `propose` (read-only): groups every unnamed entry's text by its cleaned words, with the resolver's answer and a
   suggested name, ranked by number of entries (`groups.csv`).
2. `suggest` (optional): an AI first pass over the groups not yet in a batch file — each group's wording, its books'
   kinds and the registry's names are sent, no amounts or dates — writing `ai-first-pass.csv` with an action, a payee
   and a confidence per group. Usage is logged and capped like the suggestions above.
3. The owner decides each batch: a CSV with `key, action, payee, memo`, where the action is `payee` (name the group),
   `memo` (the text is what the entry is, not who: it moves to an empty memo) or `skip`.
4. `apply BATCH.csv [--dry-run]`: for each entry, `description` takes the old text, `payee_id` and `payee` are set,
   and `memo` is filled only when empty. Entries that have a payee are left alone, so a batch can run twice. One
   `payee_backfill` audit row per group lists its entries.

Amounts never change: after each batch the line figures are compared with the backup taken before it.

## Tests

`tests/test_payees.py` (resolver and registry), `test_plaid_payees.py` (the bank feed), `test_payee_service.py` (the
service, routes and MCP tools), `test_suggestions.py` (AI suggestions with a fake transport, the schedule),
`test_document_payments.py` (bill and invoice payments), `test_payees_backfill.py` (the history clean-up); the
browser flow in `frontend/e2e/banks.spec.ts`.
