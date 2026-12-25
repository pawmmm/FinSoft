"""The feed engine: new synced transactions → rules or questions → ledger entries.

For every sync source (a wallet's chain history) it reads the records added since its cursor, decodes
each new transaction into the account's movements and then:

- **before the account's feed start** (imported accounts: the import's last on-chain transaction) — already
  covered by the import; one not found in the ledger is kept as ``before_start`` for review, never posted;
- **already in the ledger** (same transaction hash) — ``covered``; nothing is posted twice;
- **classified by a rule** — posted: transfers between the owner's accounts (lots carried; owner →
  company as a contribution, company → owner as a distribution), network fees, receipts and payments
  of a counterparty the owner already answered "always" for, receipts named by an income rule;
- **anything else** — a question; only the answer posts it.

Two companies keep separate books: a wallet of one is not "the owner's account" to the other. Each book
files its own side (a payment out of one, a receipt into the other), and the books connect only through a
bill and its payment — never an automatic due from / due to.

Disposals relieve lots by the account's standing method (``lots.py``); every entry, relief and answer is
in the audit log.
"""

import json
from collections import defaultdict
from datetime import date
from decimal import Decimal

from ..ledger import store
from ..ledger.read import Asset, Prices
from ..ledger.store import Entry, Ledger, LedgerError, Line, Payees, exact, new_id, now, separate_books, system_account
from . import lots as L
from .chains import decode
from .history import check_address
from .model import Movement, Tx, family

ZERO = Decimal(0)
CHAIN_PROVIDERS = {"infura", "evm_public", "solana", "utxo", "blockchair", "cryptoapis", "cardano", "algorand", "cosmos",
                   "thorchain", "hyperliquid", "tezos"}
ANSWERS = {
    "unknown_outflow": ("my_account", "payment", "gambling", "ignore"),
    "unknown_inflow": ("my_account", "income", "ignore"),
    "complex": ("trade", "ignore"),
    "unknown_token": ("spam", "keep"),
    "value_needed": ("value", "ignore"),
}
DUST_USD = "1"                     # default: a receipt of a known asset worth less is income (ledger setting dust_income_usd)


def q(value):
    return Decimal(str(value))


