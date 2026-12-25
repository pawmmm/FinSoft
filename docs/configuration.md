# Configuration

FinSoft is generic: the code knows nothing about a particular household or company. Everything
specific to the people and businesses whose books it keeps is data in the ledger database, edited in
the app (and, until those screens exist, through the ledger's posting and edit interfaces).

## Data directory

One folder holds an installation's data: `--data-dir` (command line), else `FINSOFT_DATA_DIR`, else
`local-data/` beside the source folder. All server settings (listen address, public address, secret
store, worker) are environment variables: see [deployment](deployment.md).

| File | What it holds |
|---|---|
| `finsoft.sqlite` | **The ledger of record**: entities, books, accounts (names, placement, asset class, secured debt), categories, entries and lines, lots and reliefs, prices, payees and their aliases ([payees](payees.md)), rules, questions, periods, settings and the audit log |
| `crypto-ingestion.sqlite` | The blockchain sync store: sources, jobs, cursors and the providers' original responses |
| `secrets.enc` | With `FINSOFT_SECRETS=file`: API keys and the session key, encrypted (its key is kept outside) |
| `backups/` | `finsoft backup` output, one dated folder each |
| `payees-backfill/` | Working files of the history clean-up (`scripts/payees_backfill.py`): groups, AI first pass, the owner's batches |

Environment overrides for single files: `FINSOFT_LEDGER` (the ledger), `FINSOFT_INGESTION_DATABASE`
(the sync store).

## Settings in the ledger

Installation settings are rows of the ledger's `settings` table (JSON values); every change is in the
audit log (`ledger/store.py: Editor.set_setting`). Users are rows of the ledger's `users` table.

| Setting | Read by | What it holds |
|---|---|---|
| `price_keys` | `connections/` | where a price feed's API key is kept in the Keychain: `{feed: {service, account}}`; default for CoinGecko: FinSoft's own Keychain item |
| `books_view` | `books/` | presentation settings for the books |
| `ai_suggestions` | `suggest/` | AI suggestions of payees and categories ([payees](payees.md#ai-suggestions-openai)): `{enabled, model, monthly_cap_usd, price_input_per_mtok, price_output_per_mtok, paused}`; off until an OpenAI key is entered; the prices are the model's list prices per million tokens, for the spend estimate and the cap, set on the Match rules page with the model; `paused` (`{at, problem}`) is set when OpenAI refuses a request and cleared when the owner changes the model or the key or turns suggestions back on |

## Secrets

API keys and the session-signing key are kept in a secret store — the macOS Keychain, or an encrypted
file for servers and containers — never in a database, file in the clear, or log
([deployment](deployment.md#secrets)). Keyed blockchain services are set from Sources (key fragment
shown, edit replaces the key) or with `finsoft keys set` (hidden input).
The OpenAI key for AI suggestions is entered on the Match rules page (`PUT /api/v1/ai/key`, write-only) and kept under
`org.finsoft.server` / `openai.key`; the audit log keeps only its last four characters.

## Defaults

With an empty ledger nothing is assumed: entities, books and accounts are created as data by [set-up](setup.md). Generic
market knowledge stays in code: crypto and gold ETF lists, Plaid's retirement account types, income category
names, renamed coins (`ledger/assets.py`).

## Tests

Tests use synthetic entities and books (a household with a retirement plan, Acme, …) built through the
ledger's own posting rules (`tests/ledger_fixture.py`). Browser tests read whatever books the running
installation has.

## Agents (MCP)

FinSoft serves an MCP server at `<address>/mcp` for AI agents ([mcp](mcp.md)). The address is `FINSOFT_BASE_URL`
when set, else `http://localhost:<FINSOFT_PORT>`; it is also the OAuth issuer agents sign in with, so on a server
set `FINSOFT_BASE_URL` to the HTTPS address agents reach. Agents are approved on the approval page and listed on
Apps (`/apps`); their grants and hashed tokens are ledger data (`oauth_*` tables).
