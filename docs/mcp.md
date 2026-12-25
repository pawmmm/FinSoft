# FinSoft MCP server

An agent the owner approves can work as the books' accountant: read the books, answer questions, post and correct
entries, keep the chart of accounts, reconcile, close filed years — see [Accounting](#accounting).

FinSoft exposes one [Model Context Protocol](https://modelcontextprotocol.io) server through which AI agents
(Claude Code, Codex, or any MCP client) work with the books. It covers reading the books, answering questions and entering transactions; its areas:

- **Property**: list property accounts (real estate, vehicles, gold), record a new value.
- **Purchases**: submit itemised purchases (online orders, receipts) from any merchant; FinSoft stores them,
  matches each payment to the card or bank charge, and files the charge by the items' categories.
- **Accounting**: everything an accountant does in the books — read accounts, entries and statements; answer
  questions; post, void and correct journal entries; add and edit accounts; reconcile; close filed years.

FinSoft never browses or calls an AI itself: an agent the owner runs fetches the data (with its own browser
tooling) and submits it here. What the agent reads, and which AI provider sees it, is the agent's side.

## Principles

- **MCP is the only intake.** No separate HTTP intake API; the MCP tools are the contract.
- **Agents submit; FinSoft decides.** Every submission is stored as received (evidence), checked, and reaches
  the ledger only through the same posting path as the feeds (rules, matches, questions).
- **The accountant's permissions are separate.** Posting, voiding, answering, changing accounts, reconciling and
  closing years are each a permission the owner approves for a connection. Every write goes through the ledger's
  posting rules and is in the audit log under `mcp:<client>`; nothing is deleted (wrong entries are voided). An agent
  never changes settings, feeds or connections, and never reopens a closed year.
- **Approved per client.** A client connects through OAuth and the owner approves it in FinSoft, choosing
  books and scopes; the owner can revoke it at any time.
- **Generic.** Merchants, payee patterns, categories and properties are ledger data; nothing in the source names a
  merchant or an owner.
- **Layers:** MCP transport (`mcp/`) → services (`property/`, `purchases/`) → repositories (SQL) — the transport
  holds no logic, so the same services can serve the web app.

## Transport

- **Streamable HTTP** at `/mcp` on the FinSoft server (same process and port as the API: `http://localhost:8770/mcp`
  on this computer, `https://<host>/mcp` on a server). Built with the official Python MCP SDK (`mcp` package),
  mounted into the FastAPI app.
- `/mcp`, the OAuth endpoints and `/.well-known/oauth-*` are routed to the MCP app before FinSoft's API
  (`mcp/server.py`, `Dispatch`), inside the host check; they are outside the cookie session, and `/mcp` requires a
  bearer access token. The MCP app's own DNS-rebinding protection allows FinSoft's configured hosts only.
- Stateless HTTP with JSON responses: every request stands alone, so a server restart never breaks an agent.
- The address is `FINSOFT_BASE_URL` when set (a server), else `http://localhost:<port>`; it is the OAuth issuer
  and the resource (`<address>/mcp`).
- Every tool result is JSON with a declared output schema; errors are tool errors with a message the agent can
  act on ("charge $120.00 on card ••4242 not found between Oct 3 and Oct 13").

## Authentication and approval

FinSoft is both the **authorization server** and the **resource server**, following the MCP authorization
spec (OAuth 2.1):

| Piece | Endpoint |
|---|---|
| Protected resource metadata (RFC 9728) | `/.well-known/oauth-protected-resource` |
| Authorization server metadata (RFC 8414) | `/.well-known/oauth-authorization-server` |
| Dynamic client registration (RFC 7591) | `POST /register` |
| Authorization (code + PKCE S256 only) | `GET /authorize` → the approval page in the web app (`/connect/<request>`) |
| Token (code exchange, refresh with rotation) | `POST /token` |
| Revocation | `POST /revoke` |

The endpoints are the official Python SDK's; FinSoft supplies the provider behind them (`mcp/oauth.py`) and the
storage (`mcp/store.py`).

**Connecting a client:** the client registers, opens the browser at `/authorize`; FinSoft asks the owner
to sign in (an `owner` role is required), then shows the **approval page**: the client's name, its redirect
host, the requested scopes in plain words, and the books it may use (checkboxes; nothing preselected beyond what
was asked). *Approve* issues a code; *Deny* returns an error to the client.

**Apps** (`/apps`, in the top bar): every approved client with its books, scopes, approval date, last use and last
tool called. *Change* sets its books and permissions — at once, on its live tokens, and refreshed tokens carry what
is approved now (audit log `mcp_change`); *Revoke* ends its tokens at once.

**Tokens:** opaque random strings, stored only as SHA-256 hashes. Access tokens live 1 hour; refresh tokens 30
days, rotated on each use (a reused refresh token revokes the grant). Each token carries the grant's scopes and
books; every call is checked against both. Redirect URIs must be loopback (`http://127.0.0.1:*`,
`http://localhost:*`) or HTTPS, matched exactly as registered.

**Headless agents** (a scheduled job with no browser at hand) connect once interactively; the client keeps the
refresh token. Clients that cannot do OAuth get a *personal token* created on the Apps page (same
scopes and books, shown once, revocable) — the only exception.

**Scopes** (grow with the server):

| Scope | Allows |
|---|---|
| `property:read` | list property accounts and their values |
| `property:write` | record a property value |
| `purchases:write` | submit purchases; read their match status; list categories |
| `books:read` | the chart of accounts and balances, entries, statements, questions, reconciliations, periods, change history |
| `questions:write` | answer questions as on the Questions page |
| `entries:write` | post, void (with a replacement) and correct journal entries; re-identify crypto lots |
| `accounts:write` | add accounts and categories, rename, make inactive, set statement lines and parents |
| `reconcile:write` | reconcile accounts against statements |
| `periods:write` | close filed years (reopening stays with the owner, in FinSoft) |

**Audit:** approvals, denials, revocations, personal tokens and a reused refresh token are in the ledger's audit
log; every write a tool makes will be logged with the actor `mcp:<client name>`. Calls update the grant's last use
and last tool (outside the audit log, so they do not mark the books as changed).

### Schema (migration `0014_mcp.sql`)

```
oauth_clients   id, name, info JSON (the registration), registered_at
oauth_requests  id, client_id, params JSON, created_at, expires_at, status (open|approved|denied)
oauth_grants    id, kind (oauth|personal), client_id, name, approved_by, scopes JSON, books JSON, approved_at,
                revoked_at, last_used_at, last_tool
oauth_codes     code_hash, grant_id, client_id, redirect_uri, redirect_uri_explicit, code_challenge, scopes,
                resource, expires_at, used_at
oauth_tokens    token_hash, grant_id, kind (access|refresh|personal), scopes, resource, expires_at, created_at,
                revoked_at, replaced_by
```

## Tools

Names are grouped by area so the server can grow without renames.

| Tool | Scope | Purpose |
|---|---|---|
| `whoami` | any | the client's books and scopes |
| `property_list` | `property:read` | property accounts in the approved books |
| `property_set_value` | `property:write` | record a property's value on a day |
| `categories_list` | `purchases:write` | a book's spending categories (ids, names, parents), for item categories |
| `purchases_submit` | `purchases:write` | submit one or more purchases (idempotent) |
| `purchases_status` | `purchases:write` | what happened to submitted purchases (matched, waiting, asked, rejected) |
| `cards_list` | `purchases:write` | the cards purchases can be paid with: last digits and the other numbers each is used under (virtual, reissued) |
| `purchases_unmatched_charges` | `purchases:write` | a merchant's card charges not yet matched to a purchase (date, amount, card digits) — so an agent fetches only what is missing |
| `accounts_list`, `entries_find`, `entry_get`, `statement_profit_and_loss`, `statement_balance_sheet`, `statement_trial_balance`, `statement_capital_gains`, `questions_list`, `reconciliation_status`, `periods_list`, `changes_list` | `books:read` | read the books (see [Accounting](#accounting)) |
| `question_answer` | `questions:write` | answer a question |
| `entry_post`, `entry_void`, `entry_move_line`, `entry_describe`, `entry_relot`, `lot_set_cost` | `entries:write` | journal entries; lots' re-identification and found costs |
| `documents_list` | `books:read` | invoices and bills, with lines, what is paid and still owed (see [Invoices and bills](#invoices-and-bills)) |
| `document_issue`, `document_pay`, `document_link_payment`, `document_void` | `entries:write` | record an invoice or bill, its payment (an entry), link a payment already in the books, void |
| `payees_list`, `payees_unresolved` | `books:read` | the payees of the approved books with their aliases; bank wording no payee is known for yet (see [Payees](#payees)) |
| `payee_create`, `payee_rename`, `payee_merge`, `payee_alias_add`, `payee_alias_remove` | `entries:write` | keep the payee registry |
| `payee_split_rule_set` | `entries:write` | share out a payee's future charges between categories, by weight (`dry_run` first; see [feeds](feeds.md)) |
| `account_create`, `account_update` | `accounts:write` | the chart of accounts |
| `account_reconcile` | `reconcile:write` | reconcile to a statement |
| `period_close` | `periods:write` | close a filed year |

Tool descriptions carry the reading rules an agent needs ("amounts exactly as shown, to the cent; one payment
per card charge; dates as YYYY-MM-DD in the merchant's time zone").

## Property

### Model

Property accounts are financial asset accounts placed under Property: subtype `property` (real estate), `vehicle` or `gold` (coins and bars held as property),
or any asset account placed under Property (equipment). A property's **value lives in the ledger**: recording a
value posts a **revaluation** entry (kind `revaluation`, origin `valuation`) on its day — the property account against
the owner's *Property revaluation* equity account (created when first needed) — for the difference between the new
value and the account's balance that day. The register shows it (payee: the source; memo: method, value and range;
note: the link) and the balance is the value; net worth, history and allocations follow from the ledger as for any
account. Cost is the balance without revaluation entries.

The reading behind each entry is kept as its provenance (`ledger/valuations.py`, migration 0015):

```
account_valuations
  id, account_id, as_of, value, low, high, source, method (estimate|appraisal|sale|judgement), url,
  evidence JSON [{sha256, path, kind, bytes}], status (active|pending|rejected), origin ("mcp:<client>", "manual"),
  created_at, updated_at;  UNIQUE (account_id, as_of, source)
```

Revaluation entries are derived from the active readings: recording, replacing, accepting or back-dating a reading
voids the account's revaluation entries from that day on and posts them again in order (each the difference from the
balance that day), so every reading holds exactly from its day and later purchases or improvements stay in the
balance. A pending (held) or rejected reading posts nothing.

The owner can record a value by hand: click the value in the account page's header (value, day, source, method,
link; `POST /api/v1/books/<book>/accounts/<account>/value`, origin `manual`, never held for review).

Evidence (page text, a screenshot) is kept in the data directory under `evidence/<year>/<sha256>.<ext>`
(`evidence.py`), never overwritten; the reading keeps the hash and path.

### `property_list`

Input: `book` (optional; one approved book), `include_closed` (default false). Scope `property:read`.
Output per account: `id`, `name`, `kind` (`real_estate` | `vehicle` | `gold` | `other`), `book`, `closed`, `cost` (the
balance without revaluations), `value` (the balance today), `value_as_of`, `value_source` (the latest reading; "the
books" before any),
`last_valuations` (up to 5, newest first, with status), `loans` (accounts secured by it, with balances).

### `property_set_value`

Input: `account_id`, `value` (USD, at most two decimals), `source` (≤ 60 characters), `as_of` (default today),
`method` (default `estimate`), optional `low`, `high`, `url` (http/https), `evidence_text` (≤ 500,000 characters),
`evidence_screenshot_base64` (PNG, JPEG or WebP, ≤ 8 MB). Scope `property:write`.

Checks: a property account in an approved book and open; the value positive with at most two decimals, within
`low`–`high`; the day real, not in the future, not in a filed year, and one on which the account holds something.
The same account, day and source **replaces** the earlier reading (an identical one is `unchanged`). A value more
than **20%** from the value in force on that day is stored as `pending` with a **question** (kind `property_value`,
origin `property`) on Questions: *Use the new value* (`accept`) or *Keep the value in force* (`reject`); a
replaced reading withdraws its question. Result: `applied`, `waiting_for_owner` or `unchanged`, with the previous
value and the change.

Audit log: `valuation` (actor `mcp:<client>` or the owner), `valuation_answer` (the owner), and the revaluation
entries' `post` and `void`.

## Purchases

### Model (migration `0016_purchases.sql`, `purchases/`)

```
merchants           id, name (unique), payee_patterns JSON (normalised words of a card statement's payee)
purchases           id, merchant_id, order_ref, ordered_on, subtotal, tax, shipping, fees, discount, total, url,
                    books JSON (the submitting connection's books), status (open|matched|partly_matched), evidence,
                    fingerprint, revision, origin;  UNIQUE (merchant_id, order_ref)
purchase_items      id, purchase_id, position, item_ref, name, quantity, unit_price, amount, category (as given);
                    UNIQUE (purchase_id, item_ref)
purchase_payments   id, purchase_id, payment_ref, kind (charge|refund), paid_on, amount, card_last4,
                    method (card|gift_card|points|other), items JSON (item_refs it covers; NULL: the order),
                    status (unmatched|matched|asked|ambiguous|not_banked|kept), reason, bank_transaction_id,
                    entry_id, refile, matched_at;  UNIQUE (purchase_id, payment_ref)
bank_card_numbers   bank_account_id, last4, note, added_by, created_at;  PRIMARY KEY (bank_account_id, last4)
```

Evidence (the order page's text or a screenshot) is kept like property evidence (`evidence.py`).

### Tools (scope `purchases:write`)

- **`categories_list`** (`book`?): the books' income and expense categories — `id`, `name`, `path` (Parent:Child),
  `type`, `book` — for the items' categories.
- **`purchases_submit`** (`orders`: 1–50): each order has `merchant`, `order_ref`, `ordered_on`, `items` (`name`,
  `amount` = the line before tax and shipping, `quantity`, `unit_price`, `item_ref`, `category` — an id or a name /
  Parent:Child), `tax`, `shipping`, `fees` (other order-summary charges: a state retail delivery fee, a bag fee),
  `discount`, `total`, `payments` (`kind`, `amount`, `paid_on`, `card_last4`,
  `method`, `payment_ref`, `items` — the item_refs a shipment's charge or a refund covers; all optional, as the
  merchant shows them), `url`, `payee_aliases`
  (other words its card charges carry, added to the merchant's patterns), `evidence_text`,
  `evidence_screenshot_base64`. Each order is checked on its own (one that fails is `rejected` with the reason; the
  others are kept). Result per order: `stored`, `updated`, `unchanged` or `rejected`, with each payment's status.
- **`purchases_status`** (`merchant`?, `order_refs`?, `since`?): orders with their items and each payment's
  match (the card transaction) and how the charge is filed.
- **`purchases_unmatched_charges`** (`merchant`, `since`?, `until`?): the merchant's card charges and refunds in the
  approved books that no payment explains — so the agent fetches exactly those orders.
- **`cards_list`** (`book`?): the connected cards and bank accounts of the approved books — institution, name, the
  account in the books, the last digits the feed reports and the other numbers the owner added (no balances). An agent
  that sees a card number not listed tells the owner to add it rather than guessing.

**Fees are not items.** An item named like an order-level fee (retail delivery, delivery, regulatory, bag,
environmental, recycling or disposal fee; a bottle deposit) is moved to the order's `fees`, unless it is the order's
only item, so it is spread over the goods like tax and shipping instead of filed on its own.

**Checks:** items + tax + shipping + fees − discount = total, to the cent; charges ≤ total; refunds ≤ charges; days real
and not in the future; card digits four; a payment's items in the order; an http(s) link.

**De-duplication:** an order is keyed by `(merchant, order_ref)`, items by `item_ref` (else position), payments by
`payment_ref` (else kind, day and amount). The same order again is `unchanged` (a fingerprint of what was sent);
a changed order is `updated`: its items are replaced, and a charge FinSoft filed from it is filed again (its entry
voided, the feed files it from the new items) unless the owner edited that entry.

### Matching (`purchases/matching.py`)

A payment matches a bank feed transaction when: the transaction's payee or description contains one of the
merchant's patterns (its name, normalised, and the aliases given); the amount is the same to the cent (a charge
left the account, a refund came in); the payment's card digits fit the account (when given — see *Card numbers*); the transaction is
dated from 2 days before to 10 days after the payment; its account belongs to one of the books the submitting
connection may use; and it is the only fit (with several, the closest day wins only if no other is as close —
else the payment is `ambiguous` and the transactions stay ordinary questions). An order sent without payments (the
merchant showed none) expects one card charge of its total (`payment_ref` `expected:total`, from the order day to 30
days after); payments sent later replace it unless it has matched. The agent only reports what the merchant shows;
matching is FinSoft's, whenever the charge arrives. A payment whose card digits are a connected card of a book the submitting connection is
not approved for (a company card used for an order sent to the personal book) is `elsewhere`: it is that book's
charge, not matched or waited for here (the order shows *Paid with a card from another book*); sent again by a
connection approved for that book, it matches there. Gift card and points payments have no
bank side (`not_banked`).

**Card numbers.** A merchant shows the number a card was charged with, which is not always the last digits the bank
feed reports: a virtual card, a reissued or replacement card, an authorised user's card. The owner adds such numbers to
the account on Sources (*Add another card number*; `PUT /api/v1/banks/accounts/{id}/card-numbers`, owner role; table
`bank_card_numbers`). A payment's digits fit an account when they are its own last digits or one of its other numbers,
or when they are no connected account's number at all (an unknown number does not rule a charge out; the merchant,
amount and day must still single one out). Digits of another connected account rule the account out. Adding a number
runs matching again for the open payments (re-filing what a rule filed, asking about what the owner filed, an
`ambiguous` payment it now singles out included). `cards_list` shows agents the cards and their numbers.

**Filing.** The payment's amount is spread over its items in proportion to their amounts (to the cent; the
rounding remainder to the largest), which spreads tax, shipping, fees and discount the same way. Items are grouped by
category, **resolved in the paying owner's books** (an id, else the name or Parent:Child path, unique) — so an id
from another book is re-resolved by name. Every matched charge is posted as a split: one line per category with
the item names as its memo; the entry's payee is the merchant and its memo "Merchant order N".

**Order first.** The bank feed asks for a purchase before its rules (`BankFeed._take`): a match with every category
known is posted (origin `feed:plaid`); with a category unknown — or above the owner's "always ask above" amount —
it becomes the usual bank question with the split suggested (payment `asked`; `matched` once answered).

**Charge first.** Submitting runs `charge_first`, then the feed classifies:

| The charge is… | What happens |
|---|---|
| new, waiting or asked | the feed files it now (it finds the order); an open question is answered by it |
| filed by a rule or learned payee (origin `feed:plaid`, not edited) | re-filed: its entry voided, filed from the order |
| filed by the owner (an answer, a register edit, an imported or manual entry) | a question (*purchase_refile*): *File it by the order's items* or *Keep my filing* |
| before the account's feed start, in a filed year, ignored, or a transfer | not changed (`kept`, with the reason) |

**Refunds** match inflows the same way and are filed against the categories of the items they name (else the
order's). **Charges only in the books.** When the bank feed has no transaction for a payment (a charge from before a card's
feed start, imported from an earlier program, or entered by hand), it matches a posted entry in the books instead: on an
account of the allowed books, with no bank feed transaction, from the merchant (payee or memo), the same amount, in the
day window, a plain charge (one account line, the rest categories), not linked to another payment, the only fit.
Filed as for a feed charge — linked when already filed as its items, re-filed when filed only to catch-alls, else
asked — except that re-filing replaces the entry (voided) with one on the same account, day and amount split by the
items (origin `purchases`); filed years are never changed.

### Owner rule

Categories that come with a matched purchase are filed without asking: the order is the evidence, the amount
matches the bank to the cent, and the owner approved the client. Unknown categories, several fitting charges,
charges above the owner's review amount, and anything the owner filed themselves are asked. A charge the owner filed exactly
as its items would file it (the same categories and amounts) is linked to the order without asking, and an open
question whose charge has come to match is closed. A charge filed only to **catch-all** categories (set behind the scenes,
`PUT /api/v1/ledger/accounts/{id}/catch-all`; not shown on Categories; e.g. Misc: where spending lands when nobody chose a category; `accounts.catch_all`, migration 0020)
is re-filed by its order's items without asking, whoever filed it (a rule, a question, an import), outside filed years;
an open question about one is answered that way when the category is marked. The question shows the order's items with their categories by
name, its tax, shipping, fees and discount, how filing by its items comes out (tax, shipping, fees and discounts spread over the
items by their amounts) and how the charge is filed now. An agent sends tax, shipping and discount for the whole order
as the merchant shows them; it need not split them by item.

## Accounting

Service `accounting/service.py` (`AccountingService`), questions `feeds/questions.py` (`QuestionsService`, shared with the
Questions page), statements `books/statements.py`; tools `mcp/accounting_tools.py`. Every call is scoped to the
connection's books: an account or entry of another book is "not found", and lines of other books in an entry that
spans books show as "(another book)".

**Reading** (`books:read`). `accounts_list`: every account and category with its id, type and subtype, statement line,
active flag, owner and balance on a day (book value; debit positive, credit negative; income and expense also for the
fiscal year to that day). `entries_find`: entries by account, dates, words (payee, memo, note, number, hash, line
memos), exact amount (either sign) and origin (`seed:*` for a prefix), newest first, with all lines. `entry_get`: one
entry with its lots disposed of and created, the bank transaction behind it, the question that posted it and its audit
history. Statements: profit and loss, balance sheet, **trial balance** (new: every account as a debit or credit —
income and expense for the fiscal year to the day, earlier years' net income as one line — with exact amounts and a
balanced flag; also `GET /api/v1/books/<book>/statements/trial-balance?date=`), capital gains. `questions_list`,
`reconciliation_status`, `periods_list` (fiscal year start, basis, closed through) and `changes_list` (the audit log
for the books' entries, accounts and owners).

**Entries** (`entries:write`). Entries are US dollars; coins and securities move only through the feeds.
- `entry_post`: a balanced entry (2–50 lines; signed amounts, exact decimals; each owner's lines sum to zero), origin
  `manual`, kind journal (or adjustment, payment, deposit, transfer). Refused: an unbalanced entry, an account of
  another book, a self-custody wallet, an account closed before the day, a future day, a closed period, and two
  companies in one entry (separate books). `dry_run` returns the entry and each account's balance on the day after it.
  A `reference` makes it idempotent (same reference and content: `unchanged`; other content: refused). A line on a
  bank-fed account returns a warning: the bank feed will take the entry as its record of a transaction of the same
  amount within a few days.
- `entry_void`: marks an entry void (kept) with a reason; lots it relieved are given back and lots it created
  removed — refused when those lots were used later. A `replacement` is posted in the same step (and takes over the
  voided entry's questions). An entry that records a bank transaction can only be replaced, moving the same amount on
  the bank account; the bank transaction then points at the replacement. Refused: closed years, entries of the crypto,
  exchange or brokerage feeds and of submitted purchases (they are changed by moving their category line, answering,
  or re-identifying lots), entries that also record another book's side.
- `entry_move_line`: one line to another account or category of the same owner (amount, day and other lines stay);
  not the bank's side of a bank transaction, coin or security lines, a realized gain worked out from lots, or closed
  years. `entry_describe`: payee and memo (filed years too). `entry_relot`: the lot expander's re-identification.
- `lot_set_cost`: give lots recorded with unknown cost the cost a record shows (never an estimate), with the evidence.
  Each cost goes on its lot (cost and original cost) and, in US dollars, on the lot's account against Opening balance
  (or another equity account of the same owner), so the account's book value keeps matching its lots: one `adjustment`
  entry per owner and day, dated the day the lot came in or, in a closed year, the first open day; each lot's change is
  in the audit log as `lot_cost`. Refused: lots that already have a cost, lots used since they came in (their disposals
  were recorded with unknown basis), lots of other books. Such an entry is not voided here (its lots keep the cost).

**Chart of accounts** (`accounts:write`). `account_create` with a kind: income or expense category, bank, cash,
receivable, other current asset, fixed asset, investment, property, vehicle, gold, clearing, credit card, loan, payable, owner
contributions, owner distributions, other equity; optional parent (a top-level account of the same kind: one level of
sub-accounts, e.g. accumulated depreciation under its equipment), statement line and number; a book of several owners
names the owner. `account_update`: rename, active/inactive (accounts), statement line, parent. Crypto wallets and
connected bank accounts are added in FinSoft.

**Reconciliation** (`reconcile:write`). Lines are marked reconciled (`lines.cleared = 'R'`; `c` stays "cleared by the
bank feed"). `account_reconcile` takes the statement's ending balance (signed as in the books: a card's amount owed is
negative) and the lines it shows (default every open line through the statement day); with those reconciled before they
must equal it to the cent, else nothing is marked and the difference is returned. Each reconciliation is in the audit
log (`reconcile`, with its line ids).

**Periods** (`periods:write`). `period_close` closes a book's owners through a fiscal year end that has passed, later
than the current close, with no open question dated in it (`periods.closed_through`; audit `period_close`).
Reopening is the owner's.

## Invoices and bills

Model: migration `0024_documents.sql` (`documents`, `document_lines`, `document_payments`); service
`documents/service.py` (`DocumentsService`); tools `mcp/document_tools.py`; page `frontend/src/documents/`.

An **invoice** is what an owner billed someone (money it is owed); a **bill** is what it was billed (money it owes). A
document has a number (unique per owner and kind among documents not void), a counterparty, issue and due dates, and
lines — each with a description, a positive amount (exact decimals kept) and the account it is filed to when paid: an
invoice's income category, a bill's expense category, or a liability or asset the payment settles (for example a
liability that held what was received before the bill). Self-custody wallets are refused.

**Cash basis.** Recording a document posts nothing: no balance, statement or tax figure changes. Its payment is an
entry on the day the money moves: `document_pay` posts it through `AccountingService.post_entry` (same checks: closed
periods, inactive accounts, balanced, the audit log) with the money account — a bank, card, cash or clearing account
of the owner — on one side and the document's lines on the other (kind `deposit` for an invoice, `payment` for a bill;
reference `document:<id>:<n>`). The payment record is written in the entry's own transaction. Paying less than what
is owed pays each line in proportion to what it still owes, to the cent, the last line taking the rounding; paying the
balance pays each line exactly what it still owes. `document_link_payment` marks an entry already in the books (one the
bank feed or a question filed) as a payment without changing it. A document is paid when its payments' **posted**
entries add up to its total: voiding a payment's entry (`entry_void`) reopens it. `document_void` voids a document
recorded by mistake, only while no payment entry is posted; its number can then be used again. Accrual-basis owners
are refused for now (their documents would post receivables and payables when issued).

**Paid through the bank feed** (`documents/matching.py`). Before its rules, the bank feed looks for an open document of
the account's owner that the transaction pays: money out for a bill, in for an invoice, exactly what the document still
owes, dated from a week before it was issued to a year after. When the bank's wording names the document — its number
(letters and digits compared, so `INV-2026-001` matches `INV 2026 001`) or every word of its counterparty
(legal endings aside), or the payee the wording resolved to is the counterparty — the feed records the payment without
asking: the money account on one side, the document's lines on the other (split as `document_pay` splits them), the
counterparty as payee, the bank's wording kept, and the document's payment record, in one transaction. When only the
amount fits, the question offers the document first ("Pays bill …", answer `document` with its `document_id`). A part
payment, another amount or a paid document is never matched. A question asked before the document was recorded is
settled at the next classification.

**Between companies.** Each company records its own side: one company's invoice is the other's bill, each in its own
book, and each payment is recorded in each book (`separate_books`).

Statuses: `open`, `partly_paid`, `paid` (worked out from payments), `void`; `overdue` past the due date while owed. The
audit log has `document_issue`, `document_payment`, `document_void` under the caller, and the payment entry's `post`.

## Payees

Model and rules: [payees.md](payees.md). Service `payees/service.py` (`PayeesService`); tools `mcp/payee_tools.py`.

A payee is who was paid or paid, named one way; aliases say which bank wording (`text`: normalised words it contains)
or Plaid merchant (`merchant`) means it, and an alias's memo what that wording says was bought. The registry is shared
by every book, so a caller sees and changes only payees used in its books, or not used in any yet. `entry_post` and
`entry_describe` take a payee by name: an existing one (case ignored) is used in its own spelling, a new name becomes a
new payee (`entry_post`'s preview warns). `payees_unresolved` groups the wording of bank transactions still asked about,
or posted without a payee, with a suggested name — for naming with the owner's approval, by `payee_alias_add` to an
existing payee or `payee_create` then `payee_alias_add`. `payee_merge` moves aliases, entries, filing rules and
purchases to the other payee. The audit log has `payee_create`, `payee_alias_add`, `payee_alias_memo`,
`payee_alias_remove`, `payee_rename`, `payee_merge` and `payee_assign` under the caller.

## Web app

- **Apps** (`/apps`, in the top bar): how to connect an agent, approved clients with their books and permissions, last
  use; Change (books and permissions); Revoke; personal tokens (shown once).
- **Approval page** (`/connect/<request>`): sign in, choose books and permissions (requested ones ticked), Approve
  or Deny. Only an `owner` can approve.
- **Purchases** (`/b/<book>/purchases`, in the top bar): orders with items, given categories, payments, the card
  transaction each matched and how it is filed (built). Merchants' payee patterns grow through `payee_aliases`;
  there is no editor yet.
- **Invoices** and **Bills** (`/b/<book>/invoices`, `/b/<book>/bills`, in the top bar): not paid (with what is owed
  and overdue), paid and void; a document opens to its lines (where each is filed when paid, what is paid) and its
  payments' entries. Recording and paying are done through MCP.
- **Register:** an entry made from a purchase has the merchant as payee, "Merchant order N" as memo and the item
  names on its category lines.
- **Account page (property):** the header's value can be clicked to record a value; revaluation entries are in the
  register (built).

## Delivery

| Step | Work | Done when |
|---|---|---|
| 1 | MCP transport and OAuth: metadata, registration, approval page, tokens, Apps page, `whoami` (`tests/test_mcp.py`) | Claude Code connects, the owner approves it, and a revoked client is refused |
| 2 | Property: valuations table, valuer, `property_list`, `property_set_value`, snapshot, owner confirmation (`tests/test_property.py`, `tests/test_mcp.py`) | A value set through MCP shows on the account, net worth and history from its day |
| 3 | Purchases: tables, `categories_list`, `purchases_submit`, `purchases_status`, `purchases_unmatched_charges`, matching both ways, Purchases page (`tests/test_purchases.py`, `tests/test_mcp.py`) | Synthetic cases below pass, and a real order matches its card charge |
| 4 | Accounting: `AccountingService`, `QuestionsService`, trial balance, the accounting tools and scopes (`tests/test_accounting.py`) | An agent keeps a company's books through MCP alone: posts, voids with replacements, reconciles, closes a year |
| 5 | Invoices and bills: documents, `documents_list`, `document_issue`, `document_pay`, `document_link_payment`, `document_void`, Invoices and Bills pages (`tests/test_documents.py`, `e2e/documents.spec.ts` with `scripts/documents_test_server.py`) | A cash-basis company records an invoice that changes no figure until its payment files the income on the day paid |
| 6 | Payees: `payees_list`, `payees_unresolved`, `payee_create`, `payee_rename`, `payee_merge`, `payee_alias_add`, `payee_alias_remove`; payees by name in `entry_post` and `entry_describe` (`tests/test_payee_service.py`) | An agent names the bank wording no payee is known for, with the owner's approval, and later charges file under it |

Tests: the OAuth flow (PKCE, wrong verifier, expired code, refresh rotation and reuse, revoked grant, scope and
book denial) through the SDK's client; property (closed account, future date, >20% change, idempotent resubmit);
purchases — purchase first, charge first (waiting, asked, rule-posted, owner-posted, closed year), multiple
shipments, refund, gift card part, ambiguous charges, wrong card digits, category from another book, resubmission
with changes, totals that do not add up.
