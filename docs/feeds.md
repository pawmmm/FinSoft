# Feeds: automatic import

New activity reaches the ledger only through a rule or an answer, and nothing is posted twice.

## Schedule

The worker (inside `serve`, or `finsoft worker`) runs `feeds/scheduler.py`:

| Task | When | What it does |
|---|---|---|
| Change check | daily at 5 AM | `feeds/signals.py`: one cheap look at every due wallet; only wallets that moved get a light `routine` sync. Wallet tiers (Sources → Wallet syncing; setting `sync_tiers`): Automatic (daily when the wallet moved in the last year, else weekly), Daily, Weekly (low activity), Off |
| Full round | weekly at 5 AM | every wallet not switched off syncs (catches what checks cannot see) |
| Banks and cards | daily at 5 AM | `feeds/plaid/feed.py`: Plaid `/transactions/sync` for every connected bank and card institution, `/liabilities/get` for every lender, `/investments/holdings/get` and `/investments/transactions/get` for every brokerage and exchange, then classification (below) |
| Exchanges | daily at 5 AM | `feeds/kraken/feed.py`: Kraken connected directly (read-only API key): `Balance` and `Ledgers`, then classification (below) |
| Prices | every 4 hours | `feeds/prices.py`: DefiLlama prices for the crypto assets held; fills missing daily closes (up to 30 days). Securities at a connected brokerage get the broker's price at each bank sync |
| Feed | after something that can give it work, at most once a minute | `feeds/engine.py`: classifies what syncs added. It runs at start, when a sync job is over, after any task above, and after a change made through the app or an agent. Nothing happens in between |

5 AM is the server's local time. Sources (`/b/<book>/sources`) shows one book: its institution accounts (banks and
cards, mortgages and loans, brokerages and exchanges — an institution appears in each book that has one of its
accounts; accounts not yet mapped or ignored appear in the book the institution was connected from), the public
data services its wallets use (and the price feeds of the coins it holds), and its wallets' syncing. When one
sign-in is connected from two books, an account mapped to another book's account through the other connection is
counted as "in another book", not listed (even where it is ignored).

**Adding a wallet** (Sources → Wallet syncing → Add wallet; `POST /api/v1/feeds/wallets` with `book`, `entity_id`,
`name`, `address`, `networks`): a self-custody wallet of one of the book's owners, by its public address, on the chains
FinSoft syncs by address (`feeds/history.py`: the sync store's EVM chains, Solana, Bitcoin, Litecoin, Bitcoin Cash,
Dash, Zcash transparent addresses, DigiByte). One address per kind of chain: an EVM address can be synced on several EVM chains at once. The
address is checked as the sync store would, and refused when another account already has it. FinSoft creates the
account (self custody, so lots follow the lowest-gain rule), records the address, logs it under the user and starts a
full-history sync per chain; the account has no feed start, so its whole history is classified like any wallet's —
nothing is posted by adding it. A chain whose sync could not start is reported with why (the account is kept).

Last runs are kept in the ledger setting `feed_schedule`; `GET /api/v1/feeds/status` shows them, and
`POST /api/v1/feeds/run?check=true` runs a change check and the feed now. `serve --no-sync` runs none of this.

## Change checks

Per chain, batched, before any sync:

