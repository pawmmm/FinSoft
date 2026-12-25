# Books, Home and account snapshots

FinSoft opens on **Home** for a set of *books*: a household or a company. The pages (Home, Accounts, Categories, Reports,
Questions, Match rules, Sources) are in a bar at the top that stays in view; the left sidebar holds the books
selector, the account groups (clicking an account opens its page) and who is signed in. Everything is read
from the ledger of record (`<data dir>/finsoft.sqlite`): books, the entities they combine, accounts and
their placement overrides are data there.

## What the owner sees

- **Books selector**: the configured books (a book combines one or more ledger owners, e.g. a
  household and its retirement plan); without configuration, one book per owner. Only books with
  accounts are listed. The choice is in the URL (`/b/<book>`); `/` reopens the last one.
- **Account groups**: Banking (Cash, Credit Cards, Other), Investments (Conventional, Crypto,
  Retirement, Unconventional), Property (Assets, Liabilities). Groups start open, sub-groups closed;
  the choice is remembered per book. Closed accounts appear only while they hold a balance.
- **Crypto Wallets**: every self-custody wallet of the book is one account, *Crypto Wallets*; the
  sidebar shows only it. Its snapshot is the wallet list: each wallet with its full public
  address(es), their chains and its balance. Exchange accounts are listed individually.
- **Accounts under an account**: an account whose parent (`accounts.parent_id`) sits in the same place —
  accumulated depreciation under its equipment — is listed under it: one line at the combined balance that
  opens to the account itself (`own_balance`) and each one under it.
  The net worth chart counts it with its parent too, so a contra account reduces its asset and is never a liability.
- **Chains**: snapshot holdings show the chain each coin is on; a coin held on several chains shows
  "N chains", which opens a row per chain (units and value); rows start collapsed. The account ledger shows each entry's chain and the account's
  full addresses. A movement's chain comes from records only: its address's network, else the network
  its token id names, else the token's network, else the wallet's only network (`ledger/crypto.py`),
  else FinSoft's synced record of the same transaction hash (`ledger/sync.py`). It is never guessed
  from the coin: wallets without an address and custodial services have no chain, unless the crypto
  ledger records the chain for that coin. A coin's units are split
  by the net units its movements put on each chain; a difference of up to 0.5% (fees, dust) stays
  with the largest chain, a larger shortfall is shown as "No chain", and if the chains hold more
  than the lots the coin is not split (`books/valuation.py: split_by_chain`).
- **Sources** (`/sources`): the services FinSoft is connected to, in two categories — *Institution
  accounts* (bank and other institution accounts through an aggregator) and *Public data* (blockchain
  transaction history; daily prices). A row shows the type, how many accounts and assets rely on it
  and its API key: "Public", or the key's last 4 characters with *Edit* to replace it (stored in the
  Keychain; the full key is never shown). A row opens to *Transaction history* (the accounts whose
  history comes from it, linked to their snapshots) and *Prices* (the assets it prices). File imports
  are not listed (`backend/finsoft/connections/`).
- **Home**: net worth by month (assets up, liabilities down, net worth line; 1Y–All, opening on 1Y), income vs.
  expenses by month (1Y), assets by group (liquid, real estate equity, other property, retirement), assets by class (cash,
  stocks, crypto incl. crypto ETFs, gold (gold ETFs and gold held as property), startups, art, real estate and other property (vehicles, companies owned), each
  as equity: less the loans secured by it; the classes add up to net worth) and the group / sub-group / account list with balances.
  Each book chooses its own Home sections (Customize on the Home page; ledger setting `home_widgets`,
  `GET/PUT /api/v1/books/{book}/home`); without a choice, personal books show every section and company books leave
  out Assets by group and Assets by class.
- **Accounts page** (`/b/<book>/accounts`, top bar *Accounts*): every account of the book with kind and
  balance (no owner: a book's accounts are its own); click the name to rename it, *View* (far right) opens it, **Active** (inactive = closed: left out of the side menu and home page, its history kept
  and its balance still counted in totals; `PUT /api/v1/ledger/accounts/<id>/active`) and **Retirement**. Renaming and the
  retirement mark live only here (not on the register or snapshot). Categories are renamed on the Categories page.
