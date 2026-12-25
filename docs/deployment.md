# Running FinSoft

One codebase, two processes: the **API** (also serves the web app) and the **worker** (background
syncs). On one computer they run together; on a server they run as two containers sharing a data volume.

## Commands

```sh
python -m finsoft serve [--host H] [--port P] [--data-dir D] [--no-sync]   # API + web app (default command)
python -m finsoft worker [--data-dir D]                                   # background syncs, alone
python -m finsoft setup [--answers FILE | --example | --schema | --status] # the first books of a new installation (setup.md)
python -m finsoft keys set infura|plaid|openai                            # an API key, typed at a hidden prompt
python -m finsoft ledger init [PATH]                                      # a new, empty ledger (setup makes one itself)
python -m finsoft user add NAME | passwd NAME | disable NAME | enable NAME | list
python -m finsoft backup [--to DIR]                                       # an online backup
python -m finsoft secret-key                                              # a key for the encrypted secrets file
```

From `repo/`, `./scripts/finsoft COMMAND` runs any of them and `./scripts/start.sh` serves; both read `finsoft.env` (shell
`NAME=value` lines) from the data directory when present.
Settings are environment variables (`backend/finsoft/config.py`); options override them.

| Variable | Meaning | Default |
|---|---|---|
| `FINSOFT_DATA_DIR` | data directory: `finsoft.sqlite` (ledger), `crypto-ingestion.sqlite` (sync store), `secrets.enc`, `backups/` | `local-data/` beside the source folder |
| `FINSOFT_HOST`, `FINSOFT_PORT` | listen address and port | `127.0.0.1`, `8770` |
| `FINSOFT_BASE_URL` | public `https://` address behind a reverse proxy (allowed host and origin; Secure cookies; HSTS; forwarded client addresses trusted) | — |
| `FINSOFT_ALLOWED_HOSTS` | extra host names, comma-separated | — |
| `FINSOFT_SECRETS` | `keychain` (macOS) or `file` | `keychain` on macOS, else `file` |
| `FINSOFT_SECRET_KEY` / `FINSOFT_SECRET_KEY_FILE` | key of the encrypted secrets file, or a file holding it | — |
| `FINSOFT_WORKER` | `embedded` (syncs inside `serve`) or `off` (run `worker` separately) | `embedded` |
| `FINSOFT_LEDGER`, `FINSOFT_INGESTION_DATABASE` | single files placed elsewhere | in the data directory |
| `FINSOFT_INFURA_CREDITS_PER_SECOND` | the Infura plan's credit rate (free 500, Developer 4,000, Team 40,000) | `450` |

## Sign-in

- **No users** (a fresh installation on one computer): FinSoft serves only this computer (loopback
  clients) and needs no sign-in. Writes carry a per-process token and must come from the app's own page.
- **Once a user exists** (`finsoft user add NAME`, password typed twice in a terminal, at least 12
  characters): every request needs a session. Sign-in sets an HTTP-only, SameSite=Strict cookie signed
  with the installation's session key (kept in the secret store), valid 12 hours. Writes also need the
  session's token and the app's origin. A password change or disabling a user ends their sessions;
  five failed sign-ins lock a name or address for a minute. Edits are logged under the user's name.
- `serve` refuses to listen beyond loopback until a user exists.
- Users are rows of the ledger (`users`, passwords as scrypt hashes); roles (owner, viewer, accountant)
  are stored for later; today every user can do everything.

## Secrets

API keys and the session key live in a secret store, never in a database or log; the browser sees only
the last 4 characters of an API key.

