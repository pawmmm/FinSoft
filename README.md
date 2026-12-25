# FinSoft

Private accounting software for a household and its companies. One double-entry ledger holds every owner's books, kept
current by bank and blockchain feeds and shown in the browser. It runs on your own computer (or your own server), and
your data stays there.

- **Books** for you and for each company you control: net worth, registers, income and expenses, balance sheet, profit and
  loss, capital gains.
- **Feeds**: banks, cards, loans, brokerages and exchanges through your own Plaid keys; self-custody crypto wallets from
  public blockchain data.
- **Questions instead of guesses**: a transaction no rule covers waits for your answer. Costs and prices are never invented.
- **Lots** for coins and securities, with the lots behind every sale.
- **An MCP server**, so that an AI agent you approve can work as the books' accountant.

This repository is the software only. It holds no one's names, accounts or figures: those are data in your ledger, in a folder
beside this one.

## Start

**[Set-up instructions](docs/setup.md)**, for people and for [AI agents](docs/setup.md#for-ai-agents). In short, with Git,
Python 3.11+ and Node 22.12+ on macOS or Linux:

```sh
mkdir finsoft && cd finsoft
git clone https://github.com/pawmmm/FinSoft.git repo
./repo/scripts/setup.sh
./repo/scripts/start.sh
```

Then open <http://127.0.0.1:8770> and answer a few questions. Only a name is needed. (Linux needs
[one more step](docs/setup.md#secrets-on-linux) before starting.)

Data lives in one data directory, never in this folder: `FINSOFT_DATA_DIR`, else `local-data/` beside it. Without users
FinSoft serves only this computer and needs no sign-in. Sign-in, servers, containers, secrets and backups:
[deployment](docs/deployment.md).

## Limits

- Amounts are US dollars, and gains follow US rules. FinSoft is not tax, legal or investment advice.
- Everyone who can sign in to an installation sees all of its books.
- Some chains are recorded but not filed automatically yet: see [architecture](docs/architecture.md#status).

## Documentation

| Page | What it covers |
| --- | --- |
| [setup](docs/setup.md) | First-time set-up, step by step, also for AI agents |
| [books](docs/books.md) | Books, valuation and reports |
| [feeds](docs/feeds.md) | Automatic import: schedule, rules, questions, lots, prices |
| [payees](docs/payees.md) | Payee names, bank wording, AI suggestions |
| [mcp](docs/mcp.md) | The MCP server for agents: approval, tools, accounting, invoices and bills |
| [imports](docs/imports.md) | One-time import of a company's QuickBooks books |
| [configuration](docs/configuration.md) | Data directory and settings kept in the ledger |
| [deployment](docs/deployment.md) | Commands, environment, sign-in, secrets, container, migrations, backups |
| [architecture](docs/architecture.md) | Design, accounting model, modules, what is built |

## Development

[AGENTS.md](AGENTS.md) has the rules for changes. Checks, from this folder:

```sh
./scripts/check.sh                 # backend tests and the web build
(cd frontend && PLAYWRIGHT_BROWSERS_PATH=../../local-data/playwright-browsers npx playwright install chromium)
./scripts/browser_tests.sh         # browser tests against synthetic installations
```

For frontend work run `npm --prefix frontend run dev` alongside the backend; Vite proxies `/api` to port 8770.

## Licence

[MIT](LICENSE)
