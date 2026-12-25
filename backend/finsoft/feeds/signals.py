"""Change checks: one cheap look at every wallet before any sync, so a round syncs only wallets that moved.

Per chain, batched where the provider allows it:

- **EVM chains**: the native balance of every address (one JSON-RPC batch; any outgoing transaction pays
  gas, any incoming coin or internal transfer changes it), plus one log query for token and NFT transfers
  *to* any of the addresses since the last checked block (ERC-20/721 ``Transfer``; ERC-1155 transfers
  *from* them). ERC-1155 tokens received, and tokens sent by a wallet whose gas someone else paid, are not
  seen by the check; the weekly full round (every wallet syncs) catches them.
- **Solana**: the newest signature of every address (one JSON-RPC batch).
- **Bitcoin, DigiByte and Litecoin** (Esplora): the address's confirmed and pending transaction counts.
- Other chains have no cheap check yet: they sync once a day.

A wallet whose check changed — or that was never checked — gets a light ``routine`` sync. A change stays
*pending* until a sync that began after it has finished, so a sync that failed is tried again every round
and a change during an open sync gets another one. Wallet tiers
(ledger setting ``sync_tiers``): ``auto`` (checked every daily round when the account moved in the last
year, else weekly), ``daily``, ``weekly`` (low activity), ``off`` (never synced).
"""

import json
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import httpx

from ..ingestion.domain import NETWORKS
from ..ledger import store
from ..ledger.store import Ledger, now
from .model import family

TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
TRANSFER_SINGLE = "0xc3d58168c5ae7397731d063d5bbf3d657854427343f4c083240f7aacaa2d0f62"
TRANSFER_BATCH = "0x4a39dc06d4c0dbc64b70af90fd698a233a518aa5d07e595d983b8c0526c8f7fb"
MULTICALL3 = "0xca11bde05977b3631167028862be2a173976ca11"      # the same address on most EVM chains
MULTICALL3_AT = {"zksync": "0xf9cda624fbc7e059355ce98a31693d299facd963"}
AGGREGATE3, GET_ETH_BALANCE = "82ad56cb", "4d2301cc"
MAX_LOG_RANGE = 200_000          # a longer gap is not scanned: those wallets just sync
CREDITS = {"eth_blockNumber": 80, "eth_getBalance": 80, "eth_call": 80, "eth_getLogs": 255, "getSignaturesForAddress": 160}
ESPLORA = {"bitcoin": "https://blockstream.info/api", "digibyte": "https://digiexplorer.info/api",
           "litecoin": "https://litecoinspace.org/api"}
ROUTINE_REQUESTS = 1000          # a routine sync's ceiling: a key's addresses alone can take more than 100
PAID_INDEXES = {"cryptoapis", "blockchair"}     # keyed UTXO indexes; the keyless one is provider "utxo"
DORMANT_AFTER = timedelta(days=365)
DAILY = timedelta(hours=20)
WEEKLY = timedelta(days=6, hours=12)


class Pacer:
    """Spends provider credits at a steady rate (Infura counts credits per second per key)."""

    def __init__(self, per_second):
        self.per_second, self.next, self.lock = per_second, 0.0, threading.Lock()

    def spend(self, credits):
        with self.lock:
            wait = max(0.0, self.next - time.monotonic())
            self.next = max(self.next, time.monotonic()) + credits / self.per_second
        if wait:
            time.sleep(wait)


class CheckError(RuntimeError):
    pass


def _pad(address):
    return "0x" + "0" * 24 + address[2:].lower()


def _word(value):
    return format(value, "064x")


def encode_balances(multicall, addresses):
    """Multicall3 ``aggregate3`` calldata asking ``getEthBalance`` of every address."""
    n, tuple_size = len(addresses), 6 * 32           # target, allowFailure, bytes offset, bytes length, 64 data bytes
    out = AGGREGATE3 + _word(32) + _word(n)
    out += "".join(_word(32 * n + i * tuple_size) for i in range(n))
    for address in addresses:
        call = GET_ETH_BALANCE + "0" * 24 + address[2:].lower()
        out += "0" * 24 + multicall[2:] + _word(1) + _word(96) + _word(36) + call.ljust(128, "0")
    return "0x" + out


