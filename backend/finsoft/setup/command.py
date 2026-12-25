"""``finsoft setup`` and ``finsoft keys``: set-up without the browser, for a person at a terminal or an agent with a file of
answers. Secrets are only ever typed at a hidden prompt: never an argument, a file of answers or piped input."""

import getpass
import json
import sys
from pathlib import Path

from .answers import EXAMPLE, SetupAnswers, parse
from .service import AlreadySetUp, SetupService
from .starter import ACCOUNT_KINDS

KEYS = {
    "infura": "Ethereum, other EVM chains and Solana wallets (developer.metamask.io, Infura API key)",
    "plaid": "Banks, cards, loans and brokerages (dashboard.plaid.com, Developers > Keys)",
    "openai": "Suggested payees and categories (platform.openai.com, API keys)",
}


def _ask(question, default=None, check=None):
    while True:
        value = input(f"{question}{f' [{default}]' if default else ''}: ").strip() or (default or "")
        try:
            return check(value) if check else value
        except ValueError as error:
            print(f"  {error}")


def _yes(question):
    return input(f"{question} [y/N]: ").strip().lower() in ("y", "yes")


def _name(value):
    if not value or len(value) > 80:
        raise ValueError("Enter 1 to 80 characters.")
    return value


def _one_of(*options):
    def check(value):
        if value.lower() not in options:
            raise ValueError(f"Enter one of: {', '.join(options)}.")
        return value.lower()
    return check


def _ask_accounts(whose):
    out = []
    while _yes(f"Add {'an' if not out else 'another'} account of {whose}? (skip those you will connect to your bank)"):
        account = {"name": _ask("  Its name", check=_name), "kind": _ask("  Kind", "bank", _one_of(*ACCOUNT_KINDS))}
        balance = _ask("  Balance today in dollars, or what is owed (Enter to skip)").replace("$", "").replace(",", "")
        if balance:
            account["balance"] = balance
        out.append(account)
    return out


def interview():
    """The answers, asked one at a time; everything but the name can be skipped."""
    print("Only your name is needed; press Enter to skip the rest. Nothing leaves this computer.\n")
    data = {"name": _ask("Your name, or your household's", check=_name)}
    data["accounts"] = _ask_accounts(data["name"])
    data["companies"] = []
    while _yes(f"Do you have {'a' if not data['companies'] else 'another'} company you control?"):
        company = {"name": _ask("  Its name", check=_name),
                   "kind": _ask("  Kind", "company", _one_of("company", "s_corp")),
                   "basis": _ask("  Books on a cash or accrual basis", "cash", _one_of("cash", "accrual")),
                   "fiscal_year_start": _ask("  Fiscal year starts (MM-DD)", "01-01"),
                   "ownership_percent": _ask("  Your share, percent", "100").rstrip("%")}
        company["accounts"] = _ask_accounts(company["name"])
        data["companies"].append(company)
    return data


def run(args, config):
    if args.example:
        return print(json.dumps(EXAMPLE, indent=2))
    if args.schema:
        return print(json.dumps(SetupAnswers.model_json_schema(), indent=2))
    service = SetupService(config.ledger_path)
    needed = service.status()["needed"]
    if args.status:
        return print(json.dumps({"needed": needed, "ledger": str(config.ledger_path)}))
    if not needed:
        raise SystemExit("This installation already has its books; set-up changes nothing.")
    if args.answers:
        try:
            data = json.loads(sys.stdin.read() if args.answers == "-" else Path(args.answers).read_text())
        except (OSError, ValueError) as error:
            raise SystemExit(f"The answers could not be read as JSON: {type(error).__name__}") from None
    elif sys.stdin.isatty():
        data = interview()
    else:
        raise SystemExit("Give the answers with --answers FILE (see --example and --schema), or run this in a terminal.")
    try:
        answers = parse(data)
        if args.dry_run:
            return print(json.dumps({"dry_run": True, "answers": answers.model_dump()}, indent=2))
        made = service.create(answers, actor="setup")
    except (AlreadySetUp, ValueError) as error:
        raise SystemExit(str(error)) from None
    print(json.dumps({"ledger": str(config.ledger_path), **made}, indent=2))


def _hidden(label):
    if not sys.stdin.isatty():
        raise SystemExit("Keys are typed at a hidden prompt in a terminal; they are never accepted as arguments or piped input.")
    return getpass.getpass(f"{label} (hidden): ").strip()


def keys(args, config):
    """Store a service's API key in the installation's secret store."""
    from ..ledger.api_init import require_ledger
    from ..security.secrets import SecretStoreError, open_secrets
    if args.action == "list":
        for name, use in KEYS.items():
            print(f"{name}\t{use}")
        return
    if args.service not in KEYS:
        raise SystemExit(f"Name a service: {', '.join(KEYS)}")
    require_ledger(config.ledger_path)
    try:
        stores = open_secrets(config)
        if args.service == "plaid":
            from ..feeds.plaid.feed import BankFeed
            BankFeed(config.ledger_path, stores.app).set_keys(_hidden("Plaid client ID"), _hidden("Plaid secret"), args.environment)
        elif args.service == "openai":
            from ..suggest.service import SuggestionService
            SuggestionService(config.ledger_path, stores.app).set_key(_hidden("OpenAI API key"))
        else:
            from ..connections.service import ConnectionsService
            from ..ingestion.credentials import Credentials
            from ..ingestion.repository import IngestionRepository
            ConnectionsService(IngestionRepository(config.ingestion_path), None, None, Credentials(stores.app)).set_key(
                f"chain:{args.service}", _hidden("Infura API key"))
    except (ValueError, RuntimeError) as error:
        raise SystemExit(str(error)) from None
    print(f"Saved the {args.service} key in the secret store.")