- **Keychain** (macOS): FinSoft's own items, plus items made with Apple's `security` tool (read through
  that tool, e.g. a price feed's key named in the ledger setting `price_keys`).
- **Plaid** (banks and cards): the client id, secret and environment are entered on Sources → Banks and
  cards and kept as one item (`plaid.keys`); each connected institution's access token is its own item
  (`plaid.item.<item id>`; lenders connected for Plaid Liabilities too). Neither ever reaches the browser, a database or a log. Outbound: the server
  calls `production.plaid.com` or `sandbox.plaid.com`; the browser loads Plaid Link from `cdn.plaid.com`
  (allowed by the Content-Security-Policy: `script-src` and `frame-src`). Plaid gets a fixed user id
  (`finsoft-owner`), never a name or e-mail. Bank OAuth sign-ins open in a pop-up, so no redirect URI is
  needed on a desktop browser.
- **OpenAI** (AI suggestions of payees and categories, [payees](payees.md#ai-suggestions-openai)): the API key is
  entered on the Match rules page and kept as `openai.key`; it never reaches the browser, a database or a log. The
  server calls `api.openai.com` (Responses API, `store: false`) only while suggestions are on, or when the history
  clean-up's first pass is run, and never past the month's cap; it sends bank wording and the other fields listed there, never owner names or account numbers.
- **Encrypted file** (`secrets.enc` in the data directory, Fernet): its key comes from
  `FINSOFT_SECRET_KEY` or a mounted file (`FINSOFT_SECRET_KEY_FILE`). Keep the key outside the data
  volume and its backups; without it the file cannot be opened.

## Always on (macOS)

A LaunchAgent starts the server when the user logs in and restarts it if it stops. Running in the user's session keeps
the Keychain store readable (a LaunchDaemon at boot runs before the login Keychain is unlocked; use
`FINSOFT_SECRETS=file` for that). Save as `~/Library/LaunchAgents/com.finsoft.server.plist`, with the paths of this
installation:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.finsoft.server</string>
  <key>ProgramArguments</key><array><string>/path/to/repo/scripts/start.sh</string></array>
  <key>WorkingDirectory</key><string>/path/to/repo</string>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>/usr/bin:/bin:/usr/sbin:/sbin</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>/path/to/local-data/logs/server.log</string>
  <key>StandardErrorPath</key><string>/path/to/local-data/logs/server.log</string>
</dict>
</plist>
```

```sh
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.finsoft.server.plist    # start now and at every login
launchctl kickstart -k gui/$(id -u)/com.finsoft.server                              # restart (after an update)
launchctl bootout gui/$(id -u)/com.finsoft.server                                   # stop until the next login
```

To come back by itself after a power cut or reboot, the Mac needs automatic login for that user, "Prevent automatic
sleeping" and "Start up automatically after a power failure" (System Settings → Users & Groups, Energy).

## Container

```sh
docker compose build
docker run --rm finsoft:local secret-key > finsoft-secret-key   # the container reads it: keep this folder private to you
docker compose run --rm -T api setup --answers - < answers.json    # the first books (setup.md); without -T and answers it asks
docker compose run --rm api user add NAME                          # asks for the password
docker compose up -d
```

`compose.yaml` runs `api` (`FINSOFT_WORKER=off`, published on `127.0.0.1:8770`) and `worker` on the
volume `finsoft-data`, with the key as a Compose secret. The image runs as an unprivileged user,
reports health at `/api/v1/health`, and logs to stdout. To publish it, put a TLS reverse proxy in front
and set `FINSOFT_BASE_URL` to its `https://` address.

A data directory moves between a computer and a container as files (`finsoft.sqlite`,
`crypto-ingestion.sqlite`); secrets do not move with it — set API keys again on the new installation
(Sources page or `finsoft keys set`).

## Migrations and backups

`serve` applies pending ledger migrations at start (`ledger/migrations/`, recorded in
`schema_migrations`); the sync store migrates itself. `finsoft backup` copies both databases with
SQLite's online backup (consistent while running, integrity-checked) and the encrypted secrets file
into a new `backups/<UTC time>/` folder with a SHA-256 manifest; it never overwrites. Restore by stopping
FinSoft and placing the files in a data directory.
