"""The Kraken feed: an exchange account connected with a read-only API key.

Sync (``sync``): ``Balance`` and ``Ledgers`` (from 30 days before the last sync, or 15 days before the account's
start the first time) for every connection; entries are staged in ``exchange_entries`` (one row per ledger entry,
keyed by Kraken's id, so nothing is staged twice).

Classification (``classify``), by Kraken ``refid`` (the entries of one trade, transfer or reward), oldest first:

- dated in a closed period, or more than 14 days before the account's start — kept for review (``before_start``);
- already in the books — an entry on the account moving the same quantity of the coin (or the same dollars)
  within 4 days (``covered``);
- **spot ↔ staking / earn moves** of one coin that net to zero — internal (``ignored``);
- **staking and earn rewards** — income at the coin's price that day (*Crypto rewards and staking*, or its
  retirement-account category), opening a lot;
- **trades** (two coins, or a coin and dollars) — what was given is disposed of first in, first out (a broker's
  custody) at the dollars received or paid, or else at the market value of what was received; what was received
  opens a lot at that value; fees are inside the amounts;
- **dollar deposits and withdrawals** — paired with the bank account's transfer when the bank is connected
  (both sides through *Transfers in transit*);
- **coin deposits and withdrawals** — the wallet's own feed posts the transfer: matched with it, waiting up to 7
  days; a withdrawal fee in the coin is a disposal at market value;
- anything else, or what never matches — ``unsupported`` ("to enter by hand"), never posted unasked.

A coin without a price that day waits (up to 7 days) for the price feed. The balance check compares Kraken's
balances with the books, coin by coin.
"""

import json
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from ...ledger import store
from ...ledger.read import Asset, Prices
from ...ledger.store import Entry, Ledger, Line, new_id, now, system_account
from .. import lots as L
from ...ledger.assets import RENAMED
from .client import Kraken, KrakenError, coin as kraken_coin

OLD_NAMES = {new: old for old, (new, _) in RENAMED.items()}   # Kraken uses a coin's new ticker (POL); the books keep its id (MATIC)


def coin(code):
    c = kraken_coin(code)
    return OLD_NAMES.get(c, c)

SERVICE = "org.finsoft.server"
INGESTION_SERVICE = "org.finsoft.local.ingestion"   # where earlier syncs keep exchange keys (credential id → key)
MATCH_DAYS, TRANSFER_DAYS, WAIT_DAYS, GRACE_DAYS, OVERLAP_DAYS = 4, 5, 7, 14, 30
INTERNAL = {"transfer", "earn"}
REWARDS = {"staking", "reward", "dividend"}
TRADES = {"trade", "spend", "receive", "conversion", "sale"}
ORIGIN = "feed:kraken"


def q(value):
    return Decimal(str(value))


def key_name(account_id):
    return f"kraken.{account_id}"


