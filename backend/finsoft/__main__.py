"""FinSoft server commands.

    python -m finsoft serve [--host H] [--port P] [--data-dir D] [--no-sync]   the API and web app
    python -m finsoft worker [--data-dir D]                                   background syncs, alone
    python -m finsoft setup [--answers FILE | --example | --schema | --status] create the books, once
    python -m finsoft keys set infura|plaid|openai                            an API key, typed at a hidden prompt
    python -m finsoft ledger init [PATH]                                      a new, empty ledger
    python -m finsoft user add NAME | passwd NAME | disable NAME | enable NAME | list
    python -m finsoft backup [--to DIR]                                       an online backup
    python -m finsoft secret-key                                              a new key for FINSOFT_SECRETS=file

Settings come from the environment (see ``config.py``); options override them. ``serve`` is the default.
"""

import argparse
from pathlib import Path
import getpass
import signal
import sys
import threading

from . import config as configuration


def _config(args):
    return configuration.load().with_overrides(data_dir=getattr(args, "data_dir", None),
                                               host=getattr(args, "host", None), port=getattr(args, "port", None))


def serve(args):
    import uvicorn
    from .api import create_app
    from .security.users import Users
    config = _config(args)
    if args.no_sync:
        config = config.with_overrides(worker="off")
    if not configuration.is_loopback(config.host):
        try:
            has_users = Users(config.ledger_path).count() > 0
        except Exception:
            has_users = False
        if not has_users:
            raise SystemExit("Listening beyond this computer needs sign-in: create a user first "
                             "(python -m finsoft user add NAME).")
    uvicorn.run(create_app(config=config), host=config.host, port=config.port, proxy_headers=bool(config.base_url),
                forwarded_allow_ips="*" if config.base_url else None)


def worker(args):
    from .ingestion.credentials import Credentials
    from .ingestion.repository import IngestionRepository
    from .ingestion.service import IngestionService
    from .security.secrets import open_secrets
    config = _config(args)
    service = IngestionService(IngestionRepository(config.ingestion_path), Credentials(open_secrets(config).app))
    service.poll = 2                                 # the app runs in another process and cannot wake this one's lanes
    service.start()
    if service.worker_status != "running":
        raise SystemExit("Another worker is already running for this data directory.")
    from .api import feed_parts, migrate_ledger
    migrate_ledger(config.ledger_path)
    _, scheduler = feed_parts(config, service)
    scheduler.poll = True
    scheduler.start()
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    print(f"FinSoft worker running on {config.ingestion_path}", flush=True)
    stop.wait()
    scheduler.stop()
    service.stop()
    print("FinSoft worker stopped", flush=True)


def _new_password(name):
    if not sys.stdin.isatty():
        raise SystemExit("Set passwords in an interactive terminal; they are never accepted as arguments or piped input.")
    first = getpass.getpass(f"New password for {name}: ")
    if getpass.getpass("Repeat it: ") != first:
        raise SystemExit("The passwords differ; nothing was changed.")
    return first


def user(args):
    from .ledger.api_init import require_ledger
    from .security.users import Users
    config = _config(args)
    require_ledger(config.ledger_path)
    users = Users(config.ledger_path)
    try:
        if args.action == "list":
            for u in users.list():
                print(f"{u['name']}\t{u['role']}\t{'disabled' if u['disabled'] else 'active'}\t{u['created_at']}")
        elif args.action == "add":
            users.add(args.name, _new_password(args.name), role=args.role)
            print(f"Added {args.name}. Sign-in is now required for this installation.")
        elif args.action == "passwd":
            users.set_password(args.name, _new_password(args.name))
            print(f"Changed the password of {args.name}; their sessions have ended.")
        else:
            users.set_disabled(args.name, args.action == "disable")
            print(f"{args.name} is {args.action}d.")
    except KeyError:
        raise SystemExit(f"No user named {args.name}.") from None
    except ValueError as error:
        raise SystemExit(str(error)) from None


def backup(args):
    from .backup import backup as run
    target, files = run(_config(args), args.to)
    print(f"Backed up {len(files)} files to {target}")


def secret_key(args):
    from .security.secrets import EncryptedFileStore
    print(EncryptedFileStore.new_key())
    print("Keep this key outside the data directory (an environment variable or a mounted secret file). "
          "Without it the secrets file cannot be opened.", file=sys.stderr)