class FeedEngine:
    def __init__(self, ledger_path, sync_path, actor="feed", on_new_account=None):
        """``on_new_account(account_id, network, address)``: start a full-history sync for an account the
        owner just named as theirs (the app wires it to the sync service)."""
        self.ledger_path, self.sync_path, self.actor = ledger_path, sync_path, actor
        self.on_new_account = on_new_account
        self._idle = None      # (sync store high-water marks, ledger revision) of the last run that found nothing to do

    # ---- connections ------------------------------------------------------------------------------
    def _open(self):
        db = store.connect(self.ledger_path)
        store.migrate(db)
        return db

    def _sync(self):
        import sqlite3
        # read-only by query_only: a 'mode=ro' open cannot create a WAL database's shared-memory index
        db = sqlite3.connect(self.sync_path, timeout=30)
        db.execute("PRAGMA query_only = ON")
        db.row_factory = sqlite3.Row
        return db

    # ---- reference data ---------------------------------------------------------------------------
    def _decimals(self):
        """Token decimals the sync store has seen: {(network, contract): decimals}."""
        out = {}
        sync = self._sync()
        try:
            for network, contract, decimals in sync.execute(
                    "SELECT json_extract(record_json, '$.network'), lower(json_extract(record_json, '$.contract')), "
                    "json_extract(record_json, '$.decimals') FROM records WHERE family = 'evm_token_metadata'"):
                if network and contract and decimals is not None:
                    out[(network, contract)] = int(decimals)
            for config, contract, decimals in sync.execute(
                    "SELECT s.config_json, lower(json_extract(r.record_json, '$.token.address_hash')), json_extract(r.record_json, '$.token.decimals') "
                    "FROM records r JOIN sources s ON s.id = r.source_id WHERE r.family = 'evm_index_token'"):
                if contract and decimals is not None:
                    out.setdefault((json.loads(config).get("network"), contract), int(decimals))
        finally:
            sync.close()
        return out

    def _context(self, db):
        ctx = {"decimals": self._decimals()}
        ctx["addresses"] = defaultdict(set)        # (family, address) → account ids
        ctx["account_addresses"] = defaultdict(set)  # (account, family) → addresses
        ctx["network_addresses"] = defaultdict(set)  # (network, address) → account ids (an EVM address can be a
        for account, network, address in db.execute("SELECT account_id, network, address FROM account_addresses"):
            key = address.lower() if family(network) == "evm" else address      # different account on each chain)
            ctx["addresses"][(family(network), key)].add(account)
            ctx["account_addresses"][(account, family(network))].add(key)
            ctx["network_addresses"][(network, key)].add(account)
        ctx["accounts"] = {r["id"]: dict(r) for r in db.execute(
            "SELECT a.id, a.name, a.entity_id, a.custody, a.subtype, a.type, e.kind AS entity_kind, e.name AS entity_name "
            "FROM accounts a JOIN entities e ON e.id = a.entity_id")}
        ctx["tokens"] = {}                          # token id → (asset id, 'whole'|'base')
        for token, asset in db.execute("SELECT DISTINCT token_id, asset_id FROM lines WHERE token_id LIKE '%:%' AND asset_id IS NOT NULL"):
            ctx["tokens"][token.lower()] = (asset, "base" if asset.lower() == token.lower() else "whole")
        for (asset_id,) in db.execute("SELECT id FROM assets WHERE id LIKE '%-base:%' OR id LIKE 'erc721:%'"):
            ctx["tokens"].setdefault(asset_id.lower(), (asset_id, "base"))
        ctx["rules"] = [dict(r, params=json.loads(r["params"])) for r in db.execute("SELECT * FROM rules ORDER BY effective_from")]
        # account rules (Rules page): everything a wallet spends goes to one category, ahead of other rules
        ctx["account_rules"] = {r["params"]["account_id"]: r["params"] for r in ctx["rules"] if r["kind"] == "bank_account"}
        for r in ctx["rules"]:
            if r["kind"] == "token":
                ctx["tokens"][r["params"]["token"].lower()] = (None, "spam") if r["params"].get("spam") else (
                    r["params"]["asset_id"], r["params"].get("units", "base"))
                if r["params"].get("decimals") is not None:
                    network, contract = r["params"]["token"].lower().split(":")[1:3]
                    ctx["decimals"][(network, contract)] = int(r["params"]["decimals"])
        ctx["assets"] = {r["id"]: Asset(r["id"], r["kind"], r["symbol"], r["name"]) for r in db.execute("SELECT id, kind, symbol, name FROM assets")}
        ctx["prices"] = Prices(db.execute("SELECT asset_id, at, price, source, grade FROM prices"))
        feed = json.loads((db.execute("SELECT value FROM settings WHERE name = 'feed'").fetchone() or ["{}"])[0])
        if "start" not in feed:
            start = db.execute("SELECT max(coalesce(occurred_at, occurred_on)) FROM entries WHERE origin LIKE 'seed:%' AND tx_hash IS NOT NULL").fetchone()[0]
            feed = {**feed, "start": _z(start) if start else None, "accounts": feed.get("accounts", {})}
            db.execute("INSERT INTO settings VALUES ('feed', ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value", (json.dumps(feed),))
            Ledger(db, self.actor).log("setting", "feed", {"start": feed["start"], "why": "imported accounts: the import's last on-chain transaction"})
        ctx["feed"] = feed
        dust = db.execute("SELECT value FROM settings WHERE name = 'dust_income_usd'").fetchone()
        ctx["dust"] = Decimal(json.loads(dust[0]) if dust else DUST_USD)
        return ctx

    def _start_of(self, ctx, account_id):
        """Feed start of an account: None = full history (accounts the owner added since)."""
        value = ctx["feed"].get("accounts", {}).get(account_id, "seed")
        return ctx["feed"]["start"] if value == "seed" else value

    # ---- reading the sync store ------------------------------------------------------------------
    def _sources(self, sync, ctx):
        out = []
        for s in sync.execute("SELECT id, label, provider, config_json FROM sources"):
            if s["provider"] not in CHAIN_PROVIDERS:
                continue
            config = json.loads(s["config_json"])
            network = config.get("network") or {"solana": "solana", "hyperliquid": "hyperliquid", "tezos": "tezos",
                                                 "algorand": "algorand", "cardano": "cardano"}.get(s["provider"], s["provider"])
            fam = family(network)
            identifiers = [config.get(k) for k in ("address", "xpub") if config.get(k)]
            accounts = set()
            for ident in identifiers:
                accounts |= ctx["addresses"].get((fam, ident.lower() if fam == "evm" else ident), set())
            if len(accounts) > 1:                    # one EVM address, a different account on each chain: this chain's
                accounts = self._on_network(ctx, network, identifiers, accounts)
            if not accounts:                         # by name: a key's source, or an account with no address recorded
                wallet = s["label"].split(" · ")[0]
                accounts = {a for a, x in ctx["accounts"].items() if x["name"] == wallet and x["subtype"] and x["subtype"].startswith("crypto")
                            and (config.get("xpub") or not ctx["account_addresses"].get((a, fam)))}
            if len(accounts) != 1:
                continue                             # evidence captures and wallets the ledger has no account for
            account = accounts.pop()
            if ctx["accounts"][account]["subtype"] == "crypto_exchange":
                continue                             # an exchange is followed through its institution, not its deposit addresses
            mine = set(ctx["account_addresses"].get((account, fam), set()))
            mine |= {i.lower() if fam == "evm" else i for i in identifiers if not i.startswith(("xpub", "ypub", "zpub", "Ltub", "Mtub"))}
            for (address,) in sync.execute("SELECT json_extract(record_json, '$.address') FROM records WHERE source_id = ? AND "
                                           "family IN ('utxo_address', 'utxo_derived_address', 'solana_scanned_address')", (s["id"],)):
                if address:
                    mine.add(address)
            out.append({"id": s["id"], "records": s["id"], "network": network, "account": account, "mine": mine})
        return out

    @staticmethod
    def _group_pairs(sync):
        """(member source, group source) of every token log-discovery group: the group's discovery keeps every
        member's logs under the group's own source."""
        pairs = []
        for holder, plan in sync.execute("SELECT source_id, plan_json FROM jobs WHERE mode = 'discover_tokens' ORDER BY created_at"):
            try:
                wallets = json.loads(plan).get("token_wallets") or []
            except ValueError:
                continue
            for w in wallets:
                pair = (w.get("source_id"), holder)
                if pair[0] and pair[0] != holder and pair not in pairs:
                    pairs.append(pair)
        return pairs

    def _group_sources(self, sync, sources):
        """Each member wallet of a log-discovery group also reads the group's source, for the transactions whose logs
        name one of its addresses (its own cursor, ``<member>@<group source>``), so a receipt the group found reaches
        every member's account, not only the account of the wallet the group was started from."""
        mapped = {s["id"]: s for s in sources}
        return [{**mapped[member], "id": f"{member}@{holder}", "records": holder}
                for member, holder in self._group_pairs(sync) if member in mapped and family(mapped[member]["network"]) == "evm"]

    def _new_transactions(self, sync, source, after):
        hashes, last = [], after
        if source["records"] == source["id"]:
            for rowid, tx_hash in sync.execute("SELECT rowid, tx_hash FROM records WHERE source_id = ? AND rowid > ? ORDER BY rowid",
                                               (source["id"], after)):
                last = rowid
                if tx_hash and tx_hash not in hashes:
                    hashes.append(tx_hash)
        else:                                       # a group's source: only the transactions whose logs name this wallet
            last = sync.execute("SELECT coalesce(max(rowid), ?) FROM records WHERE source_id = ? AND rowid > ?",
                                (after, source["records"], after)).fetchone()[0]
            topics = sorted("0x" + "0" * 24 + a[2:].lower() for a in source["mine"] if len(a) == 42 and a.startswith("0x"))
            if topics:
                marks = ",".join("?" * len(topics))
                hashes = [h for (h,) in sync.execute(
                    "SELECT tx_hash FROM records WHERE source_id = ? AND rowid > ? AND rowid <= ? AND family = 'evm_log' AND tx_hash IS NOT NULL AND ("
                    + " OR ".join(f"lower(json_extract(record_json, '$.topics[{i}]')) IN ({marks})" for i in (1, 2, 3))
                    + ") GROUP BY tx_hash ORDER BY min(rowid)", (source["records"], after, last, *topics * 3))]
        for tx_hash in hashes:
            yield self._read(sync, source, tx_hash)
        self._last = last

    @staticmethod
    def _records(sync, source, tx_hash):
        return [(f, json.loads(v)) for f, v in sync.execute(
            "SELECT family, record_json FROM records WHERE source_id = ? AND tx_hash = ? ORDER BY rowid", (source["records"], tx_hash))]

    def _read(self, sync, source, tx_hash):
        """The account's side of one transaction. When this source only knows that the transaction exists (a nonce
        search or an index names it), its details may already be stored under another source of the same chain, e.g.
        the wallet whose log discovery found it: a transaction reads the same whoever fetched it."""
        def read(records):
            return decode(records, source["network"], source["mine"], source["account"], source["id"], tx_hash)
        own = self._records(sync, source, tx_hash)
        tx = read(own)
        if tx.kind != "incomplete" or family(source["network"]) != "evm":
            return tx
        have = {f for f, _ in own}
        for (holder,) in sync.execute(
                "SELECT id FROM sources WHERE id != ? AND json_extract(config_json, '$.network') = ? AND "
                "id NOT IN (SELECT source_id FROM jobs WHERE status IN ('queued', 'running')) ORDER BY created_at, id",
                (source["records"], source["network"])).fetchall():
            rest = self._records(sync, {"records": holder}, tx_hash)
            if {"evm_transaction", "evm_receipt"} <= {f for f, _ in rest}:      # movements and fee, never half of it
                whole = read(own + [(f, v) for f, v in rest if f not in have])
                if whole.kind != "incomplete":
                    return whole
        return tx

    # ---- running ------------------------------------------------------------------------------------
    def run(self, dry_run=False):
        """Process everything new. Returns counts by outcome. ``dry_run`` decides but writes nothing."""
        db, sync = self._open(), self._sync()
        counts = defaultdict(int)
        try:
            cursors = dict(db.execute("SELECT source_id, last_rowid FROM feed_cursors"))
            newest = dict(sync.execute("SELECT source_id, max(rowid) FROM records GROUP BY source_id"))
            waiting = db.execute("SELECT count(*) FROM feed_items WHERE status = 'incomplete'").fetchone()[0]
            waiting += db.execute("SELECT count(*) FROM questions WHERE status = 'open' AND origin = 'feed' AND "
                                  "kind IN ('unknown_inflow', 'unknown_outflow')").fetchone()[0]
            behind = [newest.get(holder, 0) > cursors.get(f"{member}@{holder}", 0)       # a member wallet read by the feed
                      for member, holder in self._group_pairs(sync) if member in cursors]  # whose group found more
            if not waiting and not any(behind) and all(cursors.get(source, 0) >= top for source, top in newest.items()):
                return {}                           # nothing synced since the last run
            # sources the feed does not read (evidence captures, exchange deposit addresses, wallets with no account) keep
            # their cursors behind: when neither the sync store nor the ledger changed since a run that found nothing, skip
            revision = db.execute("SELECT coalesce(max(id), 0) FROM audit_log").fetchone()[0]
            if not waiting and self._idle == (newest, revision):
                return {}
            ctx = self._context(db)
            busy = {r[0] for r in sync.execute("SELECT DISTINCT source_id FROM jobs WHERE status IN ('queued', 'running')")}
            sources = self._sources(sync, ctx)
            for source in sources + self._group_sources(sync, sources):
                if source["records"] in busy:
                    counts["source_syncing"] += 1     # read once its sync has finished, so a transaction is whole
                    continue
                for (tx_hash,) in db.execute("SELECT tx_hash FROM feed_items WHERE source_id = ? AND status = 'incomplete'",
                                             (source["id"],)).fetchall():
                    tx = self._read(sync, source, tx_hash)
                    if tx.kind != "incomplete":
                        counts[self._take(db, ctx, tx, dry_run, retry=True)] += 1
                cursor = (db.execute("SELECT last_rowid FROM feed_cursors WHERE source_id = ?", (source["id"],)).fetchone() or [0])[0]
                self._last = cursor
                for tx in self._new_transactions(sync, source, cursor):
                    outcome = self._take(db, ctx, tx, dry_run)
                    if outcome != "seen":
                        counts[outcome] += 1
                if not dry_run:
                    db.execute("INSERT INTO feed_cursors VALUES (?,?,?) ON CONFLICT(source_id) DO UPDATE SET last_rowid = excluded.last_rowid, "
                               "updated_at = excluded.updated_at", (source["id"], self._last, now()))
                    db.commit()
            if not dry_run:
                for outcome in self._recheck_open(db, ctx):
                    counts[outcome] += 1
            if dry_run:
                db.rollback()
            elif set(counts) - {"source_syncing"}:
                Ledger(db, self.actor).log("feed_run", None, dict(counts))
                db.commit()
            else:
                db.commit()                         # cursors only: a run that changed nothing is not logged, so the ledger's
                if not counts:                      # revision (and every cached book view) stays as it was
                    self._idle = (newest, revision)
            return dict(counts)
        finally:
            db.close()
            sync.close()

    def _take(self, db, ctx, tx, dry_run, retry=False):
        if not retry and db.execute("SELECT 1 FROM feed_items WHERE network = ? AND tx_hash = ? AND account_id = ?",
                                    (tx.network, tx.tx_hash, tx.account_id)).fetchone():
            return "seen"
        if tx.kind == "incomplete":                 # read again when the rest of its records arrive
            return self._item(db, tx, "incomplete", tx.note)
        if tx.kind == "unsupported":                # listed on Sources, never a question
            return self._item(db, tx, "unsupported", tx.note)
        start = self._start_of(ctx, tx.account_id)
        mine = ctx["accounts"][tx.account_id]
        in_ledger = any(not separate_books(mine["entity_kind"], mine["entity_id"], kind, entity) for entity, kind in db.execute(
            "SELECT DISTINCT a.entity_id, n.kind FROM entries e JOIN lines l ON l.entry_id = e.id JOIN accounts a ON a.id = l.account_id "
            "JOIN entities n ON n.id = a.entity_id WHERE e.tx_hash IN (?, ?) AND e.status = 'posted'",
            (tx.tx_hash, tx.tx_hash.lower())))      # another company's side of the transaction is not this book's
        before = bool(start) and (not tx.occurred_at or tx.occurred_at <= start)
        if in_ledger:
            return "covered" if before and not retry else self._item(db, tx, "covered", "already in the ledger")
        if not tx.occurred_at:
            return self._item(db, tx, "ignored", "evidence records without a dated transaction")
        if before:
            moves, _ = self._resolve(ctx, tx)
            if not any(m.role == "principal" for m in moves):       # approvals, spam, others' activity
                if retry:                              # settle the item that waited, or every run would read it again
                    return self._item(db, tx, "ignored", "before the feed start, no movement of a known asset")
                return "before_start_no_value"
            return self._item(db, tx, "before_start", "before the feed start and not found in the ledger")
        if dry_run:
            decision = self._decide(db, ctx, tx)
            return "would_" + decision[0]
        return self._apply(db, ctx, tx)

    def _recheck_open(self, db, ctx):
        """Open questions a rule now settles (a new "always" answer, the dust rule): post them and close the question."""
        out = []
        for q in db.execute("SELECT id, payload FROM questions WHERE status = 'open' AND origin = 'feed' AND "
                            "kind IN ('unknown_inflow', 'unknown_outflow')").fetchall():
            tx = _tx(json.loads(q["payload"])["tx"])
            outcome, plan = self._decide(db, ctx, tx)
            if outcome != "post":
                continue
            db.execute("SAVEPOINT recheck")
            try:
                entry_id = self._post(db, ctx, tx, plan)
                db.execute("RELEASE recheck")
            except (NeedsValue, LedgerError):
                db.execute("ROLLBACK TO recheck")
                db.execute("RELEASE recheck")
                continue
            self._item(db, tx, "posted", "rule (after the question was asked)", entry_id=entry_id, question_id=q["id"])
            db.execute("UPDATE questions SET status = 'answered', answer = ?, entry_id = ?, answered_at = ? WHERE id = ?",
                       (json.dumps({"action": "rule", "why": "a rule settles it"}), entry_id, now(), q["id"]))
            out.append("settled_by_rule")
        return out

    def _item(self, db, tx, status, reason, entry_id=None, question_id=None):
        db.execute("INSERT INTO feed_items (id, network, tx_hash, account_id, source_id, occurred_at, payload, status, reason, entry_id, "
                   "question_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(network, tx_hash, account_id) DO UPDATE SET "
                   "status = excluded.status, reason = excluded.reason, entry_id = excluded.entry_id, question_id = excluded.question_id, "
                   "payload = excluded.payload, occurred_at = excluded.occurred_at",
                   (new_id("f"), tx.network, tx.tx_hash, tx.account_id, tx.source_id, tx.occurred_at or "", json.dumps(tx.payload()),
                    status, reason, entry_id, question_id, now()))
        return status

    # ---- classification ------------------------------------------------------------------------------
    def _resolve(self, ctx, tx):
        """Map token contracts to ledger assets. Returns (movements, unknown tokens); spam is dropped."""
        moves, unknown = [], []
        for m in tx.movements:
            if m.token and m.asset == m.token:
                known = ctx["tokens"].get(m.token.lower())
                if known is None:
                    unknown.append(m)
                    continue
                asset, units = known
                if units == "spam":
                    continue
                quantity = m.quantity
                if m.units == "base" and units == "whole":
                    network, contract = m.token.lower().split(":")[1:3]
                    decimals = ctx["decimals"].get((network, contract))
                    if decimals is None:
                        unknown.append(m)              # cannot tell the amount without the token's decimals
                        continue
                    quantity = m.quantity / (Decimal(10) ** decimals)
                moves.append(Movement(asset, quantity, m.role, m.counterparty, m.token, units))
            else:
                moves.append(m)
        return moves, unknown

    def _own(self, ctx, tx, address):
        if not address:
            return set()
        fam = family(tx.network)
        found = ctx["addresses"].get((fam, address.lower() if fam == "evm" else address), set()) - {tx.account_id}
        if len(found) > 1:                           # the address is a different account on each chain: this chain's
            found = self._on_network(ctx, tx.network, [address], found) - {tx.account_id}
        return {a for a in found if not self._separate(ctx, tx.account_id, a)}

    @staticmethod
    def _on_network(ctx, network, identifiers, accounts):
        """Of several accounts that share an address within a chain family, those recorded for this very chain;
        all of them when the address is not recorded for it (still ambiguous: never guessed)."""
        fam = family(network)
        exact = set()
        for ident in identifiers:
            exact |= ctx["network_addresses"].get((network, ident.lower() if fam == "evm" else ident), set())
        return (exact & accounts) or accounts

    def _separate(self, ctx, account_a, account_b):
        """Whether the two accounts are in two companies' separate books."""
        a, b = ctx["accounts"].get(account_a), ctx["accounts"].get(account_b)
        return bool(a and b) and separate_books(a["entity_kind"], a["entity_id"], b["entity_kind"], b["entity_id"])

    def _rule(self, ctx, tx, m):
        fam = family(tx.network)
        address = (m.counterparty or "").lower() if fam == "evm" else (m.counterparty or "")
        for r in reversed(ctx["rules"]):
            p = r["params"]
            if r["kind"] == "counterparty" and p.get("entity_id") and p["entity_id"] != ctx["accounts"][tx.account_id]["entity_id"]:
                continue                                       # another book's rule
            if r["kind"] == "counterparty" and address and p.get("family") == fam and p.get("address") == address:
                if (p.get("direction") or ("out" if m.quantity < 0 else "in")) == ("out" if m.quantity < 0 else "in"):
                    return p
            if r["kind"] == "income_receipt" and m.quantity > 0:
                account = ctx["accounts"][tx.account_id]
                coin = ctx["assets"].get(m.asset)
                if p.get("wallet") == account["name"] and coin and (coin.symbol or coin.id) == p.get("coin"):
                    return {"action": "income", "category": p.get("label")}
        return None

    def _dust(self, ctx, m, tx):
        """A receipt of a known, priced asset worth less than the dust limit (income)."""
        asset = ctx["assets"].get(m.asset)
        if asset is None or m.asset.startswith(("erc20-base:", "erc721:", "spl-base:")):
            return False
        price = self._price(ctx, m.asset, tx.occurred_at[:10])
        return price is not None and abs(m.quantity) * price < ctx["dust"]

    def _decide(self, db, ctx, tx, answer=None):
        """(outcome, detail): ('post', plan) | ('question', kind) | ('ignored', reason)."""
        if answer and answer["action"] == "value":
            answer = None                          # a value answer only supplies prices
        moves, unknown = self._resolve(ctx, tx)
        if unknown and not answer:
            return ("question", "unknown_token")
        principal = [m for m in moves if m.role == "principal"]
        fees = [m for m in moves if m.role == "fee"]
        if not principal and not fees:
            return ("ignored", "no movement of this account's assets")
        plan = {"moves": [], "fees": fees}
        if answer and answer["action"] in ("trade",):
            plan["moves"] = [{"m": m, "action": "trade"} for m in principal]
            return ("post", plan)
        for m in principal:
            own = self._own(ctx, tx, m.counterparty)
            if answer and answer["action"] == "my_account":
                if self._separate(ctx, tx.account_id, answer["account_id"]):
                    raise ValueError("That account is in another company's books, and each company keeps its own: "
                                     "file this as a payment or income here")
                own = {answer["account_id"]}
            if len(own) == 1:
                plan["moves"].append({"m": m, "action": "transfer", "other": next(iter(own))})
                continue
            # the account's rule: a spending category files what the wallet sends out, an income category what it receives
            spend = ctx.get("account_rules", {}).get(tx.account_id)
            if not answer and spend and spend.get("mode", "auto") == "auto":
                income = ctx["accounts"].get(spend["category_id"], {}).get("type") == "income"
                if m.quantity < 0 and not income:
                    plan["moves"].append({"m": m, "action": "payment", "rule": {"action": "payment", "category_id": spend["category_id"],
                                                                                "why": "the account's rule"}})
                    continue
                if m.quantity > 0 and income:
                    plan["moves"].append({"m": m, "action": "income", "rule": {"action": "income", "category_id": spend["category_id"],
                                                                               "why": "the account's rule"}})
                    continue
            rule = answer if answer and answer["action"] in ("payment", "gambling", "income") else self._rule(ctx, tx, m)
            if rule and rule.get("action") == "my_account" and rule.get("account_id") \
                    and not self._separate(ctx, tx.account_id, rule["account_id"]):
                plan["moves"].append({"m": m, "action": "transfer", "other": rule["account_id"]})
                continue
            if rule and rule.get("action") in ("payment", "gambling") and m.quantity < 0:
                plan["moves"].append({"m": m, "action": rule["action"], "rule": rule})
                continue
            if rule and rule.get("action") == "income" and m.quantity > 0:
                plan["moves"].append({"m": m, "action": "income", "rule": rule})
                continue
            if m.quantity > 0 and len({x.quantity > 0 for x in principal}) == 1 and self._dust(ctx, m, tx):
                plan["moves"].append({"m": m, "action": "income", "rule": {"action": "income", "dust": True}})
                continue
            signs = {x.quantity > 0 for x in principal}
            return ("question", "complex" if len(signs) == 2 else ("unknown_inflow" if m.quantity > 0 else "unknown_outflow"))
        return ("post", plan)

    def _apply(self, db, ctx, tx, answer=None, question_id=None):
        outcome, detail = self._decide(db, ctx, tx, answer)
        if outcome == "ignored":
            return self._item(db, tx, "ignored", detail)
        if outcome == "question":
            qid = self._ask(db, ctx, tx, detail)
            return self._item(db, tx, "question", detail, question_id=qid)
        db.execute("SAVEPOINT post")
        try:
            entry_id = self._post(db, ctx, tx, detail, answer)
            db.execute("RELEASE post")
        except NeedsValue as missing:
            db.execute("ROLLBACK TO post")
            db.execute("RELEASE post")
            qid = self._ask(db, ctx, tx, "value_needed", {"asset": missing.asset, "day": missing.day})
            return self._item(db, tx, "question", "value_needed", question_id=qid)
        self._item(db, tx, "posted", answer["action"] if answer else "rule", entry_id=entry_id, question_id=question_id)
        return "posted"

    # ---- questions -------------------------------------------------------------------------------------
    def _ask(self, db, ctx, tx, kind, extra=None):
        account = ctx["accounts"][tx.account_id]
        resolved, unknown = self._resolve(ctx, tx)
        shown = resolved + unknown                 # known assets in whole units; unknown tokens as seen
        parts, display = [], []
        for m in shown:
            asset = ctx["assets"].get(m.asset)
            label = (asset.symbol if asset and asset.symbol and ":" not in asset.symbol else m.asset)
            display.append({"asset": m.asset, "label": label, "quantity": store.text(m.quantity), "role": m.role,
                            "counterparty": m.counterparty})
            if m.role == "principal":
                parts.append(f"{'received' if m.quantity > 0 else 'sent'} {store.text(abs(m.quantity))} {label}"
                             + (f" {'from' if m.quantity > 0 else 'to'} {m.counterparty}" if m.counterparty else ""))
        summary = (f"{account['name']}: " + "; ".join(parts)) if parts else f"{account['name']}: {tx.note or 'activity'}"
        payload = {"tx": tx.payload(), "display": display, "options": ANSWERS[kind], **(extra or {})}
        external = f"{tx.network}:{tx.tx_hash}:{tx.account_id}"
        row = db.execute("SELECT id FROM questions WHERE origin = 'feed' AND external_id = ?", (external,)).fetchone()
        if row:
            db.execute("UPDATE questions SET kind = ?, status = 'open', summary = ?, payload = ? WHERE id = ?",
                       (kind, summary, json.dumps(payload), row[0]))
            return row[0]
        qid = new_id("q")
        db.execute("INSERT INTO questions (id, kind, status, account_id, occurred_at, summary, payload, origin, external_id, created_at) "
                   "VALUES (?,?,'open',?,?,?,?,'feed',?,?)", (qid, kind, tx.account_id, tx.occurred_at, summary, json.dumps(payload), external, now()))
        return qid

    def answer(self, question_id, answer, actor="owner"):
        """Apply the owner's answer; returns the question as stored. Raises ValueError for an answer that
        does not fit the question."""
        db = self._open()
        try:
            row = db.execute("SELECT * FROM questions WHERE id = ?", (question_id,)).fetchone()
            if row is None:
                raise KeyError(question_id)
            if row["status"] != "open":
                raise ValueError("This question is already answered")
            action = answer.get("action")
            if action not in ANSWERS.get(row["kind"], ()):
                raise ValueError(f"'{action}' does not answer this question")
            payload = json.loads(row["payload"])
            tx = _tx(payload["tx"])
            ctx = self._context(db)
            self.actor = actor
            entry_id = None
            if action == "ignore":
                self._item(db, tx, "ignored", "the owner chose to ignore it", question_id=question_id)
            elif action in ("spam", "keep"):
                for m in tx.movements:
                    if m.token and m.asset == m.token and m.token.lower() not in ctx["tokens"]:
                        params = {"token": m.token.lower(), "spam": action == "spam"}
                        if action == "keep":
                            network, contract = m.token.lower().split(":")[1:3]
                            decimals = answer.get("decimals", ctx["decimals"].get((network, contract)))
                            symbol = " ".join((answer.get("symbol") or "").split())
                            if decimals is None or not 0 <= int(decimals) <= 36:
                                raise ValueError("Enter the token's decimals (FinSoft has not seen them)")
                            if not symbol:
                                raise ValueError("Enter the token's symbol")
                            asset_id = f"token:{network}:{contract}"
                            db.execute("INSERT OR IGNORE INTO assets (id, kind, symbol, name, network, contract, decimals) VALUES (?, 'crypto', ?, ?, ?, ?, ?)",
                                       (asset_id, symbol, answer.get("name"), network, contract, int(decimals)))
                            params.update(asset_id=asset_id, units="whole", decimals=int(decimals))
                        self._add_rule(db, "token", params, f"{'Spam' if action == 'spam' else 'Kept'} token {m.token}")
                db.execute("UPDATE questions SET status = 'answered', answer = ?, answered_at = ? WHERE id = ?", (json.dumps(answer), now(), question_id))
                Ledger(db, actor).log("answer", question_id, answer)
                db.commit()
                ctx = self._context(db)
                outcome = self._apply(db, ctx, tx)
                db.commit()
                return {"id": question_id, "status": "answered", "outcome": outcome}
            else:
                answer = self._prepare(db, ctx, tx, row, answer)
                ctx = self._context(db)
                self._overrides = {k: Decimal(str(v)) for k, v in (answer.get("prices") or {}).items()}
                outcome, detail = self._decide(db, ctx, tx, answer)
                if outcome != "post":
                    raise ValueError("This answer does not settle the transaction: " + str(detail))
                try:
                    entry_id = self._post(db, ctx, tx, detail, answer, origin="question:" + question_id)
                except NeedsValue as missing:
                    raise ValueError(f"FinSoft has no price for {missing.asset} on {missing.day}; enter its USD price per unit") from None
                finally:
                    self._overrides = {}
                self._item(db, tx, "posted", action, entry_id=entry_id, question_id=question_id)
                if answer.get("always") and action in ("payment", "gambling", "income", "my_account"):
                    for m in tx.movements:
                        if m.role == "principal" and m.counterparty:
                            fam = family(tx.network)
                            self._add_rule(db, "counterparty", {
                                "entity_id": ctx["accounts"][tx.account_id]["entity_id"],
                                "family": fam, "address": m.counterparty.lower() if fam == "evm" else m.counterparty,
                                "direction": "out" if m.quantity < 0 else "in", "action": action,
                                **{k: answer[k] for k in ("category_id", "payee", "account_id") if answer.get(k)}},
                                f"Always: {action} for {m.counterparty}")
            db.execute("UPDATE questions SET status = ?, answer = ?, entry_id = ?, answered_at = ? WHERE id = ?",
                       ("dismissed" if action == "ignore" else "answered", json.dumps(answer), entry_id, now(), question_id))
            Ledger(db, actor).log("answer", question_id, answer)
            db.commit()
            return {"id": question_id, "status": "dismissed" if action == "ignore" else "answered", "entry_id": entry_id}
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def _prepare(self, db, ctx, tx, row, answer):
        """Create what an answer names: a new account of the owner's, a new category."""
        answer = dict(answer)
        entity = ctx["accounts"][tx.account_id]["entity_id"]
        if answer["action"] == "my_account":
            if not answer.get("account_id"):
                name = " ".join((answer.get("new_account") or "").split())
                if not 1 <= len(name) <= 80:
                    raise ValueError("Name the new account (1–80 characters)")
                owner = answer.get("entity_id") or entity
                if db.execute("SELECT 1 FROM accounts WHERE entity_id = ? AND name = ? AND type = 'asset'", (owner, name)).fetchone():
                    raise ValueError("That account name is taken")
                account_id = new_id("a")
                db.execute("INSERT INTO accounts (id, entity_id, type, subtype, name, is_financial, custody, origin, origin_ref, created_at) "
                           "VALUES (?, ?, 'asset', 'crypto_wallet', ?, 1, 'self', 'question', ?, ?)", (account_id, owner, name, row["id"], now()))
                feed = ctx["feed"]
                feed.setdefault("accounts", {})[account_id] = None          # full history
                db.execute("UPDATE settings SET value = ? WHERE name = 'feed'", (json.dumps(feed),))
                Ledger(db, self.actor).log("account_add", account_id, {"name": name, "entity": owner, "from_question": row["id"]})
                answer["account_id"], answer["created"] = account_id, True
            elif answer["account_id"] not in ctx["accounts"]:
                raise ValueError("Unknown account")
            addresses = [m.counterparty for m in tx.movements if m.role == "principal" and m.counterparty]
            for address in addresses:
                fam = family(tx.network)
                db.execute("INSERT OR IGNORE INTO account_addresses VALUES (?,?,?,NULL)",
                           (answer["account_id"], tx.network, address.lower() if fam == "evm" else address))
            if answer.get("created") and addresses and self.on_new_account:
                self._new_accounts = getattr(self, "_new_accounts", []) + [(answer["account_id"], tx.network, addresses[0])]
        if answer["action"] == "payment" and not answer.get("category_id"):
            name = " ".join((answer.get("new_category") or "").split())
            if not name:
                raise ValueError("Choose or name a category")
            found = db.execute("SELECT id FROM accounts WHERE entity_id = ? AND type = 'expense' AND subtype = 'category' AND name = ? "
                               "AND parent_id IS NULL", (entity, name)).fetchone()
            answer["category_id"] = found[0] if found else self._account(db, entity, "expense", "category", name)
        return answer

    def add_wallet(self, entity_id, name, address, networks, actor="owner"):
        """A self-custody wallet the owner adds by its public address: its account, its address on each chain and
        (by ``on_new_account``) a full-history sync per chain. Nothing is posted here:
        what the history holds is classified by the feed like any other wallet's. Returns (account id, the chains
        whose sync could not be started, with why)."""
        name = " ".join((name or "").split())
        if not 1 <= len(name) <= 80:
            raise ValueError("Name the wallet (1–80 characters)")
        address = (address or "").strip()
        networks = list(dict.fromkeys(networks or ()))
        if not networks:
            raise ValueError("Choose at least one chain")
        families = {family(n) for n in networks}
        if len(families) != 1:
            raise ValueError("One address belongs to one kind of chain: add the others as a separate wallet")
        for network in networks:
            check_address(network, address)
        key = address.lower() if families == {"evm"} else address
        db = self._open()
        try:
            if not db.execute("SELECT 1 FROM entities WHERE id = ?", (entity_id,)).fetchone():
                raise KeyError(entity_id)
            if db.execute("SELECT 1 FROM accounts WHERE entity_id = ? AND name = ? AND type = 'asset' AND parent_id IS NULL",
                          (entity_id, name)).fetchone():
                raise ValueError("That account name is taken")
            for account, network, known in db.execute("SELECT account_id, network, address FROM account_addresses"):
                if family(network) in families and (known.lower() if family(network) == "evm" else known) == key:
                    owner = db.execute("SELECT name FROM accounts WHERE id = ?", (account,)).fetchone()
                    raise ValueError(f"This address is already the wallet {owner[0] if owner else account}")
            account_id = new_id("a")
            db.execute("INSERT INTO accounts (id, entity_id, type, subtype, name, is_financial, custody, origin, created_at) "
                       "VALUES (?, ?, 'asset', 'crypto_wallet', ?, 1, 'self', 'manual', ?)", (account_id, entity_id, name, now()))
            db.executemany("INSERT INTO account_addresses VALUES (?,?,?,NULL)", [(account_id, n, key) for n in networks])
            feed = json.loads((db.execute("SELECT value FROM settings WHERE name = 'feed'").fetchone() or ["{}"])[0])
            feed.setdefault("accounts", {})[account_id] = None          # full history
            db.execute("INSERT INTO settings VALUES ('feed', ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                       (json.dumps(feed),))
            Ledger(db, actor).log("account_add", account_id, {"name": name, "entity": entity_id, "wallet": key, "networks": networks})
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
        not_started = []
        for network in networks if self.on_new_account else ():
            try:
                self.on_new_account(account_id, network, key)
            except Exception as error:                     # the account stays; the owner is told why
                not_started.append({"network": network, "error": str(error)})
        return account_id, not_started

    def started_accounts(self):
        """New accounts from answers whose full-history sync should start (and clear the list)."""
        out, self._new_accounts = getattr(self, "_new_accounts", []), []
        return out

    def _add_rule(self, db, kind, params, description):
        db.execute("INSERT INTO rules (id, scope, kind, params, description, effective_from, created_at) VALUES (?, 'global', ?, ?, ?, ?, ?)",
                   (new_id("rule"), kind, json.dumps(params), description, date.today().isoformat(), now()))

    # ---- posting -------------------------------------------------------------------------------------
    def _account(self, db, entity, type_, subtype, name):
        return system_account(db, entity, type_, subtype, name, "feed")

    def _gain_account(self, db, entity, term_, account_id=None):
        subtype, name = L.gain_account(term_, account_id is not None and L.retirement(db, account_id))
        return self._account(db, entity, "income", subtype, name)

    def _price(self, ctx, asset_id, day):
        if asset_id in getattr(self, "_overrides", {}):
            return self._overrides[asset_id]
        asset = ctx["assets"].get(asset_id)
        if asset is None:
            return None
        price, _, _ = ctx["prices"].price(asset, day)
        return price

    def _value(self, ctx, m, day):
        price = self._price(ctx, m.asset, day)
        if price is None:
            raise NeedsValue(m.asset, day)
        return L.money(abs(m.quantity) * price)

    @staticmethod
    def _catch_all(db, entity):
        """The owner's catch-all spending category (e.g. Misc), where a payment with no category given goes; None if none."""
        row = db.execute("SELECT id FROM accounts WHERE entity_id = ? AND type = 'expense' AND catch_all = 1 ORDER BY name LIMIT 1",
                         (entity,)).fetchone()
        return row[0] if row else None

    def _dispose(self, db, ctx, lines, reliefs, account_id, m, day, proceeds, counter_account, kind, method, specific=None):
        """Relieve lots for an outflow sold or spent at ``proceeds``; adds cost, gain and counter lines."""
        entity = ctx["accounts"][account_id]["entity_id"]
        picks = L.relieve(db, account_id, m.asset, abs(m.quantity), day, method, specific)
        known = sum((p["cost"] for p in picks if p["cost"] is not None), ZERO)
        if known:
            lines.append(Line(account_id, -known, m.asset, 0, "cost"))
        total = sum((p["quantity"] for p in picks), ZERO)
        shares = [L.money(proceeds * p["quantity"] / total) for p in picks]
        shares[-1] += proceeds - sum(shares, ZERO)              # the last lot takes the rounding
        gains = defaultdict(lambda: ZERO)
        for p, share in zip(picks, shares):
            gains[L.term(p["acquired_on"], day) if p["cost"] is not None else None] += (p["cost"] or ZERO) - share
        for term_, gain in gains.items():
            if gain:
                lines.append(Line(self._gain_account(db, entity, term_, account_id), gain, None, None, "gain"))
        lines.append(Line(counter_account, proceeds, None, None, "counter"))
        reliefs.append((account_id, m.asset, picks, kind, method, proceeds))

    @exact
    def _post(self, db, ctx, tx, plan, answer=None, origin=None, method_override=None):
        """Build and post the entry; lots it creates are linked to their line (so a lot change can undo them)."""
        day = tx.occurred_at[:10]
        account = ctx["accounts"][tx.account_id]
        entity = account["entity_id"]
        method = method_override or (answer or {}).get("method") or L.standing_method(db, tx.account_id)
        lines, reliefs, new_lots, kinds = [], [], [], set()
        for m in plan["fees"] + [item["m"] for item in plan["moves"]]:
            if not m.asset.startswith(("erc20-base:", "erc721:", "spl-base:")):
                db.execute("INSERT OR IGNORE INTO assets (id, kind, symbol, name, network) VALUES (?, 'crypto', ?, NULL, ?)",
                           (m.asset, m.asset, tx.network))
        fee_total = ZERO
        for m in plan["fees"]:
            lines.append(Line(tx.account_id, 0, m.asset, m.quantity, "fee", network=tx.network, token_id=m.token or m.asset))
            fee_total += abs(m.quantity)
        if fee_total:
            fee_move = Movement(plan["fees"][0].asset, -fee_total, "fee")
            value = self._value(ctx, fee_move, day)
            self._dispose(db, ctx, lines, reliefs, tx.account_id, fee_move, day, value,
                          self._account(db, entity, "expense", *L.category("expense", "fees", "Network and exchange fees",
                                                                          L.retirement(db, tx.account_id))), "network fee",
                          L.standing_method(db, tx.account_id) if method == "specific" else method)
            kinds.add("fee_only")
        trade_out, trade_in = [], []
        for item in plan["moves"]:
            m, action = item["m"], item["action"]
            mine_line = Line(tx.account_id, 0, m.asset, m.quantity, "principal", network=tx.network, token_id=m.token or m.asset)
            lines.append(mine_line)
            if action == "transfer":
                other = ctx["accounts"][item["other"]]
                other_line = Line(other["id"], 0, m.asset, -m.quantity, "principal", network=tx.network, token_id=m.token or m.asset)
                lines.append(other_line)
                dst_line = other_line if m.quantity < 0 else mine_line
                src, dst = (tx.account_id, other["id"]) if m.quantity < 0 else (other["id"], tx.account_id)
                picks = L.relieve(db, src, m.asset, abs(m.quantity), day, L.standing_method(db, src))
                known = sum((p["cost"] for p in picks if p["cost"] is not None), ZERO)
                src_entity, dst_entity = ctx["accounts"][src]["entity_id"], ctx["accounts"][dst]["entity_id"]
                if known:
                    lines.append(Line(src, -known, m.asset, 0, "cost"))
                    lines.append(Line(dst, known, m.asset, 0, "value"))
                    if src_entity != dst_entity:
                        lines += self._between_entities(db, ctx, src_entity, dst_entity, known)
                reliefs.append((src, m.asset, picks, "transfer", L.standing_method(db, src), None))
                new_lots += [(dst, m.asset, p["acquired_on"], p["quantity"], p["cost"], p["lot_id"], "transfer", dst_line) for p in picks]
                kinds.add("transfer")
            elif action in ("payment", "gambling"):
                value = Decimal(item["rule"]["usd"]) if item["rule"].get("usd") else self._value(ctx, m, day)
                if action == "gambling":
                    counter = self._account(db, entity, "expense", "category", "Gambling")
                else:
                    counter = item["rule"].get("category_id") or self._catch_all(db, entity) \
                        or self._account(db, entity, "expense", "crypto_payments", "Crypto payments")
                self._dispose(db, ctx, lines, reliefs, tx.account_id, m, day, value, counter,
                              "gambling deposit" if action == "gambling" else "payment", method, plan.get("specific"))
                kinds.add(action)
            elif action == "income":
                value = Decimal(item["rule"]["usd"]) if item["rule"].get("usd") else self._value(ctx, m, day)
                lines.append(Line(tx.account_id, value, m.asset, 0, "value"))
                retired = L.retirement(db, tx.account_id)
                counter = item["rule"].get("category_id") or (
                    self._account(db, entity, "income", *L.category("income", "crypto_income", "Dust received", retired))
                    if item["rule"].get("dust")
                    else self._account(db, entity, "income", *L.category("income", "crypto_income", "Crypto rewards and staking", retired)))
                lines.append(Line(counter, -value, None, None, "counter"))
                new_lots.append((tx.account_id, m.asset, day, m.quantity, value, None, "income", mine_line))
                kinds.add("income")
            elif action == "trade":
                (trade_out if m.quantity < 0 else trade_in).append((m, mine_line))
                kinds.add("trade")
        if trade_out or trade_in:
            self._trade(db, ctx, tx, lines, reliefs, new_lots, trade_out, trade_in, day, method, plan.get("specific"))
        main = kinds - {"fee_only"}
        kind = next(iter(main)) if len(main) == 1 else ("fee_only" if not main else "mixed")
        named = " ".join(((answer or {}).get("payee") or "").split())     # a payee the owner named is the registry's
        entry = Entry(day, kind, origin or f"feed:{tx.network}", lines, occurred_at=tx.occurred_at, tx_hash=tx.tx_hash,
                      external_id=f"{tx.tx_hash}:{tx.account_id}", payee=named or None,
                      payee_id=Payees(db, self.actor).ensure(named, origin or f"feed:{tx.network}") if named else None,
                      memo=(answer or {}).get("memo"))
        ledger = Ledger(db, self.actor)
        entry_id = ledger.post(entry)
        for account_id, asset, picks, kind_, method_, proceeds in reliefs:
            L.record(db, entry_id, account_id, asset, picks, day, kind_, method_, proceeds)
        for account_id, asset, acquired, quantity, cost, parent, lot_origin, line in new_lots:
            L.add_lot(db, account_id, asset, acquired, abs(quantity), cost, lot_origin, line_id=line._id, parent=parent)
        return entry_id

    def _trade(self, db, ctx, tx, lines, reliefs, new_lots, outs, ins, day, method, specific=None):
        """A swap: what was given up is sold at the value of what was received (else of what was given up)."""
        outs_lines, ins_lines = outs, ins
        outs, ins = [m for m, _ in outs_lines], [m for m, _ in ins_lines]
        values_in = [self._price(ctx, m.asset, day) for m in ins]
        if ins and all(v is not None for v in values_in):
            total = sum((L.money(abs(m.quantity) * p) for m, p in zip(ins, values_in)), ZERO)
        else:
            total = sum((self._value(ctx, m, day) for m in outs), ZERO)
        clearing = self._account(db, ctx["accounts"][tx.account_id]["entity_id"], "asset", "clearing", "Crypto trade settlement")
        given = sum((abs(m.quantity) for m in outs), ZERO)
        for m in outs:
            share = L.money(total * abs(m.quantity) / given) if len(outs) > 1 else total
            self._dispose(db, ctx, lines, reliefs, tx.account_id, m, day, share, clearing, "trade", method,
                          specific if len(outs) == 1 else None)
        got = len(ins)
        for i, (m, line) in enumerate(ins_lines):
            cost = L.money(total / got) if i < got - 1 else total - L.money(total / got) * (got - 1)
            lines.append(Line(tx.account_id, cost, m.asset, 0, "value"))
            lines.append(Line(clearing, -cost, None, None, "counter"))
            new_lots.append((tx.account_id, m.asset, day, m.quantity, cost, None, "purchase", line))

    def _between_entities(self, db, ctx, src_entity, dst_entity, amount):
        """Carryover cost crossing entities: owner → company is a capital contribution, company → owner a
        distribution; otherwise a transfer between them. Two companies' books are separate: never a transfer."""
        try:
            src, dst = store.between_accounts(db, src_entity, dst_entity, "feed")
        except ValueError as error:
            raise LedgerError(str(error)) from None
        return [Line(src, amount, None, None, "counter"), Line(dst, -amount, None, None, "counter")]

    # ---- lot choices after posting ---------------------------------------------------------------------
    def relot(self, entry_id, method, specific=None, actor="owner"):
        """Change how an entry's disposal identified lots: void it and post it again with the new method."""
        if method not in L.METHODS:
            raise ValueError("Unknown lot method")
        db = self._open()
        try:
            entry = db.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
            if entry is None:
                raise KeyError(entry_id)
            if entry["status"] != "posted" or not (entry["origin"].startswith("feed:") or entry["origin"].startswith("question:")):
                raise ValueError("Only transactions FinSoft posted from a feed can change their lots here")
            item = db.execute("SELECT * FROM feed_items WHERE entry_id = ?", (entry_id,)).fetchone()
            reliefs = db.execute("SELECT * FROM reliefs WHERE entry_id = ? AND kind != 'transfer'", (entry_id,)).fetchall()
            if not reliefs:
                raise ValueError("This transaction disposed of no lots")
            account = reliefs[0]["account_id"]
            if db.execute("SELECT custody FROM accounts WHERE id = ?", (account,)).fetchone()[0] == "broker":
                raise ValueError("At a broker lots are first in, first out unless you identified lots to the broker")
            created = db.execute("SELECT id, quantity, original_quantity FROM lots WHERE line_id IN (SELECT id FROM lines WHERE entry_id = ?)",
                                 (entry_id,)).fetchall()
            ctx = self._context(db)
            answer = None
            question = db.execute("SELECT answer FROM questions WHERE entry_id = ?", (entry_id,)).fetchone()
            if question and question[0]:
                answer = json.loads(question[0])
            tx = _tx(json.loads(item["payload"]))
            for lot in created:
                if lot["quantity"] != lot["original_quantity"]:
                    raise ValueError("Lots this transaction created were used since; change the later transaction first")
            self._void(db, entry_id, actor)
            outcome, plan = self._decide(db, ctx, tx, answer)
            if outcome != "post":
                raise ValueError("The transaction no longer posts as before")
            if specific:
                plan = {**plan, "specific": specific}
            self.actor = actor
            new_entry = self._post(db, ctx, tx, plan, {**(answer or {}), "method": method}, origin=entry["origin"] + ":relot:" + new_id("v"),
                                   method_override=method)
            db.execute("UPDATE feed_items SET entry_id = ? WHERE entry_id = ?", (new_entry, entry_id))
            db.execute("UPDATE questions SET entry_id = ? WHERE entry_id = ?", (new_entry, entry_id))
            Ledger(db, actor).log("relot", new_entry, {"replaces": entry_id, "method": method})
            db.commit()
            return new_entry
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @exact
    def _void(self, db, entry_id, actor):
        """Void an entry: give relieved quantities back to their lots, remove lots it created, drop its reliefs."""
        for r in db.execute("SELECT * FROM reliefs WHERE entry_id = ?", (entry_id,)).fetchall():
            if r["lot_id"]:
                lot = db.execute("SELECT quantity, cost FROM lots WHERE id = ?", (r["lot_id"],)).fetchone()
                db.execute("UPDATE lots SET quantity = ?, cost = ? WHERE id = ?",
                           (store.text(Decimal(lot["quantity"]) + Decimal(r["quantity"])),
                            None if lot["cost"] is None or r["cost"] is None else store.text(Decimal(lot["cost"]) + Decimal(r["cost"])), r["lot_id"]))
        removed = [dict(r) for r in db.execute("SELECT * FROM reliefs WHERE entry_id = ?", (entry_id,))]
        db.execute("DELETE FROM reliefs WHERE entry_id = ?", (entry_id,))
        db.execute("DELETE FROM lots WHERE line_id IN (SELECT id FROM lines WHERE entry_id = ?)", (entry_id,))
        db.execute("UPDATE entries SET status = 'void' WHERE id = ?", (entry_id,))
        Ledger(db, actor).log("void", entry_id, {"reliefs": removed})


class NeedsValue(Exception):
    def __init__(self, asset, day):
        super().__init__(f"No price for {asset} on {day}")
        self.asset, self.day = asset, day


def _z(text):
    text = text.replace("+00:00", "Z")
    return text if "T" in text else text + "T23:59:59Z"


def _tx(payload):
    kind = payload.get("kind", "ok")
    moves = [Movement(m["asset"], Decimal(m["quantity"]), m["role"], m["counterparty"], m["token"], m["units"]) for m in payload["movements"]]
    return Tx(payload["network"], payload["tx_hash"], payload["occurred_at"], payload["account_id"], payload["source_id"], moves,
              payload["failed"], payload["note"], kind)