class ExchangeFeed:
    def __init__(self, ledger_path, secret_store, transport=None, clock=None, actor="exchange", ingestion_path=None):
        self.ledger_path, self.secrets, self.transport = ledger_path, secret_store, transport
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.actor, self.ingestion_path = actor, ingestion_path

    def _open(self):
        db = store.connect(self.ledger_path)
        store.migrate(db)
        return db

    def _today(self):
        return self.clock().date()

    def _key(self, c):
        value = self.secrets.get(c["key_service"], c["key_account"]) if self.secrets else None
        try:
            return json.loads(value) if value else None
        except ValueError:
            return None

    # ---- connecting ------------------------------------------------------------------------------------
    def found_keys(self, db):
        """Kraken keys earlier syncs keep on this computer (id, label) not yet connected."""
        if not self.ingestion_path:
            return []
        import sqlite3
        try:
            sync = sqlite3.connect(f"file:{self.ingestion_path}?mode=ro", uri=True)
            rows = sync.execute("SELECT id, label FROM credentials WHERE provider = 'kraken' AND configured = 1 ORDER BY label").fetchall()
            sync.close()
        except sqlite3.Error:
            return []
        used = {r[0] for r in db.execute("SELECT key_account FROM exchange_connections WHERE status != 'removed'")}
        return [{"id": i, "label": label} for i, label in rows if i not in used]

    def connect(self, account_id, key_ref=None, api_key=None, api_secret=None, actor="owner"):
        """Connect a ledger exchange account with a key earlier syncs keep (``key_ref``) or a new key and secret
        (kept in the secret store). The key is tried (Balance) before anything is saved."""
        db = self._open()
        try:
            account = db.execute("SELECT id, name, subtype, is_financial FROM accounts WHERE id = ?", (account_id,)).fetchone()
            if account is None or not account["is_financial"] or account["subtype"] != "crypto_exchange":
                raise ValueError("Choose one of your exchange accounts")
            if key_ref:
                service, name = INGESTION_SERVICE, key_ref
            else:
                api_key, api_secret = (api_key or "").strip(), (api_secret or "").strip()
                if not 20 <= len(api_key) <= 200 or not 20 <= len(api_secret) <= 300:
                    raise ValueError("Enter the API key and its private key as Kraken shows them")
                service, name = SERVICE, key_name(account_id)
            key = json.loads(self.secrets.get(service, name) or "null") if key_ref else {"api_key": api_key, "api_secret": api_secret}
            client = Kraken(key, self.transport)
            balances = client.balance()                       # refused keys stop here
            if not key_ref:
                self.secrets.set(service, name, json.dumps(key))
            last = db.execute("SELECT max(e.occurred_on) FROM lines l JOIN entries e ON e.id = l.entry_id WHERE l.account_id = ? "
                              "AND e.status = 'posted'", (account_id,)).fetchone()[0]
            with db:
                db.execute("INSERT INTO exchange_connections (id, exchange, key_service, key_account, label, start, status, last_nonce, "
                           "balances, balance_at, created_at) VALUES (?, 'kraken', ?, ?, ?, ?, 'ok', ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                           "key_service = excluded.key_service, key_account = excluded.key_account, status = 'ok', error = NULL, "
                           "last_nonce = excluded.last_nonce, balances = excluded.balances, balance_at = excluded.balance_at",
                           (account_id, service, name, account["name"], last or self._today().isoformat(), client.nonce,
                            json.dumps(balances), now(), now()))
                db.execute("UPDATE accounts SET connection_id = 'kraken', custody = coalesce(custody, 'broker') WHERE id = ?", (account_id,))
                Ledger(db, actor).log("exchange_connect", account_id, {"exchange": "kraken", "key": "on this computer" if key_ref else "new"})
            return self.status(db)
        finally:
            db.close()

    def remove(self, account_id, actor="owner"):
        db = self._open()
        try:
            row = db.execute("SELECT * FROM exchange_connections WHERE id = ?", (account_id,)).fetchone()
            if row is None:
                raise KeyError(account_id)
            with db:
                db.execute("UPDATE exchange_connections SET status = 'removed' WHERE id = ?", (account_id,))
                if row["key_service"] == SERVICE:
                    self.secrets.set(SERVICE, row["key_account"], "")
                Ledger(db, actor).log("exchange_disconnect", account_id, {})
            return {"id": account_id, "status": "removed"}
        finally:
            db.close()

    # ---- syncing ---------------------------------------------------------------------------------------
    def run(self):
        db = self._open()
        try:
            if not db.execute("SELECT 1 FROM exchange_connections WHERE status != 'removed'").fetchone():
                return {"skipped": "no exchange connected"}
        finally:
            db.close()
        out = self.sync()
        out.update(self.classify())
        return out

    def sync(self):
        db = self._open()
        try:
            connections = [dict(r) for r in db.execute("SELECT * FROM exchange_connections WHERE status != 'removed'")]
        finally:
            db.close()
        totals = Counter()
        for c in connections:
            try:
                totals.update(self._sync_one(c))
                totals["exchanges"] += 1
            except KrakenError as error:
                db = self._open()
                try:
                    with db:
                        db.execute("UPDATE exchange_connections SET status = 'error', error = ?, last_sync_at = ? WHERE id = ?",
                                   (f"{error.code}: {error.message}"[:300], now(), c["id"]))
                finally:
                    db.close()
                totals["failed"] += 1
        return dict(totals)

    def _sync_one(self, c):
        client = Kraken(self._key(c), self.transport, c["last_nonce"])
        since = (datetime.fromisoformat(c["last_sync_at"]) - timedelta(days=OVERLAP_DAYS)) if c["last_sync_at"] else \
            datetime.combine(date.fromisoformat(c["start"]) - timedelta(days=GRACE_DAYS + 1), datetime.min.time(), timezone.utc)
        try:
            balances = client.balance()
            ledger = client.ledgers(since.timestamp())
        finally:
            db = self._open()
            try:
                with db:
                    db.execute("UPDATE exchange_connections SET last_nonce = max(last_nonce, ?) WHERE id = ?", (client.nonce, c["id"]))
            finally:
                db.close()
        counts = Counter()
        stamp = now()
        db = self._open()
        try:
            with db:
                for lid, e in ledger.items():
                    when = datetime.fromtimestamp(float(e["time"]), timezone.utc).isoformat()
                    values = (c["id"], e["refid"], when, e.get("type"), e.get("subtype") or "", e["asset"], coin(e["asset"]),
                              store.text(q(e["amount"])), store.text(q(e.get("fee") or 0)), e.get("balance"), json.dumps(e))
                    if db.execute("SELECT 1 FROM exchange_entries WHERE id = ?", (lid,)).fetchone():
                        continue                                  # Kraken's ledger entries do not change
                    db.execute("INSERT INTO exchange_entries (id, connection_id, refid, time, type, subtype, asset, coin, amount, fee, balance, "
                               "payload, status, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?, 'new', ?, ?)",
                               (lid,) + values + (stamp, stamp))
                    counts["added"] += 1
                db.execute("UPDATE exchange_connections SET balances = ?, balance_at = ?, status = 'ok', error = NULL, last_sync_at = ? WHERE id = ?",
                           (json.dumps(balances), stamp, stamp, c["id"]))
        finally:
            db.close()
        return counts

    # ---- classification ------------------------------------------------------------------------------------
    def _context(self, db):
        ctx = {"today": self._today()}
        ctx["accounts"] = {r["id"]: dict(r) for r in db.execute("SELECT id, name, entity_id, type, subtype, retirement FROM accounts")}
        ctx["assets"] = {r["id"]: Asset(r["id"], r["kind"], r["symbol"], r["name"]) for r in db.execute("SELECT id, kind, symbol, name FROM assets")}
        ctx["prices"] = Prices(db.execute("SELECT asset_id, at, price, source, grade FROM prices"))
        ctx["closed"] = dict(db.execute("SELECT entity_id, closed_through FROM periods"))
        return ctx

    def _price(self, ctx, asset, day):
        a = ctx["assets"].get(asset)
        if a is None:
            return None
        price, _, _ = ctx["prices"].price(a, day)
        return price

    def classify(self):
        db = self._open()
        try:
            ctx = self._context(db)
            connections = {r["id"]: dict(r) for r in db.execute("SELECT * FROM exchange_connections WHERE status != 'removed'")}
            moved, days = defaultdict(Decimal), {}                # what each book entry moved of each asset on each account
            for account, asset, qty, amount, day_, entry in db.execute(
                    "SELECT l.account_id, l.asset_id, l.quantity, l.amount, e.occurred_on, e.id FROM lines l JOIN entries e ON e.id = l.entry_id "
                    "WHERE l.account_id IN (SELECT id FROM exchange_connections) AND e.status = 'posted' AND e.kind != 'opening'"):
                if asset == "USD" or asset is None:
                    moved[(account, "USD", entry)] += q(amount)
                elif qty is not None:
                    moved[(account, asset, entry)] += q(qty)
                days[entry] = day_
            seen = defaultdict(list)
            for (account, asset, entry), quantity in moved.items():
                if quantity != 0:
                    seen[(account, asset, store.text(quantity))].append((days[entry], entry))
            claimed = {(r[0], r[1]) for r in db.execute("SELECT connection_id, entry_id FROM exchange_entries WHERE entry_id IS NOT NULL")}
            groups = defaultdict(list)
            for r in db.execute("SELECT * FROM exchange_entries WHERE status IN ('new', 'waiting') ORDER BY time, id"):
                groups[(r["connection_id"], r["refid"])].append(dict(r))
            counts = Counter()
            for (cid, refid), rows in sorted(groups.items(), key=lambda kv: min(r["time"] for r in kv[1])):
                c = connections.get(cid)
                if c is None:
                    continue
                try:
                    with db:
                        outcome, reason, entry_id = self._take(db, ctx, c, rows, seen, claimed)
                        if outcome != "same":
                            db.execute(f"UPDATE exchange_entries SET status = ?, reason = ?, entry_id = coalesce(?, entry_id), updated_at = ? "
                                       f"WHERE id IN ({','.join('?' * len(rows))})", (outcome, reason, entry_id, now(), *[r["id"] for r in rows]))
                except (store.LedgerError, ValueError) as error:
                    outcome = "error"
                    with db:
                        db.execute(f"UPDATE exchange_entries SET reason = ? WHERE id IN ({','.join('?' * len(rows))})",
                                   (str(error)[:300], *[r["id"] for r in rows]))
                counts[outcome] += 1
            return {k: v for k, v in counts.items() if k != "same"}
        finally:
            db.close()

    def _covered(self, account, asset, quantity, day_, seen, claimed):
        when = date.fromisoformat(day_)
        for d, entry in sorted(seen.get((account, asset, store.text(quantity)), ()), key=lambda x: abs((date.fromisoformat(x[0]) - when).days)):
            if (account, entry) not in claimed and abs((date.fromisoformat(d) - when).days) <= MATCH_DAYS:
                claimed.add((account, entry))
                return entry
        return None

    def _take(self, db, ctx, c, rows, seen, claimed):
        """(status, reason, entry id) for one refid's entries."""
        account = c["id"]
        day_ = min(r["time"] for r in rows)[:10]
        age = (ctx["today"] - date.fromisoformat(day_)).days
        entity = ctx["accounts"][account]["entity_id"]
        closed = ctx["closed"].get(entity)
        net = defaultdict(Decimal)
        for r in rows:
            net[r["coin"]] += q(r["amount"]) - q(r["fee"])
        net = {k: v for k, v in net.items() if v != 0}
        kinds = {r["type"] for r in rows}
        if closed and day_ <= closed:
            return "before_start", "in a closed (filed) period: kept for review, never posted", None
        if not net and kinds <= INTERNAL | REWARDS:
            return "ignored", "moved between spot and staking or earn (the same coin)", None
        if any(k not in ("USD",) and k in ("EUR", "GBP", "CAD", "JPY") for k in net):
            return "unsupported", "a currency other than US dollars — enter it by hand", None
        # already in the books (the coin received, or the single coin moved — a transfer by the amount sent, its fee apart)
        moving = kinds <= {"deposit", "withdrawal"}
        gross = defaultdict(Decimal)
        for r in rows:
            gross[r["coin"]] += q(r["amount"])
        probe = list(gross.items()) if moving else ([(k, v) for k, v in net.items() if v > 0] or list(net.items()))
        for asset, quantity in probe:
            entry = self._covered(account, asset, quantity, day_, seen, claimed)
            if entry:
                fee = sum((q(r["fee"]) for r in rows if r["coin"] == asset), Decimal(0))
                if moving and fee and asset != "USD":
                    price = self._price(ctx, asset, day_)
                    if price is None:
                        return "covered", f"already in the books; the {asset} fee is not posted (no price) — enter it by hand", entry
                    self._fee(db, ctx, c, rows, asset, fee, price, day_)
                    return "covered", "already in the books; Kraken's fee posted apart", entry
                return "covered", "already in the books", entry
        if c["start"] and date.fromisoformat(day_) < date.fromisoformat(c["start"]) - timedelta(days=GRACE_DAYS):
            return "before_start", "before the account's feed start and not found in the books", None
        if kinds <= INTERNAL and len(net) == 1:
            return "unsupported", "a transfer inside Kraken that does not net to zero — enter it by hand", None
        if kinds & REWARDS or (kinds == {"earn"} and any(r["subtype"] == "reward" for r in rows)):
            if len(net) != 1 or next(iter(net.values())) < 0:
                return "unsupported", "a reward FinSoft cannot read — enter it by hand", None
            asset, quantity = next(iter(net.items()))
            price = self._price(ctx, asset, day_)
            if price is None:
                return self._wait_price(age, asset)
            return "posted", "staking or earn reward", self._reward(db, ctx, c, rows, asset, quantity, price, day_)
        if kinds & TRADES and len(net) == 2:
            (gave, out_q), (got, in_q) = sorted(net.items(), key=lambda kv: kv[1])
            if out_q >= 0 or in_q <= 0:
                return "unsupported", "a trade FinSoft cannot read — enter it by hand", None
            if gave == "USD":
                value = -out_q
            elif got == "USD":
                value = in_q
            else:
                p_in, p_out = self._price(ctx, got, day_), self._price(ctx, gave, day_)
                if p_in is None and p_out is None:
                    return self._wait_price(age, got)
                value = L.money(in_q * p_in) if p_in is not None else L.money(-out_q * p_out)
            return "posted", "trade", self._trade(db, ctx, c, rows, gave, -out_q, got, in_q, value, day_)
        if kinds <= {"deposit", "withdrawal"} and len(net) == 1:
            asset, quantity = next(iter(net.items()))
            if asset == "USD":
                entry = self._bank_transfer(db, ctx, c, rows, quantity, day_)
                if entry:
                    return "posted", "transfer with the bank", entry
            if age < WAIT_DAYS:
                return "waiting", ("waiting for the bank's side of the transfer" if asset == "USD"
                                   else "waiting for the wallet's side of the transfer (its own feed posts it)"), None
            return "unsupported", "a deposit or withdrawal not found in the books — enter it by hand", None
        return "unsupported", f"{', '.join(sorted(kinds))}: FinSoft cannot read it — enter it by hand", None

    def _wait_price(self, age, asset):
        if age < WAIT_DAYS:
            return "waiting", f"waiting for a price of {asset}", None
        return "unsupported", f"no price of {asset} for that day — enter it by hand", None

    # ---- posting -------------------------------------------------------------------------------------------
    def _ensure_asset(self, db, ctx, asset):
        if asset != "USD" and asset not in ctx["assets"]:
            db.execute("INSERT OR IGNORE INTO assets (id, kind, symbol, name) VALUES (?, 'crypto', ?, NULL)", (asset, asset))
            ctx["assets"][asset] = Asset(asset, "crypto", asset, None)

    def _income_account(self, db, ctx, entity, name, subtype, retired):
        return self._category(db, entity, "income", *L.category("income", subtype, name, retired))

    def _category(self, db, entity, type_, subtype, name):
        return system_account(db, entity, type_, subtype, name, ORIGIN)

    def _external(self, db, rows):
        ref = rows[0]["refid"]
        n = db.execute("SELECT count(*) FROM entries WHERE origin = ? AND (external_id = ? OR external_id LIKE ?)", (ORIGIN, ref, ref + "#%")).fetchone()[0]
        return ref if n == 0 else f"{ref}#{n}"

    @store.exact
    def _reward(self, db, ctx, c, rows, asset, quantity, price, day_):
        account = c["id"]
        entity = ctx["accounts"][account]["entity_id"]
        self._ensure_asset(db, ctx, asset)
        value = L.money(quantity * price)
        income = self._income_account(db, ctx, entity, "Crypto rewards and staking", "crypto_income", ctx["accounts"][account]["retirement"])
        line = Line(account, value, asset, quantity, "principal", action="Reward")
        entry_id = Ledger(db, self.actor).post(Entry(day_, "income", ORIGIN, [line, Line(income, -value, role="counter")],
                                                     occurred_at=min(r["time"] for r in rows), payee="Kraken",
                                                     memo=f"{rows[0]['type']} reward ({rows[0]['asset']})", external_id=self._external(db, rows)))
        L.add_lot(db, account, asset, day_, quantity, value, "income", line_id=line._id)
        return entry_id

    @store.exact
    def _trade(self, db, ctx, c, rows, gave, out_q, got, in_q, value, day_):
        account = c["id"]
        entity = ctx["accounts"][account]["entity_id"]
        retired = bool(ctx["accounts"][account]["retirement"])
        lines, reliefs = [], None
        if gave == "USD":
            lines.append(Line(account, -value, "USD", -value, "cash", action="Bought"))
        else:
            self._ensure_asset(db, ctx, gave)
            method = L.standing_method(db, account)
            picks = L.relieve(db, account, gave, out_q, day_, method)
            known = sum((p["cost"] for p in picks if p["cost"] is not None), Decimal(0))
            lines.append(Line(account, -known, gave, -out_q, "principal", action="Sold"))
            total = sum((p["quantity"] for p in picks), Decimal(0))
            shares = [L.money(value * p["quantity"] / total) for p in picks]
            shares[-1] += value - sum(shares, Decimal(0))
            gains = defaultdict(Decimal)
            for p, share in zip(picks, shares):
                gains[L.term(p["acquired_on"], day_) if p["cost"] is not None else None] += (p["cost"] or Decimal(0)) - share
            for term, gain in gains.items():
                if gain:
                    subtype, name = L.gain_account(term, retired)
                    lines.append(Line(self._category(db, entity, "income", subtype, name), gain, role="gain"))
            reliefs = (picks, method)
        if got == "USD":
            lines.append(Line(account, value, "USD", value, "cash", action="Sold"))
            new_line = None
        else:
            self._ensure_asset(db, ctx, got)
            new_line = Line(account, value, got, in_q, "principal", action="Bought")
            lines.append(new_line)
        entry_id = Ledger(db, self.actor).post(Entry(day_, "trade", ORIGIN, lines, occurred_at=min(r["time"] for r in rows), payee="Kraken",
                                                     memo=f"{'Bought' if gave == 'USD' else 'Sold' if got == 'USD' else 'Traded'} "
                                                          f"{gave if got == 'USD' else got}", external_id=self._external(db, rows)))
        if reliefs:
            L.record(db, entry_id, account, gave, reliefs[0], day_, "sale" if got == "USD" else "trade", reliefs[1], value)
        if new_line is not None:
            L.add_lot(db, account, got, day_, in_q, value, "purchase", line_id=new_line._id)
        return entry_id

    @store.exact
    def _fee(self, db, ctx, c, rows, asset, fee, price, day_):
        """Kraken's withdrawal fee in the coin: a disposal at market value against Network and exchange fees."""
        account = c["id"]
        entity = ctx["accounts"][account]["entity_id"]
        retired = bool(ctx["accounts"][account]["retirement"])
        value = L.money(fee * price)
        method = L.standing_method(db, account)
        picks = L.relieve(db, account, asset, fee, day_, method)
        known = sum((p["cost"] for p in picks if p["cost"] is not None), Decimal(0))
        lines = [Line(account, -known, asset, -fee, "fee")]
        gains = defaultdict(Decimal)
        total = sum((p["quantity"] for p in picks), Decimal(0))
        shares = [L.money(value * p["quantity"] / total) for p in picks]
        shares[-1] += value - sum(shares, Decimal(0))              # the last lot takes the rounding
        for p, share in zip(picks, shares):
            gains[L.term(p["acquired_on"], day_) if p["cost"] is not None else None] += (p["cost"] or Decimal(0)) - share
        for term, gain in gains.items():
            if gain:
                subtype, name = L.gain_account(term, retired)
                lines.append(Line(self._category(db, entity, "income", subtype, name), gain, role="gain"))
        lines.append(Line(self._category(db, entity, "expense", *L.category("expense", "fees", "Network and exchange fees", retired)), value,
                          role="counter"))
        entry_id = Ledger(db, self.actor).post(Entry(day_, "fee_only", ORIGIN, lines, occurred_at=min(r["time"] for r in rows), payee="Kraken",
                                                     memo=f"Withdrawal fee ({asset})", external_id=self._external(db, rows)))
        L.record(db, entry_id, account, asset, picks, day_, "network fee", method, value)
        return entry_id

    def _bank_transfer(self, db, ctx, c, rows, quantity, day_):
        """A dollar deposit (+) or withdrawal (−) paired with a connected bank account's transfer (the opposite
        amount within 5 days): both sides post through Transfers in transit."""
        from ..plaid.feed import BankFeed
        when = date.fromisoformat(day_)
        best = None
        for t in db.execute("SELECT t.* FROM bank_transactions t JOIN bank_accounts b ON b.id = t.bank_account_id WHERE t.amount = ? "
                            "AND t.pending = 0 AND t.status IN ('new', 'waiting', 'question') AND b.account_id IS NOT NULL AND b.mode = 'on' "
                            "AND b.ignored = 0", (store.text(quantity),)):
            gap = abs((date.fromisoformat(t["date"]) - when).days)
            if gap <= TRANSFER_DAYS and (best is None or gap < best[0]):
                best = (gap, dict(t))
        if best is None:
            return None
        t = best[1]
        account = c["id"]
        entity = ctx["accounts"][account]["entity_id"]
        bank_entity = db.execute("SELECT a.entity_id FROM bank_accounts b JOIN accounts a ON a.id = b.account_id WHERE b.id = ?",
                                 (t["bank_account_id"],)).fetchone()[0]
        if bank_entity != entity:
            return None                                       # across owners: answered on the bank's question
        transit = self._category(db, entity, "asset", "in_transit", "Transfers in transit")
        link = "kraken:" + rows[0]["refid"]
        entry_id = Ledger(db, self.actor).post(Entry(day_, "transfer", ORIGIN, [Line(account, quantity, "USD", quantity, "cash"),
                                                                                  Line(transit, -quantity, role="counter")],
                                                     occurred_at=min(r["time"] for r in rows), payee="Kraken",
                                                     memo="Deposit" if quantity > 0 else "Withdrawal", external_id=self._external(db, rows),
                                                     link_id=link))
        bank = BankFeed(self.ledger_path, None, actor=self.actor)
        bctx = bank._context(db)
        bank_entry = bank._post(db, bctx, t, {"action": "my_account", "account_id": account}, origin="feed:plaid")
        db.execute("UPDATE entries SET link_id = ? WHERE id = ?", (link, bank_entry))
        if t["status"] == "question" and t["question_id"]:
            db.execute("UPDATE questions SET status = 'answered', answer = ?, entry_id = ?, answered_at = ? WHERE id = ? AND status = 'open'",
                       (json.dumps({"action": "my_account", "account_id": account, "by_rule": True}), bank_entry, now(), t["question_id"]))
        db.execute("UPDATE bank_transactions SET status = 'posted', reason = ?, entry_id = ?, updated_at = ? WHERE id = ?",
                   (f"transfer with {ctx['accounts'][account]['name']}", bank_entry, now(), t["id"]))
        return entry_id

    # ---- status ----------------------------------------------------------------------------------------
    def status(self, db=None, book=None):
        own = db is None
        db = db or self._open()
        try:
            ctx = self._context(db)
            owners = ({r[0] for r in db.execute("SELECT entity_id FROM book_entities WHERE book_id = ?", (book,))} or {book}) if book else None
            out = []
            for c in db.execute("SELECT * FROM exchange_connections WHERE status != 'removed' ORDER BY label"):
                c = dict(c)
                account = ctx["accounts"].get(c["id"])
                if account is None or owners is not None and account["entity_id"] not in owners:
                    continue
                books = defaultdict(Decimal)
                for asset, qty, amount in db.execute("SELECT l.asset_id, l.quantity, l.amount FROM lines l JOIN entries e ON e.id = l.entry_id "
                                                     "WHERE l.account_id = ? AND e.status = 'posted'", (c["id"],)):
                    if asset in ("USD", None):
                        books["USD"] += q(amount)
                    elif qty is not None:
                        books[asset] += q(qty)
                kraken = defaultdict(Decimal)
                for code, amount in json.loads(c["balances"] or "{}").items():
                    kraken[coin(code)] += q(amount)
                today = ctx["today"].isoformat()
                coins, inst_value, book_value, differ = [], Decimal(0), Decimal(0), 0
                for asset in sorted(set(books) | set(kraken)):
                    k, b = kraken.get(asset, Decimal(0)), books.get(asset, Decimal(0))
                    if k == 0 and b == 0:
                        continue
                    price = Decimal(1) if asset == "USD" else self._price(ctx, asset, today)
                    if price is not None:
                        inst_value += k * price
                        book_value += b * price
                    match = abs(k - b) < Decimal("0.00000001")
                    differ += not match
                    coins.append({"coin": asset, "kraken": store.text(k), "books": store.text(b), "matches": match})
                counts = dict(db.execute("SELECT status, count(*) FROM exchange_entries WHERE connection_id = ? GROUP BY 1", (c["id"],)).fetchall())
                out.append({"id": c["id"], "account": account["name"], "exchange": "Kraken", "status": c["status"], "error": c["error"],
                            "last_sync_at": c["last_sync_at"], "start": c["start"], "institution_value": store.text(inst_value.quantize(Decimal("0.01"))),
                            "books_value": store.text(book_value.quantize(Decimal("0.01"))),
                            "difference": store.text((inst_value - book_value).quantize(Decimal("0.01"))), "coins_differ": differ, "coins": coins,
                            "counts": counts})
            return {"connections": out, "found_keys": self.found_keys(db)}
        finally:
            if own:
                db.close()