def ledger(args):
    from .ledger.store import create
    path = args.path or _config(args).ledger_path
    try:
        create(path).close()
    except FileExistsError:
        raise SystemExit(f"{path} already exists; nothing was changed.") from None
    print(f"Created {path}")


def setup(args):
    from .setup.command import run
    run(args, _config(args))


def keys(args):
    from .setup.command import keys as run
    run(args, _config(args))


def import_quickbooks(args):
    """One-time import of a company's QuickBooks books (dry run unless --post)."""
    import json
    from .imports.quickbooks_import import QuickBooksImport, load_config
    config = _config(args)
    folder = Path(args.folder)
    report = QuickBooksImport(config.ledger_path, folder, load_config(args.config or folder / "import.json")).run(post=args.post)
    out = Path(args.report or folder / ("import-report.json" if args.post else "dry-run-report.json"))
    out.write_text(json.dumps(report, indent=1, default=str))
    print(f"{'Posted' if args.post else 'Dry run'}: {report['entries']} entries from {report['transactions']} transactions; "
          f"{report['skipped']} left out, {report['bridged']} bridged; {len(report['accounts_created'])} accounts; "
          f"checks failed {report['checks_failed']} of {len(report['checks'])}; unbalanced {report['unbalanced_entries']}. Report: {out}")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0].startswith("-"):
        argv.insert(0, "serve")                    # ./start.sh --no-sync keeps working
    parser = argparse.ArgumentParser(prog="finsoft", description="FinSoft server commands")
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name, handler, **kw):
        sub = commands.add_parser(name, **kw)
        sub.add_argument("--data-dir", help="Data directory (default: FINSOFT_DATA_DIR or ../local-data)")
        sub.set_defaults(handler=handler)
        return sub

    q = command("import-quickbooks", import_quickbooks, help="One-time import of a company's QuickBooks books")
    q.add_argument("folder", help="Folder with the QuickBooks exports (Journal.xlsx per period, ChartOfAccounts.csv)")
    q.add_argument("--config", help="Import configuration (default: import.json in the folder)")
    q.add_argument("--report", help="Where to write the report (default: in the folder)")
    q.add_argument("--post", action="store_true", help="Write to the ledger (default: a dry run that writes nothing)")

    s = command("serve", serve, help="Run the API and web app")
    s.add_argument("--host")
    s.add_argument("--port", type=int)
    s.add_argument("--no-sync", action="store_true", help="Do not run background syncs in this process")
    f = command("setup", setup, help="First-time set-up: create the ledger, the books, categories and accounts")
    f.add_argument("--answers", metavar="FILE", help="Answers as JSON ('-': standard input) instead of questions in the terminal")
    f.add_argument("--dry-run", action="store_true", help="Check the answers and print them; create nothing")
    f.add_argument("--example", action="store_true", help="Print an example of the answers file")
    f.add_argument("--schema", action="store_true", help="Print the JSON schema of the answers file")
    f.add_argument("--status", action="store_true", help="Print whether set-up is still needed")
    k = command("keys", keys, help="Store a service's API key in the secret store")
    k.add_argument("action", choices=["set", "list"])
    k.add_argument("service", nargs="?", help="infura, plaid or openai")
    k.add_argument("--environment", default="production", choices=["production", "sandbox"], help="Plaid only")
    command("worker", worker, help="Run background syncs in their own process")
    u = command("user", user, help="Manage users")
    u.add_argument("action", choices=["add", "passwd", "disable", "enable", "list"])
    u.add_argument("name", nargs="?")
    u.add_argument("--role", default="owner", choices=["owner", "viewer", "accountant"])
    b = command("backup", backup, help="Back up the ledger, the sync store and the secrets file")
    b.add_argument("--to", help="New folder for the backup (default: <data dir>/backups/<time>)")
    command("secret-key", secret_key, help="Print a new key for the encrypted secrets file")
    led = command("ledger", ledger, help="Ledger administration")
    led.add_argument("action", choices=["init"])
    led.add_argument("path", nargs="?")
    args = parser.parse_args(argv)
    if args.command == "user" and args.action != "list" and not args.name:
        parser.error("user add/passwd/disable/enable needs a NAME")
    from .security.secrets import SecretStoreError
    try:
        args.handler(args)
    except SecretStoreError as error:
        raise SystemExit(f"{error} See docs/setup.md, Secrets on Linux.") from None


if __name__ == "__main__":
    main()
