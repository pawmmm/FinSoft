# Working on FinSoft

To set FinSoft up for a user, follow [docs/setup.md, "For AI agents"](docs/setup.md#for-ai-agents). The rest of this page is
for changing the software. If the folder above this one has its own `AGENTS.md`, follow that too.

## Nothing private in this repository

FinSoft is generic software. An owner's names, accounts, addresses, amounts, merchants and decisions are data in their
ledger, never code, tests, docs, comments or commit messages. Tests and examples use made-up owners, payees, amounts and
card endings. The data directory is outside this folder and never in Git; the same goes for keys and `finsoft.env`.

## Rules

- **The ledger is the record.** Add and correct transactions through posting and edits (`ledger/store.py`), never by
  rebuilding. Every entry keeps where it came from, and every change is in the audit log.
- **Feeds stage; classification posts.** Only a rule or the user's answer posts a movement. Anything uncertain becomes a
  question. Never post the same external id twice ([feeds](docs/feeds.md)).
- **Never invent** a cost, a price, a balance or an owner. Unknown basis stays unknown; a missing price becomes a question.
- **Lots**: self-custody lowest gain, brokers first in, first out (`feeds/lots.py`). Lots and reliefs are recorded facts.
- **Exact numbers.** Quantities, prices and money are decimals, and cross the API as decimal strings. Only the display rounds;
  full precision stays in accessible text and tooltips.
- **Layers**: HTTP or MCP transport → services → repositories. Providers never write the ledger.
- **Set-up** (`setup/`) creates an installation's first books and never touches a ledger that has any.
- **Requests** are authorized in `security/auth.py`: without users only loopback clients with the per-process token; with
  users a signed session cookie, its CSRF token and the app's Origin. Never add a route that bypasses it. Log edits under
  `security.auth.actor(request)`.
- **Secrets** only through the stores in `security/secrets.py`. They are never arguments, logged or returned.
- **Server settings** only through `config.py` (environment). No absolute paths.
- **Migrations** are numbered files in `ledger/migrations/`, applied once at start. Never change what an existing one does.
- The verification modes of the sync engine (`ingestion/*_verification.py`) and its evidence store are kept working but not
  extended.

## Where things are

`backend/finsoft/` (modules in [architecture](docs/architecture.md#modules-target)), `frontend/src/` (screens),
`tests/` (backend), `frontend/e2e/` (browser), `scripts/` (set-up, start, checks, synthetic test installations).

## Checks

Run what a change touches, and everything before calling it finished:

```sh
.venv/bin/python -m pytest
npm --prefix frontend run build
./scripts/browser_tests.sh
```

Tests use synthetic data, `memory_secrets()` and no network, and never touch the Keychain or a real data directory. The browser
tests start their own installations (`scripts/*_test_server.py`).