| Chain | Signal | Requests per round |
|---|---|---|
| EVM (Infura or the chain's public RPC) | native balance of every address in one Multicall3 `getEthBalance` call (else batches of `eth_getBalance`), plus one `eth_getLogs` per 50 addresses for token/NFT transfers *to* them since the last checked block | 2 + ⌈n/50⌉ per chain |
| Solana | newest signature of every address (batches of 5) | ⌈n/5⌉ |
| Bitcoin, DigiByte, Litecoin (Esplora) | confirmed and pending transaction counts per address | n |
| Others (Bitcoin Cash, Dash, Zcash; Litecoin keys; Cosmos, Cardano, Algorand, THORChain, Tezos, Hyperliquid; xpub wallets) | none yet | sync once a day |

A wallet syncs when its signal changed, when it was never checked (unless it finished a sync within the
last day — then the check is its baseline), or when it has no cheap check and a day has passed. A change is
*pending* until a sync that began after it has completed: a wallet whose sync failed, or that moved during an
open sync, is tried again every round, whatever its tier (except Off).

**Stopped jobs.** Each wallet has one open job. A routine sync that stopped by itself (request budget, provider busy or
behind, restart) is resumed at the next round, with a ceiling of 1,000 requests; one held because its saved block changed
is cancelled and queued again; one the owner paused stays paused. A search or proof that stopped (`discover_tokens`,
`verify`, …) never keeps a wallet from its routine sync: it is set aside (job status `held`, its cursor kept). A log
discovery goes on as soon as that sync is over (`ChangeCheck.continue_tokens`, run when a finished sync wakes the
schedule), not at a later round. The first discovery of a group begins at the newest block of its chain pinned before the
feed's start (the feed books nothing older; an account read from its beginning gets its whole history), and an automatic
search still in older blocks is started again from there. A pinned EVM block the provider answers `null` for is not a changed block (a gateway node
can lag behind the finalized height): it is asked again, then the job is held as `provider_busy` with its checkpoints
kept. Only a block with another hash is a `reorg`; an EVM job rechecks its block before and after each page, so it can
be resumed. A log query the RPC service cannot complete is read in smaller windows, which widen again afterwards.
Transactions still in the mempool are left out of an index read. Cosmos Hub's archive accepts searches of at most 10,000
blocks, so its history is searched window by window.

A source belongs to the account that records its address. It goes by its label only when it is a key (xpub) or the
account records no address of that chain family, so an address taken off an account stays off.

Not seen by checks: ERC-1155 tokens received, and transfers by a wallet whose gas someone else paid —
the weekly full round catches them.

Chains without a free address index (Base: Blockscout charges for it, Routescan does not cover it) cannot
show a wallet's receipts to a routine sync. Their token history comes from logs instead: a `discover_tokens`
job (ERC-20/721 Transfer and ERC-1155 events by `eth_getLogs` on Infura, one group of wallets that share a
credential and start block, about four requests per 10,000 blocks). Once a wallet belongs to such a group, a
round that syncs it also continues the group's log discovery from its last checkpoint — or resumes a backfill
its request budget paused. While the wallet's routine sync holds it, the discovery waits (`tokens_due` in its stored
check) and goes on when that sync is over. Native coin received on such a chain emits no event; balance checks cover it.
Such chains are marked `log_discovery` in the sync store's networks (Base). Every wallet on one belongs to a
discovery group: a wallet (not switched off) that is in none gets a group of its own at the next change check, going
forward only — from the block after the one the chain's check had reached before that round, where that round's log
scan began (`JobInput.token_from_block`; later jobs continue from the group's checkpoint). A wallet held by another
sync starts at a later round from the same block (kept as `tokens_start:<source>` in `sync_signals`), so nothing is
skipped; the round that starts its discovery leaves its routine sync to the next round (its old check is kept). A log
discovery is not a sync of the wallet: it does not make a wallet's first check a baseline.
A group's discovery keeps every member's logs under the source it was started from; the feed reads that source for
each member wallet too (cursor `<member>@<group source>`, only transactions whose logs name one of the member's
addresses), so a receipt the group found reaches every member's account. A transaction already read from the
member's own source is not read again.

**Keyless UTXO explorers** (provider `utxo`): Bitcoin from blockstream.info, Litecoin from litecoinspace.org and DigiByte
from digiexplorer.info (Esplora; the Litecoin and DigiByte explorers are checked against their genesis block); Bitcoin
Cash from Haskoin (api.haskoin.com, `ingestion/haskoin.py`); Dash and Zcash from Blockchair without a key. A wallet can
be one address or, on Bitcoin, Litecoin and Bitcoin Cash, an account extended public key: its receive and change
addresses are derived on this computer (the key is never sent) until a full gap of unused ones. Esplora is asked one
address at a time; Haskoin 20 addresses per request. Keyless Blockchair blacklists an IP for a while after a burst
(HTTP 430): its requests share one schedule, one every 3 seconds, and a 430 holds the job as `provider_busy`, so the
next round resumes it from its saved cursor. An address a keyless explorer reads is not also synced through a paid
index (Crypto APIs, keyed Blockchair): the paid source keeps its records, which the feed still reads, but is no longer
queued. Transactions are keyed by their transaction id (not a SegWit witness hash).

A nonce search only names a wallet's outgoing transactions, so a routine sync also reads the details (transaction,
receipt, block) of those named and not stored yet (job plan `references_only`).
Routine syncs skip the proof passes (receipts and call traces of indexed transactions) and balance
snapshots; those remain available as explicit verification jobs.

**Wallet tiers** (Sources → Wallet syncing; ledger setting `sync_tiers`): *Automatic* — a wallet is
checked every round on each chain where it moved in the last year, and once a day on its other chains;
*Once a day*; *Off* — never synced (a wallet you no longer use).