- **Categories** (`/b/<book>/categories?year=YYYY|all`): the book's income and expenses by category
  for a year (default: this year) or all years, each with its total and share; top-level categories
  open to their sub-categories ("Other" is the amount on the top-level category itself); click a name to rename it.
  Besides the owner's categories it shows every income and expense account FinSoft posts to itself (named by FinSoft;
  renamed like any category, since the feeds find them by a stable key, `accounts.system_key`, not by name — only the
  *Capital gains* heading is fixed): *Capital gains* with its realized gain accounts by term (long, short, basis unknown),
  *Derivatives gain/loss*, *Retirement account gains and losses* (not capital gains), crypto rewards and dust under
  Income; network and exchange fees under Expenses (a crypto payment with no category given goes to the catch-all category, e.g. Misc; *Crypto payments* only when none is marked). Net includes them. Home's income vs. expenses
  (below) keeps to the owner's categories.
- **Reports** (`/b/<book>/reports`): a tile per report with its headline figure and a glimpse (bars, top spending).
  Reports use the page's full width. Periods (in the URL,
  `?period=mtd|ytd|1m|3m|6m|12m|3y|5y|last-month|last-year|custom&start=…&end=…`; default month to date) end today;
  "last N months" starts the day after the same day N months ago. Nothing that amounts to $0.00 in the period is
  listed (categories, accounts, payees, transactions).
  - **Income vs. expenses** (every book): income, then expenses, by top-level category, largest first, with the same
    accounts and rules as Categories. A category opens to its payees (largest first; transactions without a payee are
    one row) — *Capital gains* opens to the assets sold instead — and those to their transactions (oldest first: date,
    memo, the account it moved, the sub-category). A transaction opens its account's register at that entry
    (`/b/<book>/accounts/<id>?entry=<entry id>`: the register loads the entry's page, highlights it, and offers newer
    entries above).
  - **Net worth change** (every book): the change in net worth over the period in the parts Home's *Net worth change*
    shows — income, expenses, each asset class's market change, transfers and other (`books/networth_change.py`; the
    same figures as `reports/changes.py`) — largest first, adding up to the change. Income and expenses open to their
    categories (realized and retirement gains are left out: the market change carries them), then payees and
    transactions; an asset class to the assets (stocks, crypto, gold) or accounts (everything else) whose value moved,
    with their value at the start and end and what was moved in or out; transfers and other to the accounts on the other
    side of the transactions (opening balances, owner contributions, transfers in transit, revaluations, …; the owner is
    named when two have the same account name), then their transactions, and *Price differences* — what is left:
    differences between a day's price and the amount posted, and value that appears when something gets a price.
  - **Capital gains** (every book; default year to date): what was sold or otherwise disposed of, from FinSoft's lot
    records (`reliefs`), by term — Short-term, Long-term, Basis unknown — then by asset (largest gain or loss first),
    then by sale (oldest first; *Register* opens it), each sale opening to its lots (acquired, quantity, proceeds,
    cost, gain). Retirement accounts are left out unless *Include retirement accounts* is on (`?retirement=1`; their
    gains are not capital gains). Each term's total is its realized gain account in the ledger; what that account holds
    that the lots do not explain (gains before FinSoft kept lots, posted as yearly totals; a gain posted on its own
    transaction) is listed as *Not itemized by lot*, with its transactions (`books/capital_gains.py`).
  - **Saved reports** (every book; `/b/<book>/reports/saved/<id>`): *New report* on the Reports page makes one from a
    title and the income and expense categories it adds up — a top-level category brings all its sub-categories, a
    sub-category can be chosen alone. It reads like income vs. expenses kept to those categories (shares of its own
    totals; the same periods and drill-down to payees and transactions), with a tile on the Reports page (year to
    date). *Change report* and *Delete* on its page. A check box at the end of every category and sub-category row
    (and of *<category> (no sub-category)*) counts it in or leaves it out of that view, without changing the report:
    every part starts counted; parts left out stay listed, dimmed, out of the totals and shares, and are kept in the
    address (`?off=<id>,<id>:own`; *Include all* clears them; API `exclude=`).
    Under the total (and beside each section's total) it shows the average **per month**: the total over the
    period's length in months, where each calendar month the period touches counts the share of its days in it
    (January 1 – December 4 is 11 + 4/31 months; `statements.months_in`), to the cent, and **per year** (the amount
    × 12 / months, not a rounded month × 12). *Per month* and *Per year* columns give the same for every category and
    sub-category (of what is counted of it).
    **Simulated entries**: *+ Add simulated entry* at the bottom of Expenses adds a what-if row — a name and an amount
    per month; its amount for the period is that × the period's months (`months_exact`), per year × 12. Simulated
    entries count in the totals, per month and per year and the shares (worked out in the page in whole cents,
    `reports/cents.ts`), can be left out with their check box or removed, and live only in the page: nothing is sent
    to the server or saved, and they are gone once you leave the page. Definitions are ledger data, setting `saved_reports`
    (`{book: [{id, title, categories}]}`), changed only through `POST /api/v1/books/<book>/saved-reports`,
    `PUT|DELETE …/saved-reports/<id>` (`store.save_report`, `delete_report`; logged as `saved_report`); read with
    `GET …/saved-reports` and `GET …/saved-reports/<id>?start=&end=` (`statements.saved_report`).
  - From Home: *Top expenses* — a category opens income vs. expenses with that category opened and scrolled to
    (`?open=<category>`), *Everything else* and *All categories* open the report — and *Net worth change* — a part opens
    the net worth change report at that part, *Full report* opens it — each with the widget's period (1M, 3M, 6M, 12M:
    `?period=1m|3m|6m|12m`).
  - **Profit and loss** (company books), laid out like QuickBooks': Income, Cost of Goods Sold, Gross Profit,
    Expenses, Net Operating Income, Other Income, Other Expenses, Net Other Income, Net Income (sections with nothing in
    them, and the subtotals that would only repeat a figure, are left out); a parent account lists its sub-accounts and
    "Total for …". Any account opens to payees (or assets) and transactions like income vs. expenses.
  - **Balance sheet** (company books; today, the end of last year, or a chosen day), laid out like QuickBooks':
    Assets (Current Assets → Bank Accounts, Accounts Receivable, Other Current Assets; Fixed Assets; Other Assets) and
    Liabilities and Equity (Liabilities → Current Liabilities → Credit Cards, Accounts Payable, Other Current
    Liabilities; Long-Term Liabilities; Equity), each with its total (`taxonomy.BALANCE_SHEET`). Book value: what was
    posted to each account through that day; an account with a parent is listed under it. Equity adds *Retained
    Earnings* (the retained earnings accounts plus all income and expenses before the fiscal year, from the entity's
    `fiscal_year_start`) and *Net Income* (this fiscal year to the day), so assets equal liabilities plus equity.
    Crypto and investments are at cost, not market value (the account tree and Home show market value).
  - **Statement lines**: where an account appears on these statements is `accounts.report_line`
    (`taxonomy.REPORT_LINES`: income, other_income, cogs, expense, other_expense; bank, receivable,
    other_current_asset, fixed_asset, other_asset, credit_card, payable, other_current_liability, long_term_liability,
    equity), else the default for its type and subtype (`taxonomy.report_line`: realized gains are other income; loans
    long-term; clearing and in-transit accounts other current assets; wallets and investments other assets). Set with
    `PUT /api/v1/ledger/accounts/<id>/report-line` `{"line": … | null}` (logged).
