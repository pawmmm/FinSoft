"""Connections: public data services — blockchain transaction history for wallets, and daily prices for
assets. (Institution accounts — banks, cards, loans, brokerages and exchanges — connect through Plaid, see
``feeds/plaid``.) Listed per book: a blockchain service with the book's accounts, a price feed with the book's coins, and keyed
services not used yet (so their key can be set).

Each connection lists what relies on it: the accounts whose transaction history comes from it, and
the assets whose prices it supplies. File imports are not connections (nothing is actively connected) and are left out.
"""

import re
from collections import defaultdict

from ..ingestion.credentials import validate_secret
from ..ingestion.domain import IngestionError
from ..ledger.assets import display
from ..security.secrets import SecretStoreError
from .keys import KEY_PATTERN, fragment

INSTITUTION_PROVIDERS = {"plaid": "Plaid"}
BLOCKCHAIN_PROVIDERS = {
    "infura": "Infura", "cryptoapis": "Crypto APIs", "utxo": "Bitcoin-family explorers",
    "cosmos": "Cosmos archives", "cardano": "Koios (Cardano)", "algorand": "Algorand indexer",
    "thorchain": "THORChain", "hyperliquid": "Hyperliquid", "tezos": "TzKT (Tezos)",
    "evm_public": "Public EVM explorers", "blockchair": "Blockchair", "getblock": "GetBlock",
    "publicnode": "PublicNode", "blockscout_pro": "Blockscout Pro",
}
SYNCS_THROUGH = {"solana": "infura"}            # providers whose sources run on another service's key
KEYED = {"infura", "cryptoapis", "blockchair", "getblock", "publicnode", "blockscout_pro", "plaid"}
OFFERED = ("infura",)                           # listed before first use, so a new installation can enter its key
# price feeds named in the ledger's price tables; CoinGecko needs a key
PRICE_FEEDS = {"Coinbase": "Coinbase market data", "Kraken": "Kraken market data",
               "Binance.US": "Binance.US market data", "DefiLlama": "DefiLlama", "CoinGecko": "CoinGecko"}
PRICE_KEYED = {"CoinGecko"}
COINGECKO_DEFAULT = {"service": "org.finsoft.local.prices", "account": "coingecko"}


