# FinSoft architecture

FinSoft is multi-book financial software for a household and its companies: one double-entry
general ledger of record for every entity, kept current by connected feeds and manual entry, and
shown as books — simple income/expense views for personal books, full accounting (chart of
accounts, journal entries, financial statements) for company books. It is server software: the same
build runs on a personal computer, a remote server or in a container.

This document is the design; [Status](#status) says what is built.

## Principles

1. **The ledger database is the record.** Entries are added and never re-derived from anything else.
   Corrections are new entries (reversals, adjustments) with an audit trail. There is no
   outside system of record.
2. **Double entry.** Every transaction is a journal entry whose lines balance; personal and company
   books use the same ledger, only the views differ.
3. **Feeds are inputs, not records.** A connection fetches data into staging; FinSoft classifies it and
   posts entries. What a feed delivered is kept as evidence; each feed keeps a cursor, and an external
   id is never posted twice.
4. **Nothing reaches the ledger without a rule or an answer.** Certain classifications post
   automatically; anything else becomes a question and is posted only when the user answers.
5. **Generic software, private data.** Code holds no one's names, accounts or decisions; entities,
   books, charts of accounts, rules and connections are data in the database, editable in the app.
6. **Exact amounts.** Decimal strings end to end. Unknown cost basis stays unknown, never zero.
7. **Tax lots are facts.** Each disposal records which lots it relieved, chosen by an IRS-compliant
   method at the time of the sale; results are not recomputed later.
8. **Server-ready.** Environment configuration, one data directory, pluggable secret storage,
   authenticated users, no paths into anyone's home folder.

## Domain

| Concept | What it is |
|---|---|
| **Entity** | A taxpayer or business: an individual (household), S-corp, company, retirement plan; tax status, fiscal year, accounting basis (cash or accrual). |
| **Book** | A view combining entities (a household and its retirement plan; each company). |
| **Ledger account** | An account in an entity's chart of accounts, of type asset, liability, equity, income or expense, with parents and numbers. *Financial accounts* — bank, card, cash, loan, brokerage, retirement, crypto wallet, exchange, property — are balance-sheet ledger accounts with institution details and an optional connection. Personal books call income and expense accounts *categories*. |
| **Asset** | USD, a security, a coin or token (chain and contract), a property. |
| **Journal entry** | A transaction: date, payee, memo, the source's own wording (description), origin (feed and external id, question answer, manual entry, recurring rule, import), status. Its **lines** post USD amounts to ledger accounts and balance for each entity in the entry (debits = credits); a line on an asset-holding account also carries the asset and quantity. A transfer is an entry with two financial-account lines; a movement between entities is linked entries (or one entry balancing per entity). |
| **Payee** | Who was paid or paid, named one way (the company that bills the charge), with the bank wording and Plaid merchants that mean it (aliases); shared by all books ([payees](payees.md)). Customers and vendors on invoices and bills; known outside addresses for crypto. |
| **Document** | An invoice or bill of a cash-basis entity: lines filed when paid ([mcp](mcp.md#invoices-and-bills)). |
| **Dimension** | Optional tags on lines (class, location, project) as QuickBooks uses them. |
| **Lot / relief** | A lot is an acquisition line (account, asset, date, quantity, cost or unknown). A relief records how much of which lot a disposal line used, its proceeds, cost, term and the method that chose it. |
| **Price** | (asset, time, price, source); valuations use the latest at or before the time asked. |
| **Connection** | An outside service: *institution accounts* (Plaid for banks and cards) or *public data* (blockchain history, prices); credentials in the secret store, a schedule, per-account cursors. One assistant service, OpenAI, suggests payees and categories for bank questions; it never posts ([payees](payees.md#ai-suggestions-openai)). |
| **Rule** | A classification rule per book (e.g. an individual's wallet → a company wallet is a capital contribution; payments to a known gambling site are gambling). |
| **Question** | A staged movement FinSoft could not classify, waiting for the user. |
| **Period** | Accounting periods per entity; closed periods (e.g. filed tax years) are locked — changes go in as adjusting entries in an open period. |
| **Audit log** | Who changed what and when: postings, answers, edits, rule and setting changes, lot choices, period closes. |

## Accounting model

- **Personal and company views of one ledger.** Personal books show accounts, categories, transfers
  and net worth; company books add the chart of accounts, journal entries, trial balance, profit and
  loss, balance sheet and, later, receivables and payables. A user can always see the journal lines
  behind any view.
- **Basis.** Each entity reports on a cash or accrual basis. Accrual items (invoices, bills, accruals,
  depreciation) are journal entries against receivable, payable and other balance-sheet accounts.
  Invoices and bills are documents ([mcp](mcp.md#invoices-and-bills)): for a cash-basis entity a document
  posts nothing until its payment, which files the income or expense on the day paid.
- **Between entities.** Owner → company: the company credits owner contributions (equity) and the
  individual records a transfer with the company (equity, never an expense); the company itself is in the
  individual's net worth at its own book's net worth ([books](books.md)), so it is not also held at cost.
  Company → owner: distribution, a transfer the other way (never income).
  Company ↔ company: due-to / due-from accounts (e.g. one company paying another's costs and billing
  it). Every such movement is one entry per entity, linked.
- **Crypto.** A sale or swap posts proceeds, relieves lots (cost) and the difference to realized
  gain/loss (short or long term); a network fee is a disposal of the fee coin plus a fee expense; a
  gambling deposit is a disposal plus a gambling expense; staking rewards are income at value.
- **Opening balances.** Imported or newly added accounts open with an entry against an *opening balance*
  equity account; nothing is invented to make balances agree — a difference is a question.
- **Manual journal entries** for adjustments, accruals and depreciation; **reconciliation** marks lines
  cleared and reconciled against statements.
- **Year end.** Income and expense close to retained earnings (company) or net worth (personal) per
  fiscal year; filed years are locked periods.

## Data flow

```
 schedule ──► connection fetch (cursor) ──► staging: raw records ──► normalize ──► candidate entries
                                                                                        │
                                                       rules: certain? ── yes ──► post (entry, lines, lots, reliefs)
                                                                  │
                                                                  no ──► question ──► user answer ──► post
 prices schedule ──► price feeds ──► prices (asset, time)           manual entry / journal entry ──► post
```

- **History** (every 6 hours): fetch since each account's cursor (block height, transaction id, Plaid
  sync cursor); store raw records; advance the cursor only after staging commits.
- **Prices** (hourly): the current price of every held or watched asset for that hour; a day's last
  price is its close. Missing hours are not invented.
- **Classification** (crypto now; cards and banks next):
  - Automatic: transfers between the user's own accounts (incl. bridges); movements between entities
    per the book's rules; simple swaps (one asset out, one in, same transaction) as a sale and a purchase
    at fair value; 1:1 wrapping; network fees; staking rewards; spam and dust (ignored, listed). Cards and
    banks: the wording resolved to a payee; payments of open bills and invoices; the feed's category mapped to
    the book's categories; transfers whose other side is a known account.
  - Questions: outflow to an unknown address — *a new account of mine* (its full history is then fetched
    and goes through the same flow) or *a payment/purchase* with a category (gambling, an expense, a gift,
    a payment to a person); inflow from an unknown address — *a new account of mine*, *income* (airdrop,
    payment received, reward) or *a gift or refund*; anything complex (LP tokens, lending, multi-step
    contracts). Every unknown counterparty is asked, whatever the amount; nothing is in balances or taxes
    until answered; the sidebar shows open questions. A bank question may carry an AI suggestion of payee and
    category; only the answer files it.

## Crypto lots and IRS rules

- Lots per account (wallet by wallet, exchange account by exchange account); no pooling across
  accounts (required from January 1, 2025).
- **Self-custody:** units are identified in FinSoft's records no later than the time of sale. Default:
  a *standing rule* — lowest gain (highest cost first) — recorded with its effective date. Each sale's
  lots are shown behind an expander and can be changed; FinSoft records when, and flags a change made
  after the sale (it may not be adequate identification).
- **At a broker (exchange):** identification must be given to the broker by the time of sale; otherwise
  first-in-first-out within that account. FinSoft applies FIFO there unless the user records that an
  identification or standing order was given to the broker.
- To be confirmed with the tax preparer before the first return prepared from FinSoft.

## QuickBooks (company books)

A company's QuickBooks books can move into FinSoft through a one-time import ([imports](imports.md)); nothing
depends on QuickBooks afterwards.

- What QuickBooks has: a chart of accounts with equity and retained earnings, journal entries (including manual adjusting entries), accrual items (invoices, bills, receivables,
  payables), customers and vendors, classes/locations, closed periods. FinSoft's ledger models each of
  these (above), so the import maps rather than flattens.
- Import: chart of accounts (mapped to FinSoft account types), the general journal (every entry with its
  lines, dates, memos, counterparties, classes), customers and vendors, open receivables and payables,
  closed periods. Source: QuickBooks' general ledger / journal export or its API, read once.
- Overlap: entries QuickBooks has for crypto (e.g. a token sale) are matched to FinSoft's crypto entries;
  FinSoft's crypto records stay the record and QuickBooks' versions are not imported twice.
- Checks: trial balance per closed period equals QuickBooks', apart from listed crypto differences;
  open receivables and payables equal QuickBooks' aging.

## Server

| Concern | Design |
|---|---|
| Processes | One codebase: the **API** (FastAPI, also serves the web app) and the **worker** (scheduler, feeds, classification, posting), run together or separately. |
| Database | SQLite (WAL) in the data directory now; all SQL behind a repository layer so PostgreSQL can replace it. Versioned migrations at start; online backups to dated files. |
| Configuration | Environment: `FINSOFT_DATA_DIR`, `FINSOFT_BASE_URL`, `FINSOFT_SECRETS` (backend), listen address and port. |
| Secrets | `SecretStore` interface: macOS Keychain on a Mac; an encrypted file (key from the environment or a mounted secret) in a container; a vault later. Only key fragments reach the browser. |
| Users | Login (hashed passwords), HTTP-only session cookie, CSRF protection; roles later (owner, viewer, accountant). |
| Network | Loopback by default; on a server behind a TLS reverse proxy. Outbound only to configured connections (and OpenAI while AI suggestions are on) through a fixed-host allowlist. |
| Packaging | Dockerfile (Python runtime + built web app), a data volume, health endpoint, logs to stdout. |

## Modules (target)

```
backend/finsoft/
  ledger/      schema, migrations, repository, posting (entries, lines, transfers), lots and reliefs, periods
  accounting/  chart of accounts, journal entries, reconciliation, statements (trial balance, P&L, balance sheet)
  books/       entities, books, categories view, account groups, valuation, snapshots, reports (read side)
  feeds/       connections, scheduler, cursors, staging; chains/, plaid/, prices/
  classify/    rules, candidates, questions
  imports/     one-time imports (QuickBooks)
  security/    users, sessions, secret stores
  mcp/         MCP server for agents: OAuth approval, tools (docs/mcp.md)
  property/    property values (valuations)
  purchases/   itemised purchases, matching payments to charges
  payees/      payee registry: resolving bank wording, aliases, rename and merge
  documents/   invoices and bills, matching their payments in the bank feed
  suggest/     AI suggestions (OpenAI) of payees and categories for bank questions
  setup/       first books of a new installation
  api/         HTTP transport, one router per area
frontend/src/  books, home, snapshot, register, categories, sources, inbox, journal, statements, settings
```

HTTP → services → repositories; providers never write the ledger (they stage; classification posts).

## Status

Built:

- **Ledger**: double-entry ledger of record, lots and reliefs, periods, audit log (`ledger/`); books, snapshots,
  registers, categories, Home and reports read it (`books/`).
- **Set-up**: `finsoft setup` and the first-run screens create the first books ([setup](setup.md)).
- **Server**: configuration from the environment, secret stores, sign-in, separate worker, migrations, backups,
  container ([deployment](deployment.md)).
- **Feeds** ([feeds](feeds.md)): blockchain history and prices; banks, cards, loans, brokerages and exchanges through
  Plaid; Kraken directly; rules, questions, lots by IRS rules.
- **Company accounting** ([mcp](mcp.md#accounting)): statements in the app; journal entries, reconciliation, period
  close, chart of accounts, invoices and bills through the MCP server.
- **Payees** ([payees](payees.md)), itemised purchases, property values, optional AI suggestions.
- **QuickBooks import**, one time per company ([imports](imports.md)).

Not yet: roles enforced per route (every user sees every book); in-app screens for journal entries, reconciliation and
the chart of accounts; documents for accrual-basis books; Plaid webhooks; decoders for Cosmos, Cardano, Algorand,
THORChain, Tezos and Hyperliquid; PostgreSQL; a vault secret store.
