# Setting up FinSoft

From an empty folder to your own books. A person can follow [the steps](#steps); an AI agent should follow
[its own section](#for-ai-agents), which uses the same steps.

FinSoft runs on your computer and keeps your data there. It contacts only the services you turn on.

## What you need

- macOS or Linux, Git, Python 3.11 or later, Node 22.12 or later with npm.
- Optional API keys, each only for what it does. All of them can be added later.

| You want | You need | Where |
|---|---|---|
| Banks, cards, loans and brokerages that sync by themselves | your own Plaid client ID and secret | <https://dashboard.plaid.com> → Developers → Keys. Plaid decides which plans, countries and number of institutions you get: see its pricing page. |
| Ethereum, other EVM chains or Solana wallets | an Infura API key | <https://developer.metamask.io>. A free plan is enough for a few wallets. |
| Bitcoin, Litecoin, Bitcoin Cash, Dash, DigiByte or Zcash wallets | nothing | |
| Suggested payees and categories | an OpenAI API key | <https://platform.openai.com> → API keys. OpenAI charges for use; FinSoft stops at a monthly limit you set. |

## Steps

**1. Get the code** into a folder of its own, so that your data sits beside the code and never inside Git:

```sh
mkdir finsoft && cd finsoft
git clone https://github.com/pawmmm/FinSoft.git repo
```

**2. Install and start:**

```sh
./repo/scripts/setup.sh
./repo/scripts/start.sh
```

Your data goes to `finsoft/local-data/`. To keep it elsewhere, set `FINSOFT_DATA_DIR` for both commands.
On Linux, [make a key for the secrets file](#secrets-on-linux) before starting.

**3. Open <http://127.0.0.1:8770>** and answer the questions. Only a name is needed; the rest is optional:

- accounts you want to enter by hand, with today's balance if you like;
- a company you control: it gets its own books, and your share of it shows in your net worth;
- automatic bank sync, self-custody crypto wallets, suggested categories: each asks for its key.

**4. Connect your accounts on Sources.** With Plaid's keys saved, connect each bank there and say which account in your
books each of its accounts is ("A new account…" makes one). FinSoft then asks you to confirm the opening balance.

**5. Answer Questions.** FinSoft files what a rule covers and asks about the rest. Each answer can become a rule.

What set-up creates is ordinary data. Accounts and categories can be renamed at any time, and an
[agent you approve](mcp.md) can add more. Set-up runs once and refuses an installation that already has books.

## After set-up

- **Start with the computer** (macOS): [deployment](deployment.md#always-on-macos).
- **Use it from another device or let someone else sign in**: `finsoft user add NAME` turns sign-in on
  ([deployment](deployment.md#sign-in)). Everyone who signs in sees every book. To keep two people's finances apart, give
  each their own installation, best on their own computer or macOS account. Two installations under one macOS account share
  Keychain items; run the second with `FINSOFT_SECRETS=file`.
- **Back up**: `finsoft backup` ([deployment](deployment.md#migrations-and-backups)). Copy the backup to another disk.
- **Update**: stop FinSoft, `git -C repo pull`, `./repo/scripts/setup.sh`, start it again. Migrations run at start; make a
  backup first.
- **Run it in a container or on a server**: [deployment](deployment.md#container).

`finsoft …` in these pages is `./scripts/finsoft …` from `repo/`. It reads the settings in `finsoft.env`, if there are any.

## Secrets on Linux

On macOS API keys are kept in the Keychain. Elsewhere they are kept in an encrypted file, whose key you make once and keep
outside the data directory. From `repo/`:

```sh
mkdir -p ~/.config/finsoft && chmod 700 ~/.config/finsoft
(umask 077 && ./scripts/finsoft secret-key > ~/.config/finsoft/secret-key)
mkdir -p ../local-data && echo "FINSOFT_SECRET_KEY_FILE=$HOME/.config/finsoft/secret-key" >> ../local-data/finsoft.env
```

Without the key
file the saved API keys cannot be read and have to be entered again; your books are not affected.

## For AI agents

You can do the whole set-up except typing secrets. Work in this order and stop where a step fails.

**Rules**

- Never ask for, read, type or store an API key, a password, a seed phrase or a private key, also when the user offers one
  in the chat. Tell the user where to type it: the browser form, or `finsoft keys set …` in their own terminal.
- Never invent an account, a balance, a cost or an owner. Leave out what the user did not say; every field but the name is
  optional.
- Do not create books when `setup --status` says `"needed": false`. Nothing here deletes or replaces a data directory, and
  you should not either.
- Keep the user's data out of the source folder, Git and any outside service. Delete your answers file when you are done.
- Do not start FinSoft on an address other than `127.0.0.1` unless the user asks for a server.

**1. Check the tools** and install. `setup.sh` says what is missing; ask before installing Python or Node.

```sh
git --version; python3 --version; node --version
./repo/scripts/setup.sh
```

If `python3` is older than 3.11 and another version is installed, name it: `FINSOFT_PYTHON=python3.13 ./repo/scripts/setup.sh`.
On Linux, do [Secrets on Linux](#secrets-on-linux) (it prints no secret).

**2. See whether set-up is needed.** From `repo/`, for this and the commands below:

```sh
./scripts/finsoft setup --status      # {"needed": true, "ledger": "…/finsoft.sqlite"}
```

If the user would rather do it themselves, start FinSoft and send them to <http://127.0.0.1:8770>. Otherwise go on.

**3. Ask the user**, in one message, and accept "skip" for everything but the first:

1. Whose books are these (a person or a household)?
2. Are there accounts to enter by hand? For each: name; bank, cash, credit card, loan or investment; the balance today, if
   they want it. Accounts that will sync through Plaid should be left out, or their history is counted twice.
3. Do they control a company? For each: name; an S corporation or not; cash or accrual basis; first day of the fiscal year;
   their share in percent; its accounts.
4. Should banks and cards sync automatically (Plaid keys)?
5. Do they hold crypto in wallets they control (public addresses and, for EVM chains and Solana, an Infura key)?
6. Do they want suggested payees and categories (an OpenAI key; costs money and sends transaction wording to OpenAI)?

**4. Write the answers** to a file outside `repo/` and check it. `--example` shows the format, `--schema` every field.
Amounts are strings; what is owed on a card or a loan is a positive amount.

```sh
./scripts/finsoft setup --example
./scripts/finsoft setup --answers ../answers.json --dry-run     # checks, creates nothing
```

Show the user the result and get a yes. Then create the books and remove the file:

```sh
./scripts/finsoft setup --answers ../answers.json
rm ../answers.json
```

**5. Start FinSoft** and check it:

```sh
nohup ./scripts/start.sh > ../local-data/server.log 2>&1 &
curl -s http://127.0.0.1:8770/api/v1/health     # "status": "ok", "ledger": true
```

To start it with the computer, use [the LaunchAgent](deployment.md#always-on-macos) instead, if the user agrees.

**6. Hand over the secrets.** For what they chose in questions 4 to 6, ask the user to either enter the keys in the browser
(Sources; Match rules for OpenAI) or run these in their own terminal, where the input stays hidden:

```sh
./scripts/finsoft keys set plaid
./scripts/finsoft keys set infura
./scripts/finsoft keys set openai
```

The user then connects banks and adds wallets on Sources: bank sign-in happens in Plaid's window, never through you.

**7. Connect yourself**, if the user wants you to work with the books afterwards. FinSoft's MCP server is at
`http://localhost:8770/mcp`, for example:

```sh
claude mcp add --transport http finsoft http://localhost:8770/mcp
```

The user approves the connection in FinSoft and chooses its books and permissions. See [the MCP server](mcp.md).

**8. Report** what was created (the command prints it), what waits for the user (keys, bank sign-ins, questions) and where
the data is.

### When something fails

| What you see | What to do |
|---|---|
| `This installation already has its books` | Stop. Show the user the ledger's path; never remove it. |
| `Address already in use` | Another program uses port 8770. Ask before stopping it, or set `FINSOFT_PORT`. |
| `FINSOFT_SECRET_KEY` is missing | Do [Secrets on Linux](#secrets-on-linux). |
| The page says the browser build is missing | Run `./scripts/setup.sh` again. |
| A wallet does not sync | It waits for the Infura key; saving the key resumes it. |