def decode_balances(result, count):
    """Balances from ``aggregate3``'s (bool success, bytes returnData)[]; None where a call failed."""
    raw = bytes.fromhex(result[2:])
    word = lambda at: int.from_bytes(raw[at:at + 32], "big")
    array = word(0)
    if word(array) != count:
        raise CheckError("unexpected multicall result")
    base, out = array + 32, []
    for i in range(count):
        at = base + word(base + 32 * i)
        ok, data_at = word(at), at + word(at + 32)
        length = word(data_at)
        out.append(hex(int.from_bytes(raw[data_at + 32:data_at + 32 + length], "big")) if ok and length == 32 else None)
    return out


class ChangeCheck:
    def __init__(self, engine, sync, transport=None, clock=None, infura_rate=None):
        """``engine``: the FeedEngine (wallet sources and their accounts); ``sync``: the IngestionService
        (credentials, queueing jobs)."""
        self.engine, self.sync, self.transport = engine, sync, transport
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        from ..ingestion.pacing import INFURA_CREDITS_PER_SECOND
        self.infura = Pacer(infura_rate or INFURA_CREDITS_PER_SECOND)
        self.public = defaultdict(lambda: Pacer(4))       # public hosts: about 4 requests a second

    # ---- HTTP --------------------------------------------------------------------------------------
    def _client(self):
        return httpx.Client(timeout=10, transport=self.transport, trust_env=False, follow_redirects=False,
                            headers={"User-Agent": "FinSoft change check"})

    def _rpc(self, client, url, calls, pacer):
        """A JSON-RPC batch; returns results in call order. Raises CheckError on any error."""
        if not calls:
            return []
        pacer.spend(sum(CREDITS.get(method, 80) for method, _ in calls))
        body = [{"jsonrpc": "2.0", "id": i, "method": method, "params": params} for i, (method, params) in enumerate(calls)]
        response = client.post(url, json=body if len(body) > 1 else body[0])
        if response.status_code == 429:
            raise CheckError("rate limited")
        if response.status_code == 413:
            raise CheckError("request too large (413)")       # a log range too wide: split
        if response.status_code >= 400:
            raise CheckError(f"HTTP {response.status_code}")      # never the URL: it can carry a key
        value = response.json()
        value = value if isinstance(value, list) else [value]
        by_id = {v.get("id"): v for v in value if isinstance(v, dict)}
        out = []
        for i in range(len(calls)):
            item = by_id.get(i)
            if item is None or "error" in item:
                raise CheckError(str((item or {}).get("error") or "missing response"))
            out.append(item["result"])
        return out

    def _logs(self, client, url, start, end, topics, pacer, depth=0):
        """Logs in [start, end], splitting the range when the provider refuses its size."""
        try:
            return self._rpc(client, url, [("eth_getLogs", [{"fromBlock": hex(start), "toBlock": hex(end), "topics": topics}])], pacer)[0]
        except CheckError as error:
            text = str(error).lower()
            if depth < 10 and end > start and any(k in text for k in ("range", "limit", "too many", "too large", "10000", "exceed", "-32005")):
                middle = (start + end) // 2
                return (self._logs(client, url, start, middle, topics, pacer, depth + 1)
                        + self._logs(client, url, middle + 1, end, topics, pacer, depth + 1))
            raise

    # ---- per chain ---------------------------------------------------------------------------------
    def _evm(self, client, network, sources, state, url, pacer):
        """{source id: signal} for the network's wallets, and the network's new state."""
        addresses = sorted({s["address"] for s in sources})
        head = int(self._rpc(client, url, [("eth_blockNumber", [])], pacer)[0], 16)
        balance = self._balances(client, network, url, addresses, head, pacer)
        touched = set()
        last = (state.get(f"net:{network}") or {}).get("block")
        scanned = last is not None and 0 <= head - last <= MAX_LOG_RANGE
        if scanned and head > last:
            for i in range(0, len(addresses), 50):
                padded = [_pad(a) for a in addresses[i:i + 50]]
                for log in self._logs(client, url, last + 1, head, [[TRANSFER, TRANSFER_SINGLE, TRANSFER_BATCH], None, padded], pacer):
                    topics = log.get("topics") or []
                    if len(topics) > 2:
                        touched.add("0x" + topics[2][-40:].lower())
        signals = {}
        for s in sources:
            prev = (state.get(f"source:{s['id']}") or {})
            moved_tokens = s["address"] in touched
            signals[s["id"]] = {"balance": balance[s["address"]], "tokens": (prev.get("tokens", 0) + 1) if moved_tokens else prev.get("tokens", 0),
                                "logs": scanned}
        return signals, {"block": head}

    def _balances(self, client, network, url, addresses, head, pacer):
        """Native balances: one Multicall3 call for all addresses (80 credits), else batches of eth_getBalance."""
        multicall = MULTICALL3_AT.get(network, MULTICALL3)
        try:
            values = []
            for i in range(0, len(addresses), 100):
                chunk = addresses[i:i + 100]
                result = self._rpc(client, url, [("eth_call", [{"to": multicall, "data": encode_balances(multicall, chunk)}, hex(head)])], pacer)[0]
                values += decode_balances(result, len(chunk))
            if None not in values:
                return dict(zip(addresses, values))
        except (CheckError, ValueError, IndexError, TypeError):
            pass                                     # no Multicall3 on this chain: ask each balance
        values = []
        for i in range(0, len(addresses), 5):        # small batches: credits are paced per second
            values += self._rpc(client, url, [("eth_getBalance", [a, hex(head)]) for a in addresses[i:i + 5]], pacer)
        return dict(zip(addresses, values))

    def _solana(self, client, sources, url, pacer):
        addresses = sorted({s["address"] for s in sources})
        newest = {}
        for i in range(0, len(addresses), 5):
            chunk = addresses[i:i + 5]
            for address, result in zip(chunk, self._rpc(client, url, [("getSignaturesForAddress", [a, {"limit": 1}]) for a in chunk], pacer)):
                newest[address] = result[0]["signature"] if result else None
        return {s["id"]: {"signature": newest[s["address"]]} for s in sources}

    def _esplora(self, client, network, sources, pacer):
        out = {}
        for s in sources:
            pacer.spend(1)
            response = client.get(f"{ESPLORA[network]}/address/{s['address']}")
            if response.status_code >= 400:
                raise CheckError(f"HTTP {response.status_code}")
            stats = response.json()
            out[s["id"]] = {"confirmed": stats["chain_stats"]["tx_count"], "pending": stats["mempool_stats"]["tx_count"]}
        return out

    # ---- a round -----------------------------------------------------------------------------------
    def _wallets(self):
        """Wallet sources with their account, provider, address, credential and tier."""
        db, sync = self.engine._open(), self.engine._sync()
        try:
            ctx = self.engine._context(db)
            mapped = {s["id"]: s for s in self.engine._sources(sync, ctx)}
            tiers = json.loads((db.execute("SELECT value FROM settings WHERE name = 'sync_tiers'").fetchone() or ["{}"])[0])
            # activity per account and chain: a wallet that moved on Ethereum last week but never on Manta is
            # checked every round on Ethereum and daily on Manta
            last = {(a, n): d for a, n, d in db.execute(
                "SELECT l.account_id, l.network, max(e.occurred_on) FROM lines l JOIN entries e ON e.id = l.entry_id "
                "WHERE e.status = 'posted' AND l.quantity IS NOT NULL AND l.quantity != '0' AND l.network IS NOT NULL GROUP BY 1, 2")}
            created = {a for a, v in ctx["feed"].get("accounts", {}).items() if v is None}
            state = {k: json.loads(v) for k, v in db.execute("SELECT key, value FROM sync_signals")}
            checked = dict(db.execute("SELECT key, checked_at FROM sync_signals"))
            busy = {r[0] for r in sync.execute("SELECT DISTINCT source_id FROM jobs WHERE status IN ('queued', 'running')")}
            # a wallet's own syncs (a group's token log discovery reads its logs only)
            synced, began = {}, {}
            for source, finished, created in sync.execute(
                    "SELECT source_id, max(updated_at), max(created_at) FROM jobs WHERE status IN ('completed', 'completed_with_gaps') "
                    "AND mode != 'discover_tokens' GROUP BY 1"):
                synced[source], began[source] = finished, created
            moved = dict(db.execute("SELECT key, changed_at FROM sync_signals WHERE changed_at IS NOT NULL"))
            wallets = []
            for row in sync.execute("SELECT id, provider, credential_id, config_json FROM sources"):
                if row["id"] not in mapped:
                    continue
                config = json.loads(row["config_json"])
                account = mapped[row["id"]]["account"]
                network = mapped[row["id"]]["network"]
                setting = tiers.get(account, "auto")
                cutoff = (self.clock() - DORMANT_AFTER).date().isoformat()
                tier = setting if setting != "auto" else (
                    "daily" if account in created or (last.get((account, network)) or "") >= cutoff else "weekly")
                address = config.get("address")
                change = moved.get(f"source:{row['id']}")
                pending = bool(change) and row["id"] not in busy and (
                    row["id"] not in began or datetime.fromisoformat(began[row["id"]]) < datetime.fromisoformat(change))
                wallets.append({"id": row["id"], "provider": row["provider"], "credential": row["credential_id"],
                                "network": network, "address": address.lower() if address and family(network) == "evm" else address,
                                "xpub": config.get("xpub"), "account": account, "tier": tier, "busy": row["id"] in busy,
                                "checked_at": checked.get(f"source:{row['id']}"), "synced_at": synced.get(row["id"]), "pending": pending})
            # an address a keyless explorer reads is not also synced through a paid index: the paid source keeps
            # its records (the feed still reads them) but spends no more credits
            free = {(w["account"], w["network"], w["address"]) for w in wallets if w["provider"] == "utxo" and w["address"]}
            wallets = [w for w in wallets if not (w["provider"] in PAID_INDEXES and (w["account"], w["network"], w["address"]) in free)]
            db.rollback()
            return wallets, state
        finally:
            db.close()
            sync.close()

    @staticmethod
    def group_of(w):
        """The batched check a wallet belongs to, or None when its chain has no cheap check."""
        fam = family(w["network"])
        if fam == "evm" and w["address"] and not w["xpub"]:
            return ("evm", w["network"], "public" if NETWORKS.get(w["network"], {}).get("public_rpc") else "infura")
        if w["network"] == "solana" and w["address"]:
            return ("solana", "solana", "infura")
        if w["network"] in ESPLORA and w["address"] and not w["xpub"] and w["provider"] == "utxo":
            return ("esplora", w["network"], "public")
        return None

    def due(self, wallets, full=False):
        """Wallets to check this round: ``daily`` ones every round (a wallet whose chain has no cheap check, which
        then just syncs, once a day); ``weekly`` ones once a week; one with a change no sync has read yet every round;
        all of them when ``full``; never ``off``."""
        now_ = self.clock()
        out = []
        for w in wallets:
            if w["tier"] == "off":
                continue
            age = now_ - datetime.fromisoformat(w["checked_at"]) if w["checked_at"] else None
            if full or w["pending"] or (w["tier"] == "weekly" and (age is None or age >= WEEKLY)) or \
                    (w["tier"] == "daily" and (self.group_of(w) or age is None or age >= DAILY)):
                out.append(w)
        return out

    def _key(self, credential):
        try:
            return (self.sync.credentials.get(credential) or {}).get("api_key")
        except Exception:
            return None

    def run(self, full=False):
        """Check the due wallets and queue a routine sync for each one that changed (``full``: every wallet
        not switched off syncs, whatever its check says). Returns a report."""
        started = time.monotonic()
        wallets, state = self._wallets()
        due = self.due(wallets, full)
        report = {"checked": 0, "changed": [], "unchanged": 0, "no_check": [], "skipped_off": sum(w["tier"] == "off" for w in wallets),
                  "not_due": len(wallets) - len(due) - sum(w["tier"] == "off" for w in wallets), "errors": {}, "queued": 0, "resumed": 0}
        groups = defaultdict(list)
        for w in due:
            group = self.group_of(w)
            if group:
                groups[group].append(w)
            else:
                report["no_check"].append(w)
        infura_key = next((self._key(w["credential"]) for w in wallets if w["provider"] in ("infura", "solana") and self._key(w["credential"])), None)
        results, net_state = {}, {}

        def check(group):
            kind, network, via = group
            members = groups[group]
            with self._client() as client:
                if kind == "evm":
                    url = NETWORKS[network].get("public_rpc") or f"https://{NETWORKS[network]['host']}/v3/{infura_key}"
                    if via == "infura" and not infura_key:
                        raise CheckError("no Infura key")
                    return self._evm(client, network, members, state, url, self.infura if via == "infura" else self.public[network])
                if kind == "solana":
                    if not infura_key:
                        raise CheckError("no Infura key")
                    return self._solana(client, members, f"https://solana-mainnet.infura.io/v3/{infura_key}", self.infura), None
                return self._esplora(client, network, members, self.public[network]), None

        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = {group: pool.submit(check, group) for group in groups}
            for group, future in futures.items():
                try:
                    signals, extra = future.result()
                    results.update(signals)
                    if extra:
                        net_state[f"net:{group[1]}"] = extra
                except CheckError as error:     # this chain is checked again next round; nothing is assumed
                    from .scheduler import redact
                    report["errors"]["/".join(group[:2])] = redact(error)
                except Exception as error:      # network errors: the type only (messages can carry URLs with keys)
                    report["errors"]["/".join(group[:2])] = type(error).__name__
        stamp = self.clock().isoformat(timespec="seconds")
        changed = []
        for w in due:
            if w["id"] in results:
                report["checked"] += 1
                new, old = results[w["id"]], state.get(f"source:{w['id']}")
                fresh = w["synced_at"] and datetime.fromisoformat(w["synced_at"]) + timedelta(hours=24) > self.clock()
                if w["pending"]:
                    changed.append(w)                    # a change whose sync failed, or came during one
                elif old is None and fresh:
                    report["unchanged"] += 1             # first check right after a full sync: the baseline
                elif old is None or {k: v for k, v in new.items() if k not in ("logs", "tokens_due")} != \
                        {k: v for k, v in old.items() if k not in ("logs", "tokens_due")}:
                    changed.append(w)
                else:
                    report["unchanged"] += 1
            elif w in report["no_check"]:
                changed.append(w)                     # no cheap check: due once a day, sync it
        if full:
            changed = [w for w in due]
        # a wallet on a chain read from logs that is in no discovery group gets its own, going forward only; that
        # round its routine sync waits (its old check is kept, so the next round syncs it)
        starting, starts = self._start_tokens(wallets, state, net_state, report)
        groups_done, tokens_due = set(), set()
        for w in changed:
            if w["id"] in starting:
                continue
            outcome = self._queue(w["id"])
            report[outcome] = report.get(outcome, 0) + 1
        # a wallet read from logs also continues its group's log discovery; while its routine sync holds the wallet,
        # that waits for a later round (kept as tokens_due)
        for w in due:
            if w["id"] in starting:
                continue
            if w in changed or (not w["busy"] and (state.get(f"source:{w['id']}") or {}).get("tokens_due")):
                tokens = self._queue_tokens(w["id"], groups_done)
                if tokens == "not_queued":
                    tokens_due.add(w["id"])
                if tokens:
                    report[tokens] = report.get(tokens, 0) + 1
        report["changed"] = [w["id"] for w in changed]
        db = store.connect(self.engine.ledger_path)
        try:
            with db:
                for key, block in starts.items():    # where a discovery not yet started is to begin
                    if block is None:
                        db.execute("DELETE FROM sync_signals WHERE key = ?", (key,))
                    else:
                        db.execute("INSERT INTO sync_signals VALUES (?,?,?,NULL) ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
                                   "checked_at = excluded.checked_at", (key, json.dumps({"block": block}), stamp))
                for w in due:
                    if w["busy"] and w in changed:   # keep the old check; the change itself stays pending
                        db.execute("UPDATE sync_signals SET changed_at = ? WHERE key = ?", (stamp, f"source:{w['id']}"))
                    if w["busy"] or w["id"] in starting:
                        continue
                    value = dict(results.get(w["id"], {"no_check": True}))
                    if w["id"] in tokens_due:
                        value["tokens_due"] = True
                    db.execute("INSERT INTO sync_signals VALUES (?,?,?,?) ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
                               "checked_at = excluded.checked_at, changed_at = CASE WHEN ? THEN excluded.changed_at ELSE sync_signals.changed_at END",
                               (f"source:{w['id']}", json.dumps(value), stamp, stamp if w in changed else None, w in changed))
                for key, value in net_state.items():
                    db.execute("INSERT INTO sync_signals VALUES (?,?,?,NULL) ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
                               "checked_at = excluded.checked_at", (key, json.dumps(value), stamp))
                summary = {k: (len(v) if isinstance(v, list) else v) for k, v in report.items()}
                Ledger(db, "change check").log("change_check", None, summary)
        finally:
            db.close()
        report["no_check"] = len(report["no_check"])
        report["seconds"] = round(time.monotonic() - started, 1)
        return report

    def _start_tokens(self, wallets, state, net_state, report):
        """Wallets (not switched off) on a chain whose token history comes from logs (``log_discovery``) that
        belong to no discovery group: start a group of their own, going forward only — from the block after the
        one the chain's change check had reached before this round (where this round's log scan began; this
        round's head when the chain was never checked). The block is kept (``tokens_start:<source>``) until the
        job starts, so a wallet held by another sync starts later without a gap. Returns (started source ids,
        {key: block to keep, or None to forget})."""
        from ..ingestion.service import JobInput
        started, starts = set(), {}
        for w in wallets:
            if (w["tier"] == "off" or w["provider"] not in ("infura", "evm_public") or not w["address"] or w["xpub"]
                    or not NETWORKS.get(w["network"], {}).get("log_discovery")):
                continue
            try:
                if self.sync.repository.token_jobs(w["id"]):
                    continue                         # in a group: its discovery continues when it moves
            except Exception:
                continue
            key = f"tokens_start:{w['id']}"
            block = (state.get(key) or {}).get("block")
            if block is None:
                last = (state.get(f"net:{w['network']}") or {}).get("block")
                head = (net_state.get(f"net:{w['network']}") or {}).get("block")
                block = last + 1 if last is not None else head
            if block is None:
                continue                             # the chain was never checked: no block to start from yet
            if w["busy"]:
                starts[key] = block
                report["tokens_waiting"] = report.get("tokens_waiting", 0) + 1
                continue
            try:
                self.sync.create_job(w["id"], JobInput(mode="discover_tokens", request_limit=2000, token_from_block=block))
            except Exception:                        # an open job, a held provider: the next round tries again
                starts[key] = block
                report["tokens_waiting"] = report.get("tokens_waiting", 0) + 1
                continue
            started.add(w["id"])
            starts[key] = None
            report["tokens_started"] = report.get("tokens_started", 0) + 1
        return started, starts

    def _queue_tokens(self, source_id, done):
        """A wallet whose token history comes from logs (chains without a free address index, e.g. Base): its
        group's log discovery continues from its last checkpoint, so a receipt the routine sync cannot see is read.
        Once per group a round; None when the wallet is in no such group."""
        from ..ingestion.service import ControlInput, JobInput
        try:
            jobs = self.sync.repository.token_jobs(source_id)
        except Exception:
            return None
        if not jobs:
            return None
        job = jobs[0]                                  # newest first
        group = job["plan"].get("token_scope_sha256")
        if group in done:
            return None
        done.add(group)
        try:
            if job["status"] in ("queued", "running"):
                return "tokens_running"
            members = [w["source_id"] for w in job["plan"]["token_wallets"]]
            start = None
            if "token_history" not in self.sync.repository.checkpoints(job["source_id"]):       # its first pass
                start = self._search_start(job["source_id"], members)
            if job["status"] in ("paused", "blocked", "held"):  # a search stopped or set aside goes on
                scan = next(s for s in job["streams"] if s["name"] == "token_history")
                reached = scan["cursor"].get("block", job["plan"]["ranges"]["token_history"][0])
                if start is None or reached >= start or scan["status"] == "completed":
                    self.sync.control(job["id"], ControlInput(action="resume"))
                    return "tokens_resumed"
                self.sync.control(job["id"], ControlInput(action="cancel"))     # still in history the feed never books
            self.sync.create_job(job["source_id"], JobInput(mode="discover_tokens", request_limit=job["request_limit"], token_from_block=start,
                                                            token_source_ids=members if members != [job["source_id"]] else None))
            return "tokens_queued"
        except Exception:                             # an open job, a held provider: the next round tries again
            return "not_queued"

    def _search_start(self, source_id, members):
        """Where a group's first log discovery begins: the feed books nothing from before its start, so the chain's
        newest block pinned by a job that was over before it. None (the configured start block) when a member's account
        is read from its beginning, or no such block is known."""
        db, sync = self.engine._open(), self.engine._sync()
        try:
            ctx = self.engine._context(db)
            accounts = {s["id"]: s["account"] for s in self.engine._sources(sync, ctx)}
            db.rollback()
            starts = [self.engine._start_of(ctx, accounts[m]) for m in members if m in accounts]
            if not starts or None in starts:
                return None
            network = self.sync.repository.source(source_id)["config"]["network"]
            return sync.execute("SELECT max(json_extract(j.plan_json, '$.anchor.block_number')) FROM jobs j JOIN sources s ON s.id = j.source_id "
                                "WHERE json_extract(s.config_json, '$.network') = ? AND julianday(j.updated_at) < julianday(?)",
                                (network, min(starts))).fetchone()[0]
        finally:
            db.close()
            sync.close()

    def continue_tokens(self):
        """Log discoveries that waited for their wallet's routine sync: once it is over they go on, instead of at the
        next round (a wallet that moves every day would otherwise keep its discovery waiting)."""
        db = store.connect(self.engine.ledger_path)
        try:
            waiting = [(key, json.loads(value)) for key, value in db.execute(
                "SELECT key, value FROM sync_signals WHERE key LIKE 'source:%' AND json_extract(value, '$.tokens_due') = 1")]
            done, report = set(), {}
            for key, value in waiting:
                outcome = self._queue_tokens(key.removeprefix("source:"), done)
                if outcome == "not_queued":
                    continue
                if outcome:
                    report[outcome] = report.get(outcome, 0) + 1
                del value["tokens_due"]
                with db:
                    db.execute("UPDATE sync_signals SET value = ? WHERE key = ?", (json.dumps(value), key))
            return report
        finally:
            db.close()

    def _queue(self, source_id):
        """Queue a routine sync. A sync of the wallet that stopped by itself (budget, provider, restart) goes on
        instead; one whose saved block changed is replaced, reading its range again. One the owner paused stays."""
        from ..ingestion.domain import IngestionError
        from ..ingestion.repository import HISTORY_MODES
        from ..ingestion.service import ControlInput, JobInput
        mode = "routine"
        for last in (False, True):
            try:
                self.sync.create_job(source_id, JobInput(mode=mode, request_limit=ROUTINE_REQUESTS))
                return "queued"
            except IngestionError as error:
                if error.code != "job_exists" or last:
                    return "not_queued"
            except Exception:                     # an invalid source must not stop the round
                return "not_queued"
            jobs = self.sync.repository.jobs(source_id)
            if any(job["status"] in ("queued", "running") for job in jobs):
                return "already_syncing"
            job = next((j for j in jobs if j["status"] in ("paused", "blocked") and j["mode"] in HISTORY_MODES), None)
            if job is None or (job["status"] == "paused" and not job.get("error_code") and not job.get("message")):
                return "not_queued"
            try:
                if job.get("error_code") != "reorg":
                    self.sync.control(job["id"], ControlInput(action="resume", request_limit=max(job["request_limit"], ROUTINE_REQUESTS)))
                    return "resumed"
                self.sync.control(job["id"], ControlInput(action="cancel"))
                mode = job["mode"]
            except Exception:
                return "not_queued"
        return "not_queued"