**Sync lanes**: the sync store's worker runs one lane per EVM chain and one per other provider (Solana,
Bitcoin explorers, Crypto APIs, Cosmos, Cardano, Algorand, THORChain, Hyperliquid, Tezos), plus one for
wallets added later; shared rate limits (an Infura key's credits, Blockscout Pro) are reserved one slot at
a time across lanes. Within a lane the oldest job runs first, so wallets finish one after another. An idle lane sleeps until the app queues or resumes a job; it never looks on its own. A job queued by another process
(`python -m finsoft.ingestion start-history`) starts at the next wake or restart. `finsoft worker` runs apart from the app, which
cannot wake it, so there the lanes look every 2 seconds and the feed every minute. While lanes run, one connection keeps
the sync store open, so SQLite does not delete and remake its log files at every look. Infura's
pace is `FINSOFT_INFURA_CREDITS_PER_SECOND` (default 450, under the free plan's 500); a rate-limit
response halves it. Jobs interrupted by a restart
resume by themselves. The sync store runs in write-ahead-log mode so reads never block syncing.

## From sync records to transactions

Each wallet source in the sync store maps to one ledger account by its address (`account_addresses`). One EVM
address can be a different account on each chain: the source (and a counterparty) is then the account recorded for
that chain; an address still ambiguous on its chain is not guessed.
The engine keeps a cursor per source (`feed_cursors`) and reads a source only when it has no sync job
open, so a transaction's records are complete. Decoders (`feeds/chains.py`) turn a transaction's
records into the account's movements, exact to the chain's units:

- **EVM chains**: native value, gas fee (plus an L2's L1 fee), internal transfers (call traces or the
  index), ERC-20 transfers (receipt logs, else address logs, else the index), NFT transfers.
- **Solana**: native balance change net of the fee, SPL token balance changes; the counterparty when one
  other address moved the opposite amount.
- **Bitcoin family**: inputs and outputs of the wallet's addresses (Esplora, Blockchair, Haskoin and Crypto APIs
  formats); change stays in the wallet; the fee when all inputs are the wallet's.
- **Other chains** (Cosmos, Cardano, Algorand, THORChain, Tezos, Hyperliquid): not decoded yet; a dated
  transaction becomes an `undecoded` question so it is not missed.

Tokens are named by contract and mapped to ledger assets: tokens an import recorded under a symbol (whole
units, scaled by the decimals the sync store saw), tokens recorded by contract (raw units), and tokens
the owner kept or marked spam (rules of kind `token`). An unmapped token is a question.

## Outcomes (`feed_items`)

| Status | When |
|---|---|
| `covered` | the transaction hash is already in the ledger |
| `before_start` | before the account's feed start and not in the ledger, with value — kept for review, never posted |
| `posted` | posted by a rule or an answer (`entry_id`) |
| `question` | waiting for the owner (`question_id`) |
| `ignored` | no movement of the account's assets, spam only, undated evidence, or the owner chose to ignore it |
| `incomplete` | only part of the transaction is synced (e.g. its signature, not the transaction): read again when the rest arrives, under this source or (EVM) whole under another source of the same chain; never a question. One from before the feed start that moved nothing of value is then settled as `ignored` |
| `unsupported` | a chain FinSoft has no reader for yet: kept and counted on Sources → Wallet syncing; never a question |

Feed start: for accounts whose history was imported, the import's last on-chain transaction (ledger setting
`feed.start`); before it the import is the record. Accounts added from an answer have no start: their
whole history is read.

## Rules

- Between the owner's accounts (the counterparty address belongs to another account): a transfer; lots
  move with their dates and costs. Across entities the carried cost is an owner contribution (person →
  company), a distribution (company → person), or a transfer between them.