- **Changing things in place** — one way everywhere: click the value (it outlines on hover), change it, *Save* or
  *Cancel* (Enter saves, Escape cancels). Names, descriptions and memos are text (`frontend/src/edit/EditText.tsx`); a
  category or account is a type-ahead over spending and income categories (sub-categories indented under their
  parent) and the owner's accounts (`EditChoice.tsx`).
- **Register** (on the account page; the old `/b/<book>/accounts/<id>/register` address opens that page): every entry
  of one account, newest first, one row each and every row the same height: date, description, memo, category or
  transfer (a split shows each part with its amount on the same row), chain and quantity (only when some entry has
  them), and the total amount; 100 entries at a time, more loading as the list scrolls into view; search by payee,
  memo or category. The description (payee) and memo change in place (`PUT /api/v1/ledger/entries/<id>/text`), for any
  posted transaction, filed years included (`edit_text` in the audit log).
- **Changing a category or account** (click the category or transfer in the register; `PUT /api/v1/ledger/entries/<id>/counter`
  with the line): what a transaction — or one line of a split — was posted against becomes another category, or another
  account of the same owner (a transfer). Each line of a split shows its own category or transfer (a split recorded line
  by line is paired by amount).
  A transfer recorded through Transfers in transit that becomes a category loses its other side (that entry is voided —
  e.g. a transfer "from savings" that savings never sent). Not offered for transactions with lots (coins, securities).
  Allowed in filed (closed) years. Every change is in the audit log (`change_counter`, marked `filed_year` in a filed
  year, and `void` for the other side).
- **Account snapshot** (`/b/<book>/accounts/<id>`): holdings with quantity, dated price, value, cost
  basis and gain where the record keeps lots, value by month (1Y–All, opening on 1Y), then the register. Each price
  shows its date; holdings without a recent price show "No price" and are left out of values (never
  counted as zero).