def _slug(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


class ConnectionsService:
    def __init__(self, ingestion_repository, ledger, books, keychain, price_keys=None, price_store=None, on_key=None):
        """``ledger``: ``ledger.read.LedgerFile``; ``books``: BooksService (account → book); ``keychain``: the
        sync credentials (credential id → secret); ``price_keys``: {feed: {service, account}} where a price
        feed's key is kept, or a function returning it (the ledger's ``price_keys`` setting); ``price_store``:
        the secret store holding those keys; ``on_key``: called with the credential id once a sync service has its key."""
        self.repo, self.ledger, self.books, self.keychain = ingestion_repository, ledger, books, keychain
        self._price_keys = price_keys
        self.store, self.on_key = price_store, on_key

    @property
    def price_keys(self):
        configured = self._price_keys() if callable(self._price_keys) else self._price_keys
        return {"CoinGecko": COINGECKO_DEFAULT, **(configured or {})}

    # ---- reading ---------------------------------------------------------------------------
    def _ledger(self, owners=None):
        """Crypto accounts by address and name, price feeds by coin (``owners``: only coins their accounts hold), and
        each entity's book (from the ledger)."""
        db = self.ledger.connect()
        try:
            held = None
            if owners is not None:
                marks = ",".join("?" * len(owners))
                held = {r[0] for r in db.execute(
                    f"SELECT DISTINCT l.asset_id FROM lines l JOIN accounts a ON a.id = l.account_id "
                    f"WHERE a.entity_id IN ({marks}) AND l.asset_id IS NOT NULL", sorted(owners))}
            accounts = {r["id"]: {"id": r["id"], "name": r["name"], "owner": r["entity_id"]} for r in db.execute(
                "SELECT id, name, entity_id FROM accounts WHERE is_financial = 1 AND subtype LIKE 'crypto%'")}
            by_address = defaultdict(set)
            for account, address in db.execute("SELECT account_id, address FROM account_addresses"):
                if account in accounts:
                    by_address[address.lower()].add(account)
            feeds = defaultdict(set)
            for coin, source in db.execute("SELECT DISTINCT asset_id, source FROM prices WHERE grade IN ('market', 'valuation')"):
                if held is not None and coin not in held:
                    continue
                for feed in re.sub(r"\s*\(.*\)$", "", source).split("+"):
                    if feed.strip() in PRICE_FEEDS:
                        feeds[feed.strip()].add(coin)
        finally:
            db.close()
        book_of = {}
        for book in self.books.books():
            for owner in book["owners"]:
                book_of.setdefault(owner, book["id"])
        return accounts, by_address, feeds, book_of

    def _key(self, credential):
        if credential is None or credential["provider"] not in KEYED:
            return {"required": False, "configured": True, "fragment": None}
        value = None
        if credential["configured"]:
            try:
                value = (self.keychain.get(credential["id"]) or {}).get("api_key")
            except IngestionError:
                value = None
        return {"required": True, "configured": bool(credential["configured"]), "fragment": fragment(value)}

    def _price_key(self, feed):
        if feed not in PRICE_KEYED:
            return {"required": False, "configured": True, "fragment": None}
        where = self.price_keys[feed]
        try:
            value = self.store.get(where["service"], where["account"]) if self.store else None
        except SecretStoreError:
            value = None
        return {"required": True, "configured": bool(value), "fragment": fragment(value)}

    def list(self, book=None):
        """``book``: only the accounts of that book's owners (unknown book: KeyError)."""
        owners = None
        if book is not None:
            found = next((b for b in self.books.books() if b["id"] == book), None)
            if found is None:
                raise KeyError(book)
            owners = set(found["owners"])
        accounts, by_address, feeds, book_of = self._ledger(owners)
        credentials = {c["id"]: c for c in self.repo.credentials()}
        history = defaultdict(dict)          # connection provider → {key: account entry}
        credential_of = {}
        for source in self.repo.sources():
            service = SYNCS_THROUGH.get(source["provider"], source["provider"])
            if service not in BLOCKCHAIN_PROVIDERS and service not in INSTITUTION_PROVIDERS:
                continue
            credential_of.setdefault(service, source["credential_id"])
            config = source["config"]
            identifiers = [config.get(k) for k in ("address", "xpub") if config.get(k)]
            if not identifiers:
                continue                     # evidence captures (funding proofs), not an account's history
            matched = set().union(*(by_address.get(i.lower(), set()) for i in identifiers))
            wallet = source["label"].split(" · ")[0]
            if not matched:
                matched = {a["id"] for a in accounts.values() if a["name"] == wallet}
            history.setdefault(service, {})
            for account_id in matched:
                a = accounts[account_id]
                if owners is None or a["owner"] in owners:
                    history[service][account_id] = {"id": account_id, "name": a["name"], "book": book_of.get(a["owner"])}
            if not matched and owners is None:  # a synced wallet the ledger has no account for (no activity)
                history[service].setdefault(f"label:{wallet}", {"id": None, "name": wallet, "book": None})
        for c in credentials.values():       # keyed services with no sources yet
            if c["provider"] in KEYED and c["provider"] in BLOCKCHAIN_PROVIDERS:
                credential_of.setdefault(c["provider"], c["id"])
        for provider in OFFERED:             # a new installation has no credential yet: its key can be entered here
            credential_of.setdefault(provider, None)
        public = []
        for service in sorted(set(history) | set(credential_of), key=lambda s: (not history.get(s), s)):
            if service in INSTITUTION_PROVIDERS:
                continue
            if owners is not None and not history.get(service) and service in history:
                continue                     # used only by other books' accounts
            entry = {
                "id": f"{'institution' if service in INSTITUTION_PROVIDERS else 'chain'}:{service}",
                "name": INSTITUTION_PROVIDERS.get(service) or BLOCKCHAIN_PROVIDERS[service],
                "kind": "institution" if service in INSTITUTION_PROVIDERS else "blockchain",
                "key": self._key(credentials.get(credential_of.get(service)) or {"provider": service, "configured": 0}),
                "history": sorted(history[service].values(), key=lambda a: a["name"].lower()),
                "prices": [],
            }
            public.append(entry)
        for feed in PRICE_FEEDS:
            coins = feeds.get(feed)
            if not coins:
                continue
            public.append({
                "id": f"prices:{_slug(feed)}", "name": PRICE_FEEDS[feed], "kind": "prices",
                "key": self._price_key(feed), "history": [],
                "prices": sorted(({"coin": c, "ticker": (display(c) or (c, None))[0]} for c in coins),
                                 key=lambda p: p["ticker"]),
            })
        return {"categories": [{"id": "public", "name": "Public data", "connections": public}]}

    # ---- writing ---------------------------------------------------------------------------
    def set_key(self, connection_id, value):
        """Store a new API key for a keyed connection; returns the connection's key fragment."""
        value = (value or "").strip()
        kind, _, name = connection_id.partition(":")
        if kind == "prices":
            feed = next((f for f in PRICE_FEEDS if _slug(f) == name), None)
            if feed is None:
                raise KeyError(connection_id)
            if feed not in PRICE_KEYED:
                raise ValueError("This connection is public and has no key")
            where = self.price_keys[feed]
            if not KEY_PATTERN.fullmatch(value):
                raise ValueError("Enter the API key alone: letters, digits, '-', '_' or '.'")
            try:
                self.store.set(where["service"], where["account"], value)
            except SecretStoreError as error:
                raise RuntimeError(error.message) from None
            return self._price_key(feed)
        if kind not in ("chain", "institution"):
            raise KeyError(connection_id)
        if name not in KEYED:
            if name in BLOCKCHAIN_PROVIDERS or name in INSTITUTION_PROVIDERS:
                raise ValueError("This connection is public and has no key")
            raise KeyError(connection_id)
        if not KEY_PATTERN.fullmatch(value):
            raise ValueError("Enter the API key alone: letters, digits, '-', '_' or '.'")
        credential = next((c for c in self.repo.credentials() if c["provider"] == name), None)
        for source in self.repo.sources():   # the credential the connection's sources use, if any
            if SYNCS_THROUGH.get(source["provider"], source["provider"]) == name:
                credential = next(c for c in self.repo.credentials() if c["id"] == source["credential_id"])
                break
        if name not in BLOCKCHAIN_PROVIDERS:
            raise KeyError(connection_id)    # Plaid's keys are set with the banks (feeds/plaid)
        try:
            secret = validate_secret(name, {"api_key": value})
        except IngestionError as error:
            raise ValueError(error.message) from None
        if credential is None:               # the first key of this service in this installation
            credential = self.repo.add_credential(BLOCKCHAIN_PROVIDERS[name], name)
        try:
            self.keychain.set(credential["id"], secret)
        except IngestionError as error:
            raise RuntimeError(error.message) from None
        self.repo.configured(credential["id"])
        if self.on_key:
            self.on_key(credential["id"])
        return self._key(dict(credential, configured=1))