- **An owner's money and their company** (bank and crypto feeds, `ledger/store.py` `between_accounts`): on the
  person's side *Transfers with <company>*; on the company's side its contributions account (money in) or its
  distributions account (money out) — the one chosen for the company on the Rules page ("Money from and to the
  owners", `PUT /api/v1/rules/owner-equity`, ledger setting `owner_equity_accounts`, logged as `setting`), else the
  company's only open equity account of that kind, else FinSoft's own *Owner contributions — <owner>* /
  *Owner distributions — <owner>*.
- **Two companies keep separate books.** A wallet or bank account of one company is not "the owner's account"
  to another: money between them is never a transfer and books no due from / due to. Each book files its own
  side (a payment out of one, a receipt into the other: a question, or a rule the owner set), and the books
  connect only through a bill and its payment. An answer cannot name the other company's account, the choices
  do not offer it, and a rule that names it is not applied. A transaction one company's book already has is
  not "already in the ledger" for the other company's wallet.
- Inside a retirement account a disposal's gain or loss goes to *Retirement account gains and losses*, and staking
  rewards and dust to *Retirement accounts income* and fees to *Retirement account expense* (see Banks and cards,
  retirement accounts).
- Network fees: the coin spent is disposed of at market value against *Network and exchange fees*.
- A counterparty the owner answered "always" for (rules of kind `counterparty`): payment, gambling
  deposit, income or own account, as answered.
- Income-receipt rules (a wallet and coin whose receipts are income).
- **Dust**: a receipt of a known, priced asset worth less than $1 at market (ledger setting `dust_income_usd`)
  from an unknown sender is income, posted to *Dust received*. Unknown tokens are still asked about.
- Open questions are re-checked on every feed run: one a rule now settles (a later "always" answer, the
  dust rule) posts and closes by itself.
- Everything else is a question.

## Questions

`/b/<book>/questions` in the app (`/questions` opens the last book's). **Purchases** (itemised orders agents submit through MCP, [mcp](mcp.md)): before its rules, the bank feed looks for
a submitted order a transaction pays — same merchant, amount to the cent, card digits, within days — and files it
split by the order's items; a charge a rule filed earlier is re-filed when its order arrives, one the owner filed is
asked about. A card used under another number (a virtual or reissued card) gets that number on Sources (*Add another
card number* under the account), so the merchant's digits match it.

**Questions are per book**: a book shows,
and its Questions badge counts, only questions on its owners' accounts (`GET /api/v1/questions?book=` and
`/questions/count?book=`; without `book`, every book's). Kinds and answers:

| Question | Answers |
|---|---|
| Sent to an unknown address | to my own account (existing, or a new one: created, its address recorded, full-history sync started), a payment (category, payee), a gambling deposit (a sale plus a Gambling expense), ignore |
| Received from an unknown address | from my own account, income (category), ignore |
| Several assets moved | a trade (what was given up is sold at the value of what was received), ignore |
| Unknown token | spam (ignored for good), keep (symbol and decimals) |
| No price | the USD price per unit for that day, ignore |

"Always" turns the answer into a rule for that address. Every answer is in the audit log under the user.

## Lots

Disposals relieve lots wallet by wallet (`feeds/lots.py`): self-custody wallets by the standing rule,
lowest gain (highest cost per unit first); accounts at a broker first-in-first-out (IRS default unless an
identification was given to the broker). A shortfall no lot covers is recorded with unknown basis.
Holding period: long term when held more than one year.

The register shows a **Lots** expander on transactions that used lots: each lot's acquisition date,
quantity, cost, proceeds, gain and term. For transactions FinSoft posted from a feed or an answer — not at
a broker, not in a closed period — the method can be changed (FIFO, highest cost, LIFO, lowest gain, or
specific lots): the entry is voided, its lots restored, and it is posted again with the new identification
(both in the audit log). Lots of imported transactions are fixed.

## Prices

Price ids: the ledger setting `price_ids` ({asset: 'coingecko:<id>' or '<chain>:<contract>'}), else the
id an asset's earlier valuation prices came from, else a short list of major coins. Stablecoins are at
face value. A first price more than 3× from the last known price is refused and reported (a wrong id must
not become a price). Hourly prices are stored at the hour; the latest of a day serves as its close.

## Banks and cards (Plaid)

`feeds/plaid/` — `client.py` (Plaid's API), `feed.py` (sync, classification, answers), `routes.py`
(`/api/v1/banks…`). Set up on Sources → Banks and cards.

**Connecting.** Enter Plaid's client id, secret and environment (production for real institutions, sandbox
for Plaid's test bank); they go to the secret store. *Connect a bank or card* opens Plaid Link; the public
token it returns is exchanged on the server and the access token kept in the secret store
(`plaid.item.<item id>`). Each Plaid account is then mapped to one of your accounts (FinSoft suggests one
of the same kind with a similar name) or to a new account with an owner. An existing account with entries
starts after its last entry (`bank_accounts.start`); a new account takes its whole history (Plaid gives up
to 24 months). An account that is not part of these books (e.g. a company's account on the same sign-in) can be
*ignored*: its transactions are kept as received but never classified or asked about, and it is listed under
*Ignored accounts* with *Restore*. *Off* pauses an account that is part of the books. An institution that
needs signing in again shows *Sign in again* (Plaid Link update mode).
*Disconnect* removes the item at Plaid (its billing stops); what it posted stays.

**Syncing.** `/transactions/sync` from the item's cursor; added, modified and removed transactions are
staged in `bank_transactions` with the cursor in the same database transaction (a change during paging
restarts from the first cursor). Balances come from `/accounts/get` (no balance refresh is bought).

**How current the data is.** A sync (the daily one or *Sync now*) brings in what Plaid has already collected
from the institution; it does not make Plaid collect again (that is Plaid's `/transactions/refresh`, a separate
add-on billed per request, which FinSoft does not call). Plaid collects on its own schedule: its documentation
says one to four times a day, and for some institutions it is every few days. Each sync reads Plaid's item
status (`/item/get`) and keeps `bank_items.bank_updated_at` (Plaid's last successful collection) and
`bank_items.bank_failed_at` (its last failed attempt). The institution's heading shows when FinSoft last
synced; the *Data as of* column shows Plaid's collection time and the newest transaction received for the
account. It is marked for attention only when Plaid's latest attempt failed after its last success (the
heading then says so), or when nothing has been collected for 7 days. After *Sync now* a line names the institutions whose data at Plaid is
more than a day old, so an unchanged time is not mistaken for a failed sync.

**Classification**, oldest first (`bank_transactions.status`):

| Status | When |
|---|---|
| `unmapped` | the Plaid account is not mapped yet — nothing posts |
| `pending` | not posted at the institution yet; Plaid replaces it when it posts |
| `covered` | a seed or manual entry on the account has the same amount within 4 days (10 days for a transfer — a bank can show it a week after the books dated it) (each entry is used once; an entry with several lines on the account — a split — counts by their total, as the bank shows one amount). An open question or a `before_start` transaction found in the books later becomes `covered` too (its question is withdrawn) |
| `before_start` | more than 14 days before the account's start and not found in the books — kept for review, never posted (unmatched ones closer to the start are classified: the import's last download can miss charges dated just before its last entry) |
| `posted` | posted by a rule or an answer (`entry_id`) |
| `waiting` | a transfer whose other side (a connected account) has not arrived, asked after 5 days; or a loan payment the lender has not recorded yet, asked after 7 days |
| `question` | waiting for the owner (`question_id`) |
| `ignored` | the owner ignored it, or the account is switched off or ignored |
| `removed` | removed by the institution; what it posted is voided |
| `unsupported` | not in US dollars |

A transaction in which no money moved ($0) is `ignored` — never paired as a transfer or asked about. Nothing is
posted into a closed (filed) period: such a transaction is kept as `before_start` ("in a closed period"). A
transaction before its account's start is never used as the other side of a transfer.

Every transaction's wording is first resolved to a payee ([payees](payees.md#resolving-a-wording)): the company
named one way, whatever the bank's wording; the wording itself is kept as the entry's description.

Rules, in order:

- **A payment of an open bill or invoice** (`documents/matching.py`; [mcp](mcp.md#invoices-and-bills)): money out
  for a bill or in for an invoice of the account's owner, exactly what the document still owes, from a week before it
  was issued to a year after. When it is the only such document and the wording names it (its number, or its
  counterparty — every word of the name, legal endings aside, or the payee the wording resolved to), the payment is
  recorded without asking, split by the document's lines like `document_pay`, and the document is paid. Otherwise the
  question offers the document as its first answer.
- **A payee the owner answered "always" for** (rules of kind `bank_payee`, keyed by the payee (`payee:<id>`), else
  — for rules made before payees — Plaid's merchant id or the payee's words without digits): that category or
  account. The entry's payee is the one the wording resolves to; a payee name stored in an older rule is used only
  when the wording resolves to none. A rule belongs to its owner: another owner's
  charges at the same merchant (a company card at the same store) are not filed by it. A rule may cover amounts
  under a limit only (`below`; e.g. an app store's subscriptions, not its hardware): a charge or refund at or above
  it is asked, with what the history says as the suggestion. Payee rules are also set directly
  (`BankFeed.set_payee_rule`: a merchant id or payee words, a category, an optional limit; setting it again for the
  same payee and owner replaces it; logged as `rule_set`). A **split rule** (`BankFeed.set_split_rule`, MCP
  `payee_split_rule_set`) shares out a payee's every charge between spending categories by weight, in whole cents that
  add up to the charge. A part may be a category of another owner (a company paying its owner's costs, never another
  company's): the same entry holds the company's distribution to the owner and the spending in the owner's books, so
  a charge the bank changes or removes takes both sides with it. It covers charges from `at_least` up to `below`;
  others, and refunds, are asked. Its upper limit stands in for the book's "always ask above" amount. It replaces the
  owner's other rules for the payee; the Rules page lists it with its percentages, and removes it. A description made only of generic bank
  wording ("CHECK", "MOBILE DEPOSIT REF NUMBER", "ATM WITHDRAWAL") is no payee: it cannot become a rule, and a
  rule made on one before is listed as not applied.
- **Transfers between connected accounts**, at the same or different institutions: a transfer-like
  transaction (Plaid category transfer in/out or credit card payment; not an ATM withdrawal or a deposited
  check) pairs with the opposite amount on another connected account within 5 days; each side
  posts against *Transfers in transit* (across entities: contribution or distribution; never between two
  companies, whose books are separate), with
  one link id. A side the books already have stays as it is — including a side an answer already posted (a
  card payment answered as "to my card" before the card was connected is not counted again). With no other
  connected account there is nothing to wait for: it is classified at once. When both banks label the movement
  a transfer, the pair wins over what the payee's history says (the owner's own rules still win).
- **"To my own account" naming an account with its own feed**: the answer pairs with that account's side (the
  opposite amount within 10 days). A side its feed already filed another way — a deposit from the owner filed by
  the payee's history — is re-filed to the transfer (`move_line` in the audit log); a split side or one in a filed
  year is refused. With no side there yet, a same-owner answer waits on *Transfers in transit*; across owners on
  the owner's transfer account, and the other side pairs with it when it comes. Bank questions never offer a
  self-custody wallet (it holds coins, not a bank's dollars).
- **Account rules** (Rules page, `PUT /api/v1/rules/accounts`, rule kind `bank_account`): everything charged or
  refunded on one account goes to one category of its owner — automatically or as the suggestion — ahead of payee
  rules and history. Transfers and card payments are not charges: they still pair with the other side.
  On a crypto wallet the rule's category decides the direction: a spending category files what the wallet sends to
  outside addresses, an income category what it receives from them (a marketplace's fee wallet, paid from a new
  address on every order). Moves between the owner's own wallets stay transfers; the other direction is still asked.
- **The books' history**: a payee filed the same way at least twice in the last three years, at least 80%
  of the time, on bank and card accounts — to that category, or to that account for a transfer (seen from
  the same account). A transfer to an account that has its own feed is never posted from one side: it pairs
  or waits. Money the other way than the books ever filed that payee (received from someone they only ever
  paid) is asked, with the history as the suggestion. Ledger setting `bank_learn_from_history` = false makes
  history a suggestion only.
  An institution's own fee or interest (its wording resolves to the institution, [payees](payees.md#resolving-a-wording))
  is looked up by its wording first, then by the institution, and only categories count: the institution's name
  also carries the transfers made with it, and its interest or fee is never a transfer. Entries the books kept
  without a payee (imported interest and fees) count for that wording too; for any other wording they teach
  nothing, as a wording with no payee is an unknown counterparty and is always asked. An "always" answer for an
  institution's fee or interest is a rule for its wording, not for every transaction with the institution.
  The owner can edit each learned payee on the Rules page (`PUT /api/v1/rules/learned`, ledger setting
  `bank_learned_edits`, `learned_edit` in the audit log): **remove** it (never suggested; restorable), choose
  **automatic** or **suggestion** (wins over the 80% test and the switch), or file it to another **category or
  account**. Reset goes back to what the history says. Open questions are re-checked after each edit.
- **Exception for large charges** (Rules page, `PUT /api/v1/rules/review`, ledger setting `bank_review_above`): a
  charge above the owner's amount is always asked, whatever rule matched; the rule's category is the suggestion.
- **Everything else is a question** with a suggestion (history, an earlier answer for the same Plaid
  category — ledger setting `bank_category_hints` —, or a category whose name fits Plaid's category). An answer is
  remembered for Plaid's detailed category only (fuel, tolls and parking are all transportation: a fuel answer is
  no suggestion for a toll); a name fits by whole words. An open question's suggestion is worked out again each
  time the feed classifies, so it follows what was answered since. When the payee
  is unresolved or no category is suggested, and AI suggestions are on, OpenAI suggests the payee and category
  ([payees](payees.md#ai-suggestions-openai)); the question shows the suggestion and its reason, and only the answer
  files it.

Answers: the open bill or invoice the transaction pays (when one fits), a payment, income or refund to a category (existing or new), my own account (transfer), **already in my
books** (offered when entries on the account move the same amount within 45 days and are not matched yet: the
transaction is that entry, nothing new is posted; suggested first), or ignore;
a memo; or **splits** — several lines, each a category or one of the owner's accounts with an amount and a memo,
adding up to the transaction. "Always" (off by default; not offered for splits or generic wording) makes the
answer a payee rule, and open questions it settles post at once. The question shows the bank's own
description, the check number and Plaid's category. Its Payee field starts with the payee the wording resolved to
(or the suggested name of a new one) and its Memo field with that payee's memo (e.g. the product) — what is saved
unless changed; a memo emptied by the owner stays empty. Answering with a payee teaches its wording (an alias), so
the same wording is not asked about again; the posted entry keeps the bank's wording as its description.

**Loans and mortgages** (Plaid Liabilities). *Connect a mortgage or loan* opens Plaid Link for the
Liabilities product with mortgage and student-loan accounts only (Plaid Transactions has no loan accounts, so
*Connect a bank or card* reports "no compatible accounts" for a lender). The lender becomes an item with
`bank_items.product` = `liabilities` (migration `0008_bank_loans.sql`): it has no transaction feed; each sync
reads `/liabilities/get` and keeps the lender's figures (`bank_loans`: rate, next payment and due date, escrow
balance, last payment, year-to-date principal and interest, maturity) and a snapshot whenever they change
(`bank_loan_snapshots`). Its accounts map to loan accounts (a mortgage suggests an open loan secured by a
property); a new one gets an opening-balance question with the lender's balance. The lender's balance is
checked against the books like any account. Liabilities is a separate Plaid product, billed per connected
lender; it must be enabled for the Plaid account.

A payment from a connected bank account to a connected loan — the amount is the loan's last or next payment,
or Plaid's category is a mortgage or student-loan payment and only one such loan is connected — waits up to 7
days for the lender to record it, then is asked as a split: **principal** to the loan (the year-to-date
principal added, else the balance drop, between the last snapshot before the lender's figures moved and the
first that shows them — lenders update the figures and the last payment date separately, in either order, and a
payment whose date is in but whose figures are not yet keeps waiting),
**interest** to the interest category (year-to-date interest added), the rest — **escrow and fees** — on the
lines the books used for the last payment to this loan (a line to *Transfers in transit* whose linked entry is
the loan's counts as the principal). Without the lender's figures (a payment before FinSoft first read them)
the split repeats the last payment's lines and amounts, marked as such. When the lender's figures explain the
payment fully — principal and interest from them, and the rest equal to the last payment's escrow lines (no escrow
change) — it posts without asking ("a loan payment split by the lender's figures"); otherwise (an escrow change, no
figures, an unusual amount) it is asked with the split filled in; an asked payment whose lender figures FinSoft
now reads differently is asked again with the new ones. A payment that has
the other side of a transfer on another connected account (checking paying a card that then pays the lender)
is that transfer; the card's charge to the lender is then the loan payment. A **bill-pay card** that only passes
a loan payment through — the lender is paid from the bank account, and the card shows a "payment" credit (labelled a
transfer, or by some issuers income or the same as the charge, e.g. rent) and a charge of the loan's payment amount within 2 days — is recognised: both halves are `ignored`
("passes a loan payment through"), nothing posts on the card, and the bank withdrawal is the loan payment.

A loan already in the books whose balance differs from the lender's is asked once, while no payment to it is
waiting or asked (question `bank_balance`): *bring the books to the lender's balance* posts the difference to
the loan against a category the owner names (suggested: the interest category — past payments put too much
or too little on principal), dated the lender's balance date; or leave it.

**Brokerage and retirement accounts** (Plaid Investments; `feeds/plaid/investments.py`). *Connect a brokerage*
opens Plaid Link for the Investments product (all investment account types). The institution is an item with
`bank_items.product` = `investments` (migration `0009_bank_investments.sql`). Each sync reads the broker's
positions and Plaid's securities (`bank_holdings`, `bank_securities`; the broker's price of each identified
security goes to the price table, source "Plaid (<institution>)") and the investment transactions — 24 months
the first time, then from 30 days before the last sync (Plaid's "not ready yet" is retried at the next sync).

- **Cash movements** — dividends, interest, capital gain distributions, fees, taxes, deposits and withdrawals — are
  staged in `bank_transactions` with a Plaid-like category and classified like a bank's: already in the books,
  paired with a connected bank account's transfer, rules, history, questions. Dividends, interest and capital gain
  distributions post to the income category the books use for them on that account (else one named for them).
- **Securities** are identified by ticker (one of the ledger's securities with that symbol); otherwise a question,
  once per security: one of yours (those this account holds are listed), or a new security with Plaid's ticker and name.
  Trades wait until it is answered. Only securities that matter are asked about — held now, or traded since the
  account's start; one seen only in older history (a renamed company, a record without a ticker) is not, its trades
  are kept for review, and a question that no longer matters is withdrawn.
- **Crypto exchanges** (Plaid's investment subtype "crypto exchange", e.g. Kraken, Binance.US) connect the same way and
  map to the books' exchange accounts (a new one is created as an exchange account). A coin is identified as the
  books' coin with that symbol (BTC, ETH, USDC). Coins received as income with a price (staking rewards) post to
  *Crypto rewards and staking* at quantity × price, opening a lot; coins sent to or from a wallet are matched with
  the transfer the wallet's own feed posts (the same quantity on the exchange account within 4 days), waiting up to
  7 days for it; one never matched is "to enter by hand". An exchange is never followed by syncing its deposit
  addresses on chain (their sweeps look like coins leaving); those syncs are skipped.
- **Money market dividends** paid in shares of a cash-equivalent fund (no cash amount, a quantity of shares) are
  dividends of that many shares at the fund's price as Plaid reports it.
- **Trades** (`bank_trades`): already in the books (the same quantity of the security on the account within 4 days),
  before the start, a **purchase** (the security at the cash paid, fees included, opening a lot) or a **sale**
  (lots relieved first in, first out — a connected brokerage account is set to the broker's custody — proceeds to
  cash, gain or loss by term; a shortfall with unknown basis). Buying or selling a cash sweep only moves cash and is
  ignored. Anything else that moves shares (a transfer of shares, a split, a merger, a cancellation) is
  `unsupported`: listed as "to enter by hand", never posted.
- **A new brokerage account** starts on the day it is mapped; its opening — the broker's positions at the broker's
  cost (unknown where it reports none) and its cash — is a question.
- **Holdings check** on Sources: each security's quantity in the books against the broker's, cash against the
  broker's cash-equivalents, the broker's cost against the lots' (shown only when lots cover every share); the
  account's difference values the books at the broker's prices.

**Retirement accounts** are marked per account (`accounts.retirement`, migration `0010_account_retirement.sql`; the
checkbox on the account's register page; a new brokerage account of a Plaid retirement type — IRA, Roth, 401(k), 403(b),
pension… — is marked when mapped). Activity inside one is not taxed as it happens: a disposal's gain or loss goes to
*Retirement account gains and losses* (subtype `retirement_gain`), never to the realized gain accounts that capital
gains are read from; its dividends, interest, capital gain distributions, staking rewards and dust go to the category
*Retirement accounts income* and its fees to *Retirement account expense* (`feeds/lots.py` `RETIREMENT_CATEGORIES`;
found by name, created when missing). Reliefs and lots are still kept (basis tracking).

**Match rules are per book** (`/b/<book>/rules`; `GET /api/v1/rules?book=`): a book sees its owners' rules (payee
and account rules, crypto counterparty rules carry the wallet owner), what its owners' history teaches, and its own
"File these automatically" switch and large-charge amount (ledger settings keyed by owner). Rules that hold for every
book (spam tokens, the lot method) show in each, marked "all books". **Sources are per book too**: an institution
connection belongs to the book it was connected from (`bank_items.book_id`); its accounts not mapped yet or ignored
show there only, and an account mapped to another book's account shows in that book. Linking offers this book's
accounts first, then other books' (an owner's sign-in that also sees a company account).

**Match rules** (`/b/<book>/rules` in the app; `GET /api/v1/rules`): the owner's rules (removable — the next such
transaction is asked again), the built-in rules, and what the books' history teaches, with the switch for
`bank_learn_from_history`; each learned payee can be removed, restored, set to automatic or suggestion, or filed
to another category or account. Removals, edits and the switch are in the audit log. A changed
amount or date voids what was posted and classifies the transaction again.

**Opening balances.** A new account asks once its history is complete: the institution's balance less the
transactions synced, dated the day before the first one; the answer can change the amount. Nothing is posted
unasked.

**Balance check.** Sources shows each connected account's institution balance, the books' balance and the
difference, with pending transactions apart. A difference is shown, never adjusted.


## Exchanges connected directly (Kraken)

`feeds/kraken/` — `client.py` (Kraken's private API: requests signed with the key's secret, nonces always increasing),
`feed.py` (sync, classification, balance check), `routes.py` (`/api/v1/exchanges…`). On Sources → Institution accounts →
Brokerages and exchanges → *Connect Kraken*: one of the book's exchange accounts, with a key already on this computer
(kept by earlier syncs) or a new read-only key (kept in the secret store as `kraken.<account id>`). Migration
`0011_exchanges.sql`: `exchange_connections` (one per ledger account; where its key is kept, never the key) and
`exchange_entries` (every Kraken ledger entry, by Kraken's id). Kraken's asset codes map to the books' coins (XXBT → BTC,
ETH2.S → ETH, a .S/.B/.F/.M suffix is the same coin, a renamed coin to the books' id: POL → MATIC). The account starts
after its last entry in the books; the first sync reads from 15 days before that, later ones the last 30 days.

Classification, by Kraken `refid`, oldest first: in a closed period or before the start — kept for review; already in
the books (an entry moving the same net quantity, or for a transfer the amount sent, within 4 days) — `covered`; spot ↔
staking or earn moves netting to zero — internal; staking and earn rewards — income at the day's price (net of Kraken's
commission), opening a lot; trades — what was given disposed of first in, first out at the dollars received or paid
(else the market value of what was received), what was received opening a lot; dollar deposits and withdrawals —
paired with the connected bank account's transfer (both through Transfers in transit, same owner); coin deposits and
withdrawals — matched with the wallet feed's transfer, waiting up to 7 days, Kraken's withdrawal fee in the coin a
disposal at market value; a coin without a price waits up to 7 days; anything else is "to enter by hand". The balance
check compares Kraken's balances with the books coin by coin and in dollars at the latest prices.