## How values are made

Everything is read from the ledger of record (`ledger/read.py`):

| What | How |
|---|---|
| Positions | the running sum of the account's lines (quantities; USD cash), on any day |
| Prices | securities: their latest price on or before the day; coins: the market close up to 9 days old, else a valuation-only price (DefiLlama, CoinGecko) up to 179 days old, else a recorded price (the owner's own trades, quotes carried from an import) up to 45 days old; stablecoins at face value |
| Cost basis and gain | the account's open lots for that asset, when they account for the whole position and every cost is known |
| Accounts shown | financial accounts only; clearing, equity, income and expense accounts are accounting detail |

Month-end values run from the first entry (or the first private investment) to today; the last point is today.

**Companies the owners own** (ledger setting `company_ownership`: `{book: {company book: share}}`): each is one
account of the owners' book under Property → Assets, `company:<book>`, worth the owners' share of the company's net
worth as the company's own book values it, on the as-of day and at every month end. It has no register (its page
links to the company's book) and cannot be renamed or deactivated on the Accounts page; the company's book is
unchanged.

**Property values** (real estate, vehicles, gold coins and bars, equipment): a value is a **revaluation entry** in the ledger on its day —
the property against the owner's *Property revaluation* equity account, for the difference from the balance — so the
register shows every change and the balance is the value. Values come from agents through MCP ([mcp](mcp.md); one far
from the balance waits for the owner on Questions) or from the owner, who clicks the value in the account page's header.

**Private investments** (startups, venture funds; `ledger/private.py`, tables `private_positions` and
`private_marks`, migration 0013). An account with positions is valued by them, not by its ledger lines, which
keep cost and cash flows (a fund's K-1 tax basis, for instance). Each position records the company now and at
investment, the vehicle (SPV, syndicate, fund), the investor, dates, amount invested, distributions and status
(active, acquired, folded, IPO, exited); a fund can carry its portfolio look-through in `details`. Its value on a
day is the last **mark** on or before it (at cost without one; nothing before the investment; 0 after an exit or
a fold, its value then being in its distributions). A mark records the value from a day on, its method (cost,
priced round, exit, shutdown, investor update, platform estimate, judgement, year-end value), source and rationale.
Rules, strongest evidence first: exit, shutdown or IPO; a priced round (new price against the entry price, or a
SAFE's cap against the new round); clear signs in investor updates; the platform's estimate; otherwise cost.
The account page lists the positions with every mark and each position's value at each year end. An account listed
in the setting `private_ledger_cash` also counts its ledger cash (cash at the platform, or payouts taken out and
not yet assigned to an investment).

Classification (generic rules in `books/classify.py`, defaults in `books/settings.py`):

- Account kind decides the sub-group: bank/cash → Cash, credit card → Credit Cards, loan →
  Liabilities, house/vehicle/gold/asset → Assets, crypto → Crypto, investment → Conventional. An account marked
  as a **retirement account** (`accounts.retirement`; the Accounts page) → Retirement. Inactive (closed) accounts are not
  listed.
- Overrides on the account itself: placement (e.g. an art fund → Unconventional), asset class of
  unconventional accounts (art, startups).
- Secured debt (the loan account's *secured by*): a loan secured by an asset counts against that
  asset's property equity. Other debt is unsecured: it reduces liquid assets and cash.
- Crypto ETFs (FBTC, IBIT, ETH, BSOL, …, or a name with bitcoin/ethereum/solana/crypto) are crypto.
- Renamed coins (1:1) keep their original id in the ledger and show the current ticker: POL (formerly
  MATIC), KAIA (formerly KLAY), A (formerly EOS) — `ledger/assets.py: RENAMED`.
- Gold ETFs (GLD, GLDM, IAU, BAR, UGL, …, or a name with "gold" but not "miners") are gold.
- Gold held as property (an account of kind `gold`: coins, bars) is gold among the asset classes and other property
  among the groups; it takes values like any property (a revaluation entry from each recorded value).
- Categories are income or expense accounts in the ledger; their type is set on the account. Refunds
  reduce expenses; transfers post to no category and are left out.

The generic lists can be overridden per ledger in its `settings` row `books_view` (see the
`settings.py` docstring). Unknown keys are refused.

Allocation reports add up exactly: liquid + real estate equity + other property + retirement = net worth; the
asset classes (real estate and other property — vehicles, companies owned — counted as equity) add up to net worth too. Liquid assets and cash are net of credit card and other
unsecured debt.

## Modules

```
backend/finsoft/ledger/
  read.py        the only read-side SQL: books, one book's accounts, movements, lots, prices, categories
  activity.py    statements: category lines with payees, balances on a day
  views.py       registers; store.py: posting and edits (renames, books) with the audit log
backend/finsoft/books/
  taxonomy.py    groups, sub-groups, asset classes, allocation buckets (declarative)
  settings.py    generic view settings (crypto and gold ETFs, wallet roll-up)
  classify.py    account → placement; holding → asset class; account → bucket
  valuation.py   positions, prices, basis and chains of an account on any day; month ends
  context.py     BookContext: placements, valuers, cached current and month-end valuations
  groupings.py   the account tree with balances and roll-ups
  snapshots.py   holdings and history of an account or roll-up
  categories.py  income and expenses by category for a year or a period
  statements.py  income vs. expenses with payees and transactions, profit and loss, balance sheet
  reports/       registry (@report) — net_worth, cash_flow, allocation
  service.py     builds and caches contexts per (ledger revision, book, day)
  api.py         HTTP transport only

frontend/src/
  books/         API types and hooks; book selection (URL + remembered)
  ui/            Layout: Page (header: eyebrow, title, one factual line, figure or tools), Section (cards),
                 Figure, Count, Loading, Problem, Empty — every page is built from these
  edit/          EditText, EditChoice: the one way to change a value in place
  navigation/    AccountTree (sidebar)
  charts/        ColumnChart (diverging or grouped bars + line), DonutChart, scale helpers
  home/          HomePage and HOME_WIDGETS (each widget owns its query and controls)
  snapshot/      AccountSnapshotPage
  categories/    CategoriesPage (per book)
  reports/       ReportsPage (tiles), income vs. expenses, profit and loss, balance sheet; periods
  register/      Register (one account's entries, on the account page), ChangeCounter, LotPanel
```

Extending:

- **A report**: add a module in `books/reports/` with a `@report` class (`id`, `title`,
  `build(ctx, **params)`), import it in `reports/__init__.py`, then a widget in `HOME_WIDGETS`.
- **A chart type**: a component in `frontend/src/charts/` taking exact-string rows; geometry may use
  numbers, displayed values use the exact strings.
- **A grouping or asset class**: `taxonomy.py`, then the rule in `classify.py`.
- **A data source** (a price feed, bank imports): a new valuer or price source in `valuation.py`;
  reports and the tree pick it up through `BookContext`.
- **Settings edited in the app**: needs authenticated writes (see the threat-surface note in
  `architecture.md`); today settings are a local file.

HTTP (read-only GET): `/api/v1/books`, `/api/v1/books/{book}/accounts`,
`/api/v1/books/{book}/accounts/{id}/snapshot`, `/api/v1/books/{book}/categories?year=YYYY`,
`/api/v1/books/{book}/reports`, `/api/v1/books/{book}/reports/{report}?months=N`,
`/api/v1/books/{book}/statements/income-expense?start=&end=` (with `/groups` — payees, or assets for capital gains — and `/transactions`,
which take `account=` per category account and `key=` or `blank=true`), `/statements/profit-and-loss?start=&end=`,
`/statements/net-worth-change?start=&end=` (with `/transfers?account=`),
`/statements/capital-gains?start=&end=&retirement=true|false`, `/statements/balance-sheet?date=`, and an account's
register `/api/v1/ledger/accounts/{id}/transactions` (`?entry=<id>`: the page holding that entry). There are no cross-book views.

## Limits

- Security prices come from a connected brokerage (or an import); an account that is not connected keeps the last
  price recorded. Each price shows its date.
- Coins without a recent price show "No price" and are left out of values until the price feed fills
  their history.
- Realized gains, crypto income and the clearing accounts are in the ledger but not yet shown (company
  statements, phase 7).

## Verification

- `tests/test_books.py` (a synthetic ledger, `tests/ledger_fixture.py`): placement rules, closed
  accounts, the wallet roll-up, exact net worth, values by month, price grades and ages, unpriced coins,
  allocations summing to net worth, income vs. expenses with a refund, categories and sub-categories,
  snapshots, basis and chains, registers with transfers and categories, renames and book edits with the
  audit log, settings overrides, HTTP routes and validation.
- Browser (`frontend/e2e/books.spec.ts` against the running app, whatever books it has): redirect to the
  remembered book, charts and donuts, account list totals, sidebar defaults, snapshots and registers,
  categories, renaming, books selector, not-found routes, phone width, no page errors, no external
  requests. 
