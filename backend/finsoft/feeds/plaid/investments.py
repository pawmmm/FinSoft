"""Brokerage and retirement accounts through Plaid Investments (part of the bank feed, ``BankFeed``).

Sync (``_sync_investments``): ``/investments/holdings/get`` gives the broker's positions and Plaid's securities
(kept in ``bank_holdings`` and ``bank_securities``; the broker's prices of identified securities go to the price
table); ``/investments/transactions/get`` gives up to 24 months of investment transactions (then the last 30 days
again at every sync). Cash movements — dividends, interest, capital gain distributions, fees, taxes, deposits and
withdrawals — are staged in ``bank_transactions`` with a Plaid-like category and classified exactly like a bank's
(already in the books, transfer pairing with connected accounts, rules, history, questions). Trades of securities
are staged in ``bank_trades``; buying or selling a cash-equivalent (a sweep fund) only moves cash and is ignored.

Classification of trades (``_classify_trades``), oldest first:

- the security is not identified yet — waits; FinSoft identifies a security by its ticker (one of the ledger's
  securities with that symbol), otherwise asks once per security (one of yours, or a new security);
- already in the books — an entry on the account moving the same quantity of that security within 4 days;
- more than 14 days before the account's start and not found — kept for review;
- a purchase — the security at the cost Plaid reports (fees included) against cash, opening a lot;
- a sale — lots relieved first in, first out (a connected brokerage account is a broker's custody), proceeds to
  cash, the gain or loss by term; a shortfall no lot covers is recorded with unknown basis, never invented;
- anything else that moves shares (a transfer of shares, a split, a merger, a cancellation) is ``unsupported``:
  kept for the owner to enter by hand, never posted unasked.

A new brokerage account (not in the ledger before) starts on the day it is mapped; its opening — the broker's
positions at the broker's cost (unknown where the broker reports none) and cash — is a question. The holdings
check compares the books' quantity of every security, and cash, with the broker's.
"""

import json
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal

from ...ledger import store
from ...ledger.store import Entry, Ledger, Line, new_id, now
from .. import lots as L

HISTORY_DAYS = 730
OVERLAP_DAYS = 30
SECURITY_TRADES = {"buy", "sell"}
WAIT_DAYS = 7                     # coins moved in or out wait this long for a wallet's feed to post the transfer
REWARDS = {"dividend", "qualified dividend", "non-qualified dividend", "interest", "staking", "reward", "rewards", "income",
           "dividend reinvestment", "interest reinvestment"}
MOVES = {"transfer", "deposit", "withdrawal", "send", "receive", "contribution", "distribution"}
CASH_CATEGORIES = {               # Plaid investment subtype → (category, detailed) as a bank transaction carries them
    "dividend": ("INCOME", "INCOME_DIVIDENDS"), "qualified dividend": ("INCOME", "INCOME_DIVIDENDS"),
    "non-qualified dividend": ("INCOME", "INCOME_DIVIDENDS"), "interest": ("INCOME", "INCOME_INTEREST_EARNED"),
    "long-term capital gain": ("INCOME", "INCOME_LONG_TERM_CAPITAL_GAIN"),
    "short-term capital gain": ("INCOME", "INCOME_SHORT_TERM_CAPITAL_GAIN"),
    "tax": ("GOVERNMENT_AND_NON_PROFIT", "GOVERNMENT_AND_NON_PROFIT_TAX_PAYMENT"),
    "tax withheld": ("GOVERNMENT_AND_NON_PROFIT", "GOVERNMENT_AND_NON_PROFIT_TAX_PAYMENT"),
}
BROKER_NAMES = {"INCOME_DIVIDENDS": "Dividend income", "INCOME_INTEREST_EARNED": "Interest income",
                "INCOME_LONG_TERM_CAPITAL_GAIN": "Long-term capital gain distributions",
                "INCOME_SHORT_TERM_CAPITAL_GAIN": "Short-term capital gain distributions"}
RETIREMENT_SUBTYPES = {"401a", "401k", "403b", "457b", "ira", "roth", "roth 401k", "sep ira", "simple ira", "sarsep", "keogh",
                       "pension", "profit sharing plan", "retirement", "thrift savings plan", "rrsp", "rrif", "lira", "lif", "prif", "rlif"}
BROKER_INCOME = {                 # detailed category → words of the income category the books use for it
    "INCOME_DIVIDENDS": ("dividend",), "INCOME_INTEREST_EARNED": ("interest",),
    "INCOME_LONG_TERM_CAPITAL_GAIN": ("long-term capital gain", "capital gain"),
    "INCOME_SHORT_TERM_CAPITAL_GAIN": ("short-term capital gain", "capital gain"),
}


def q(value):
    return Decimal(str(value))


def money(value):
    return None if value is None else store.text(q(value))


class InvestmentsMixin:
    # ---- sync ---------------------------------------------------------------------------------------------
    def _sync_investments(self, plaid, item):
        access = self._token(item["id"])
        held = plaid.holdings(access)
        today = self._today()
        since = item["cursor"][4:] if (item.get("cursor") or "").startswith("inv:") else None
        start = (min(today, date.fromisoformat(since)) - timedelta(days=OVERLAP_DAYS)) if since \
            else today - timedelta(days=HISTORY_DAYS)
        status, txs = "HISTORICAL_UPDATE_COMPLETE", None
        try:
            txs = plaid.investment_transactions(access, start.isoformat(), today.isoformat())
        except Exception as error:                        # PRODUCT_NOT_READY: the history is still being gathered
            if getattr(error, "code", None) != "PRODUCT_NOT_READY":
                raise
            status = "PRODUCT_NOT_READY"
        updated, failed = self._bank_status(plaid, access, "investments")
        db = self._open()
        try:
            with db:
                self._accounts(db, item["id"], (held.get("accounts") or []) + ((txs or {}).get("accounts") or []))
                self._securities(db, (held.get("securities") or []) + ((txs or {}).get("securities") or []))
                self._holdings(db, held)
                counts = self._stage_investments(db, item["id"], (txs or {}).get("investment_transactions") or []) if txs else Counter()
                db.execute("UPDATE bank_items SET cursor = ?, update_status = ?, status = 'ok', error = NULL, last_sync_at = ?, "
                           "bank_updated_at = coalesce(?, bank_updated_at), bank_failed_at = coalesce(?, bank_failed_at) WHERE id = ?",
                           ("inv:" + today.isoformat() if txs is not None else item.get("cursor"), status, now(), updated, failed,
                            item["id"]))
        finally:
            db.close()
        return counts

    def _securities(self, db, securities):
        stamp = now()
        for s in securities:
            db.execute("INSERT INTO bank_securities (id, ticker, name, cusip, isin, type, cash_equivalent, close_price, close_price_as_of, "
                       "updated_at) VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET ticker = excluded.ticker, name = excluded.name, "
                       "cusip = excluded.cusip, isin = excluded.isin, type = excluded.type, cash_equivalent = excluded.cash_equivalent, "
                       "close_price = coalesce(excluded.close_price, close_price), close_price_as_of = coalesce(excluded.close_price_as_of, "
                       "close_price_as_of), updated_at = excluded.updated_at",
                       (s["security_id"], s.get("ticker_symbol"), s.get("name"), s.get("cusip"), s.get("isin"), s.get("type"),
                        int(bool(s.get("is_cash_equivalent")) or s.get("type") == "cash"), money(s.get("close_price")),
                        s.get("close_price_as_of"), stamp))

    def _holdings(self, db, held):
        """Replace the broker's positions of the accounts in this response; store its prices of identified securities."""
        stamp = now()
        accounts = {a["account_id"] for a in held.get("accounts") or []}
        for aid in accounts:
            db.execute("DELETE FROM bank_holdings WHERE bank_account_id = ?", (aid,))
        for h in held.get("holdings") or []:
            if h["account_id"] not in accounts:
                continue
            db.execute("INSERT INTO bank_holdings (bank_account_id, security_id, quantity, price, price_as_of, value, cost_basis, currency, "
                       "updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                       (h["account_id"], h["security_id"], money(h.get("quantity") or 0), money(h.get("institution_price")),
                        h.get("institution_price_as_of"), money(h.get("institution_value")), money(h.get("cost_basis")),
                        h.get("iso_currency_code") or h.get("unofficial_currency_code"), stamp))
        self._broker_prices(db)

    def _broker_prices(self, db, security_id=None):
        """The broker's price of each identified security it holds, into the price table (one a day per broker)."""
        for h in db.execute("SELECT h.price, h.price_as_of, s.asset_id, i.institution FROM bank_holdings h JOIN bank_securities s ON s.id = h.security_id "
                            "JOIN bank_accounts b ON b.id = h.bank_account_id JOIN bank_items i ON i.id = b.item_id "
                            "WHERE s.asset_id IS NOT NULL AND s.cash_equivalent = 0 AND h.price IS NOT NULL AND (? IS NULL OR s.id = ?)",
                            (security_id, security_id)).fetchall():
            day = (h["price_as_of"] or self._today().isoformat())[:10]
            db.execute("INSERT OR IGNORE INTO prices (asset_id, at, price, source, grade) VALUES (?,?,?,?, 'market')",
                       (h["asset_id"], day + "T23:59:59Z", h["price"], f"Plaid ({h['institution'] or 'broker'})"))

    def _stage_investments(self, db, item_id, txs):
        counts = Counter()
        stamp = now()
        for t in txs:
            if not db.execute("SELECT 1 FROM bank_accounts WHERE id = ?", (t["account_id"],)).fetchone():
                db.execute("INSERT INTO bank_accounts (id, item_id, created_at) VALUES (?,?,?)", (t["account_id"], item_id, stamp))
            sec = db.execute("SELECT * FROM bank_securities WHERE id = ?", (t.get("security_id"),)).fetchone() if t.get("security_id") else None
            kind, sub = (t.get("type") or "").lower(), (t.get("subtype") or "").lower()
            moves_shares = sec is not None and not sec["cash_equivalent"] and (kind in SECURITY_TRADES or q(t.get("quantity") or 0) != 0)
            if moves_shares:
                counts[self._stage_trade(db, t, stamp)] += 1
            elif sec is not None and sec["cash_equivalent"] and kind in SECURITY_TRADES:
                counts[self._stage_trade(db, t, stamp, sweep=True)] += 1
            else:
                counts[self._stage_cash(db, t, sec, kind, sub, stamp)] += 1
        return counts

    def _stage_trade(self, db, t, stamp, sweep=False):
        values = (t["account_id"], t.get("security_id"), t["date"], t.get("type"), t.get("subtype"), money(t.get("quantity") or 0),
                  money(t.get("price")), money(t.get("amount") or 0), money(t.get("fees")), t.get("name"),
                  t.get("iso_currency_code") or t.get("unofficial_currency_code"), json.dumps(t))
        old = db.execute("SELECT * FROM bank_trades WHERE id = ?", (t["investment_transaction_id"],)).fetchone()
        if old is None:
            db.execute("INSERT INTO bank_trades (id, bank_account_id, security_id, date, type, subtype, quantity, price, amount, fees, name, "
                       "currency, payload, status, reason, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (t["investment_transaction_id"],) + values +
                       (("ignored", "buys or sells a cash sweep: only cash moves") if sweep else ("new", None)) + (stamp, stamp))
            return "added"
        changed = (old["quantity"], old["amount"], old["date"], old["security_id"]) != (values[5], values[7], values[2], values[1])
        db.execute("UPDATE bank_trades SET bank_account_id = ?, security_id = ?, date = ?, type = ?, subtype = ?, quantity = ?, price = ?, "
                   "amount = ?, fees = ?, name = ?, currency = ?, payload = ?, updated_at = ? WHERE id = ?", values + (stamp, old["id"]))
        if changed and not sweep:
            if old["status"] == "posted" and old["entry_id"]:
                self._void_trade(db, old["entry_id"], "changed by the institution")
            db.execute("UPDATE bank_trades SET status = 'new', reason = 'changed by the institution', entry_id = NULL WHERE id = ?", (old["id"],))
        return "modified"

    def _stage_cash(self, db, t, sec, kind, sub, stamp):
        """A cash movement of a brokerage account, staged as a bank transaction (same classification). A dividend
        paid in shares of a cash-equivalent fund (a money market fund: no cash amount, a quantity of shares) is that
        many shares at the fund's price as Plaid reports it."""
        amount = q(t.get("amount") or 0)
        if amount == 0 and sec is not None and sec["cash_equivalent"] and q(t.get("quantity") or 0) != 0 and sec["close_price"]:
            amount = -q(t["quantity"]) * q(sec["close_price"])
            t = {**t, "amount": float(amount), "cash_fund": {"quantity": t["quantity"], "price": sec["close_price"]}}
            text = (t.get("name") or "").upper()
            sub = "dividend" if "DIVIDEND" in text else ("interest" if "INTEREST" in text else sub)
        if sub in CASH_CATEGORIES:
            category = CASH_CATEGORIES[sub]
        elif kind == "fee" or "fee" in sub:
            category = ("BANK_FEES", "BANK_FEES_OTHER_BANK_FEES")
        elif kind in ("cash", "transfer") or sub in ("deposit", "withdrawal", "contribution", "distribution", "transfer"):
            category = ("TRANSFER_OUT", "TRANSFER_OUT_ACCOUNT_TRANSFER") if amount > 0 else ("TRANSFER_IN", "TRANSFER_IN_ACCOUNT_TRANSFER")
        else:
            category = ("OTHER", "OTHER_OTHER")
        row = {"transaction_id": t["investment_transaction_id"], "account_id": t["account_id"], "date": t["date"], "authorized_date": None,
               "amount": str(amount), "iso_currency_code": t.get("iso_currency_code"),
               "unofficial_currency_code": t.get("unofficial_currency_code"), "name": t.get("name"),
               "merchant_name": sec["name"] if sec is not None and category[0] == "INCOME" else None, "merchant_entity_id": None,
               "pending": False, "pending_transaction_id": None, "original_description": t.get("name"),
               "personal_finance_category": {"primary": category[0], "detailed": category[1]}, "investment": t}
        before = db.execute("SELECT 1 FROM bank_transactions WHERE id = ?", (row["transaction_id"],)).fetchone()
        self._stage(db, None, [row], [], [])
        return "modified" if before else "added"

    # ---- securities ----------------------------------------------------------------------------------------
    def _identify_securities(self, db, ctx):
        """Map Plaid's securities that matter — held now, or traded since an account's start — to the ledger's: by
        ticker when exactly one of the ledger's securities has it, else a question (once per security). A security
        seen only in history before the start is not asked about (its trades are kept for review), and a question
        about one that no longer matters is withdrawn."""
        from .feed import GRACE_DAYS
        counts = Counter()
        rows = db.execute(
            "SELECT DISTINCT s.*, b.account_id AS ledger_account FROM bank_securities s JOIN ("
            "SELECT security_id, bank_account_id FROM bank_holdings WHERE CAST(quantity AS REAL) != 0 "
            "UNION SELECT t.security_id, t.bank_account_id FROM bank_trades t JOIN bank_accounts a ON a.id = t.bank_account_id "
            "WHERE t.status NOT IN ('ignored', 'unsupported') AND (a.start IS NULL OR t.date >= date(a.start, ?))) x "
            "ON x.security_id = s.id JOIN bank_accounts b ON b.id = x.bank_account_id "
            "WHERE s.asset_id IS NULL AND s.cash_equivalent = 0 AND b.account_id IS NOT NULL AND b.ignored = 0",
            (f"-{GRACE_DAYS} days",)).fetchall()
        needed = {r["id"] for r in rows}
        for qid, external in db.execute("SELECT id, external_id FROM questions WHERE origin = 'bank' AND kind = 'investment_security' "
                                        "AND status = 'open'").fetchall():
            if external.split(":", 1)[1] not in needed:
                db.execute("UPDATE questions SET status = 'dismissed', answered_at = ?, answer = ? WHERE id = ?",
                           (now(), json.dumps({"action": "withdrawn", "why": "not held, and traded only before the account's start"}), qid))
                counts["security_question_withdrawn"] += 1
        seen = set()
        for s in rows:
            if s["id"] in seen:
                continue
            seen.add(s["id"])
            matches = self._asset_by_ticker(db, s)
            if len(matches) == 1:
                db.execute("UPDATE bank_securities SET asset_id = ? WHERE id = ?", (matches[0], s["id"]))
                Ledger(db, self.actor).log("security_map", s["id"], {"asset_id": matches[0], "by": "ticker"})
                self._broker_prices(db, s["id"])
                counts["security_identified"] += 1
                continue
            external = "security:" + s["id"]
            if db.execute("SELECT 1 FROM questions WHERE origin = 'bank' AND external_id = ?", (external,)).fetchone():
                continue
            account = s["ledger_account"]
            candidates = [dict(r) for r in db.execute(
                "SELECT a.id, a.symbol, a.name, (SELECT sum(CAST(l.quantity AS REAL)) FROM lines l JOIN entries e ON e.id = l.entry_id "
                "WHERE l.account_id = ? AND l.asset_id = a.id AND e.status = 'posted') AS held FROM assets a WHERE a.kind IN ('security', 'crypto') "
                "AND (upper(a.symbol) = upper(?) OR a.id IN (SELECT l.asset_id FROM lines l JOIN entries e ON e.id = l.entry_id "
                "WHERE l.account_id = ? AND e.status = 'posted' GROUP BY l.asset_id HAVING abs(sum(CAST(l.quantity AS REAL))) > 1e-9)) "
                "ORDER BY a.symbol, a.name", (account, s["ticker"] or "", account))]
            for c in candidates:
                c["held"] = None if c["held"] is None else store.text(q(round(c["held"], 9)))
            label = s["ticker"] or s["name"] or "a security"
            payload = {"tx": {"network": "bank", "tx_hash": external, "note": None, "failed": False, "movements": []},
                       "display": [], "options": ["existing", "new"],
                       "security": {"ticker": s["ticker"], "name": s["name"], "cusip": s["cusip"], "isin": s["isin"], "type": s["type"]},
                       "candidates": candidates}
            db.execute("INSERT INTO questions (id, kind, status, account_id, occurred_at, summary, payload, origin, external_id, created_at) "
                       "VALUES (?, 'investment_security', 'open', ?, ?, ?, ?, 'bank', ?, ?)",
                       (new_id("q"), account, now(), f"{ctx['accounts'][account]['name']}: which security is {label}?",
                        json.dumps(payload), external, now()))
            counts["security_question"] += 1
        return counts

    def _asset_by_ticker(self, db, s):
        """The ledger's asset a Plaid security is: a security with the ticker as its symbol, or — for a coin at an
        exchange — the coin itself (the asset with that symbol as its id, else the only coin with that symbol)."""
        ticker = (s["ticker"] or "").strip()
        if not ticker:
            return []
        if (s["type"] or "").lower() in ("cryptocurrency", "crypto"):
            coin = ticker.upper().removeprefix("CUR:")
            exact = db.execute("SELECT id FROM assets WHERE kind = 'crypto' AND id = ? AND excluded IS NULL", (coin,)).fetchone()
            if exact:
                return [exact[0]]
            return [r[0] for r in db.execute("SELECT id FROM assets WHERE kind = 'crypto' AND excluded IS NULL AND upper(symbol) = ?", (coin,))]
        return [r[0] for r in db.execute("SELECT id FROM assets WHERE kind = 'security' AND upper(symbol) = upper(?)", (ticker,))]

    def _answer_security(self, db, row, payload, answer):
        sid = row["external_id"].split(":", 1)[1]
        sec = db.execute("SELECT * FROM bank_securities WHERE id = ?", (sid,)).fetchone()
        if answer["action"] == "existing":
            asset = db.execute("SELECT id FROM assets WHERE id = ? AND kind IN ('security', 'crypto')", (answer.get("asset_id"),)).fetchone()
            if asset is None:
                raise ValueError("Choose one of your securities or coins")
            asset_id = asset[0]
        else:
            coin = (sec["type"] or "").lower() in ("cryptocurrency", "crypto")
            asset_id = ("crypto:" if coin else "security:") + new_id("s")[2:]
            db.execute("INSERT INTO assets (id, kind, symbol, name) VALUES (?, ?, ?, ?)",
                       (asset_id, "crypto" if coin else "security", (sec["ticker"] or "").removeprefix("CUR:") or None, sec["name"]))
            Ledger(db, self.actor).log("asset_add", asset_id, {"symbol": sec["ticker"], "name": sec["name"], "from": "plaid"})
        db.execute("UPDATE bank_securities SET asset_id = ? WHERE id = ?", (asset_id, sid))
        Ledger(db, self.actor).log("security_map", sid, {"asset_id": asset_id, "by": "owner"})
        self._broker_prices(db, sid)
        return asset_id

    # ---- trades --------------------------------------------------------------------------------------------
    def _classify_trades(self, db, ctx, claimed):
        counts = Counter()
        securities = {r["id"]: dict(r) for r in db.execute("SELECT * FROM bank_securities")}
        seen = defaultdict(lambda: defaultdict(list))         # (account, asset) -> quantity -> [(day, entry)]
        moved, days = defaultdict(Decimal), {}                # what each entry moved of each asset on the account
        for r in db.execute("SELECT l.account_id, l.asset_id, l.quantity, e.occurred_on, e.id FROM lines l JOIN entries e ON e.id = l.entry_id "
                            "JOIN accounts a ON a.id = l.account_id WHERE a.subtype IN ('investment', 'crypto_exchange') AND e.status = 'posted' "
                            "AND l.quantity IS NOT NULL AND l.asset_id IS NOT NULL AND l.asset_id != 'USD' AND e.kind != 'opening'"):
            moved[(r[0], r[1], r[4])] += q(r[2])
            days[r[4]] = r[3]
        for (account, asset, entry), quantity in moved.items():
            if quantity != 0:
                seen[(account, asset)][store.text(quantity)].append((days[entry], entry))
        for t in [dict(r) for r in db.execute("SELECT * FROM bank_trades WHERE status IN ('new', 'unmapped', 'waiting', 'before_start', "
                                              "'unsupported') "
                                              "ORDER BY date, id")]:
            try:
                with db:
                    outcome = self._take_trade(db, ctx, t, securities, seen, claimed)
            except (store.LedgerError, ValueError) as error:
                outcome = "error"
                with db:
                    db.execute("UPDATE bank_trades SET reason = ? WHERE id = ?", (str(error)[:300], t["id"]))
            counts[outcome] += 1
        return counts

    def _set_trade(self, db, t, status, reason=None, entry_id=None):
        db.execute("UPDATE bank_trades SET status = ?, reason = ?, entry_id = coalesce(?, entry_id), updated_at = ? WHERE id = ?",
                   (status, reason, entry_id, now(), t["id"]))
        t["status"] = status

    def _take_trade(self, db, ctx, t, securities, seen, claimed):
        from .feed import GRACE_DAYS, MATCH_DAYS, day
        bank = ctx["bank"].get(t["bank_account_id"])
        was = t["status"]
        if bank is not None and bank["ignored"]:
            self._set_trade(db, t, "ignored", "account ignored: not part of these books")
            return "ignored"
        if bank is None or not bank["account_id"]:
            if was != "unmapped":
                self._set_trade(db, t, "unmapped", "the account is not mapped to one of yours yet")
            return "unmapped"
        if bank["mode"] == "off":
            self._set_trade(db, t, "ignored", "account switched off")
            return "off"
        account = bank["account_id"]
        sec = securities.get(t["security_id"]) or {}
        asset = sec.get("asset_id")
        closed = Ledger(db).closed_through(ctx["accounts"][account]["entity_id"])
        if closed and t["date"] <= closed:
            if was != "before_start":
                self._set_trade(db, t, "before_start", "in a closed (filed) period: kept for review, never posted")
            return "before_start" if was != "before_start" else "same"
        if asset is None:
            if bank["start"] and day(t["date"]) < day(bank["start"]) - timedelta(days=GRACE_DAYS):
                if was != "before_start":
                    self._set_trade(db, t, "before_start", "before the account's feed start (its security is not identified)")
                return "before_start" if was != "before_start" else "same"
            if was != "waiting":
                self._set_trade(db, t, "waiting", "waiting for the security to be identified (a question)")
            return "waiting"
        quantity, when = q(t["quantity"]), day(t["date"])
        for d, entry_id in sorted(seen[(account, asset)].get(store.text(quantity), ()), key=lambda x: abs((day(x[0]) - when).days)):
            if (account, entry_id) not in claimed and abs((day(d) - when).days) <= MATCH_DAYS:
                claimed.add((account, entry_id))
                self._set_trade(db, t, "covered", "already in the books", entry_id=entry_id)
                return "covered"
        if was == "before_start":
            return "same"
        if bank["start"] and when < day(bank["start"]) - timedelta(days=GRACE_DAYS):
            self._set_trade(db, t, "before_start", "before the account's feed start and not found in the books")
            return "before_start"
        if (t["currency"] or "USD") != "USD":                # checked once it matters: old history is only kept
            self._set_trade(db, t, "unsupported", f"{t['currency']}: only US dollar trades are read — enter it by hand")
            return "unsupported"
        kind, sub = (t["type"] or "").lower(), (t["subtype"] or "").lower()
        if kind not in SECURITY_TRADES and quantity > 0 and t["price"] and (sub in REWARDS or kind == "cash"):
            entry_id = self._post_reward(db, ctx, t, account, asset, sec)     # staking, a dividend paid in kind: income at its value
            self._set_trade(db, t, "posted", "received as income", entry_id=entry_id)
            claimed.add((account, entry_id))
            return "posted"
        if kind not in SECURITY_TRADES and (kind in ("transfer", "cash") or sub in MOVES) and quantity != 0 \
                and (ctx["today"] - when).days < WAIT_DAYS:
            if was != "waiting":                                  # coins sent to or from a wallet: its feed posts the transfer
                self._set_trade(db, t, "waiting", "waiting for the other side of the transfer (a wallet's feed)")
            return "waiting"
        if kind not in SECURITY_TRADES or (kind == "buy") != (quantity > 0) or quantity == 0:
            self._set_trade(db, t, "unsupported", f"{t['subtype'] or t['type']}: moved without a purchase or sale and not found in the "
                                                  "books — enter it by hand")
            return "unsupported"
        entry_id = self._post_trade(db, ctx, t, account, asset, sec)
        self._set_trade(db, t, "posted", "bought" if quantity > 0 else "sold", entry_id=entry_id)
        claimed.add((account, entry_id))
        return "posted"

    @store.exact
    def _post_trade(self, db, ctx, t, account, asset, sec):
        quantity, amount = q(t["quantity"]), q(t["amount"])
        entity = ctx["accounts"][account]["entity_id"]
        payee, memo = sec.get("name") or sec.get("ticker"), t["name"]
        lines, reliefs, new_lot = [], None, None
        if quantity > 0:                                       # a purchase: cost = the cash paid (fees included)
            cost = amount
            line = Line(account, cost, asset, quantity, "principal", action="Bought")
            lines += [line, Line(account, -cost, "USD", -cost, "cash", action="Bought")]
            new_lot = (line, cost)
            kind = "Bought"
        else:                                                  # a sale: proceeds = the cash received (fees deducted)
            proceeds = -amount
            method = L.standing_method(db, account)
            picks = L.relieve(db, account, asset, -quantity, t["date"], method)
            known = sum((p["cost"] for p in picks if p["cost"] is not None), Decimal(0))
            lines.append(Line(account, -known, asset, quantity, "principal", action="Sold"))
            total = sum((p["quantity"] for p in picks), Decimal(0))
            shares = [L.money(proceeds * p["quantity"] / total) for p in picks]
            shares[-1] += proceeds - sum(shares, Decimal(0))
            gains = defaultdict(Decimal)
            for p, share in zip(picks, shares):
                gains[L.term(p["acquired_on"], t["date"]) if p["cost"] is not None else None] += (p["cost"] or Decimal(0)) - share
            retired = L.retirement(db, account)
            for term, gain in gains.items():
                if gain:
                    subtype, name = L.gain_account(term, retired)
                    lines.append(Line(self._account(db, entity, "income", subtype, name), gain, role="gain"))
            lines.append(Line(account, proceeds, "USD", proceeds, "cash", action="Sold"))
            reliefs = (picks, method, proceeds)
            kind = "Sold"
        entry_id = Ledger(db, self.actor).post(Entry(t["date"], kind, "feed:plaid", lines, payee=payee, memo=memo,
                                                     external_id=self._external(db, t)))
        if new_lot:
            L.add_lot(db, account, asset, t["date"], quantity, new_lot[1], "purchase", line_id=new_lot[0]._id)
        if reliefs:
            L.record(db, entry_id, account, asset, reliefs[0], t["date"], "sale", reliefs[1], reliefs[2])
        return entry_id

    @store.exact
    def _post_reward(self, db, ctx, t, account, asset, sec):
        """Coins or shares received as income (staking rewards, a dividend paid in kind): income at the quantity
        times the price Plaid reports, opening a lot at that value."""
        quantity = q(t["quantity"])
        value = L.money(quantity * q(t["price"]))
        entity = ctx["accounts"][account]["entity_id"]
        retired = L.retirement(db, account)
        coin = asset in ctx.get("coins", ()) or db.execute("SELECT kind FROM assets WHERE id = ?", (asset,)).fetchone()[0] == "crypto"
        income = self._account(db, entity, "income", *L.category("income", "crypto_income" if coin else "category",
                                                                  "Crypto rewards and staking" if coin else "Dividend income", retired))
        line = Line(account, value, asset, quantity, "principal", action="Reward" if coin else "ReinvDiv")
        entry_id = Ledger(db, self.actor).post(Entry(t["date"], "income", "feed:plaid", [line, Line(income, -value, role="counter")],
                                                     payee=sec.get("name") or sec.get("ticker"), memo=t["name"],
                                                     external_id=self._external(db, t)))
        L.add_lot(db, account, asset, t["date"], quantity, value, "income", line_id=line._id)
        return entry_id

    @store.exact
    def _void_trade(self, db, entry_id, why):
        """Void a trade's entry: relieved quantities back to their lots, lots it opened removed, reliefs dropped."""
        for r in db.execute("SELECT * FROM reliefs WHERE entry_id = ?", (entry_id,)).fetchall():
            if r["lot_id"]:
                lot = db.execute("SELECT quantity, cost FROM lots WHERE id = ?", (r["lot_id"],)).fetchone()
                db.execute("UPDATE lots SET quantity = ?, cost = ? WHERE id = ?",
                           (store.text(q(lot["quantity"]) + q(r["quantity"])),
                            None if lot["cost"] is None or r["cost"] is None else store.text(q(lot["cost"]) + q(r["cost"])), r["lot_id"]))
        used = db.execute("SELECT 1 FROM lots WHERE line_id IN (SELECT id FROM lines WHERE entry_id = ?) AND quantity != original_quantity",
                          (entry_id,)).fetchone()
        if used:
            raise ValueError("A lot this trade opened was sold since; void the later sale first")
        db.execute("DELETE FROM reliefs WHERE entry_id = ?", (entry_id,))
        db.execute("DELETE FROM lots WHERE line_id IN (SELECT id FROM lines WHERE entry_id = ?)", (entry_id,))
        db.execute("UPDATE entries SET status = 'void' WHERE id = ?", (entry_id,))
        Ledger(db, self.actor).log("void", entry_id, {"why": why})

    # ---- broker income -------------------------------------------------------------------------------------
    def _broker_plan(self, db, ctx, t):
        """Dividends, interest and capital gain distributions at a brokerage account post to the income category the
        books use for them on this account (else one named for them); None when there is none."""
        bank = ctx["bank"][t["bank_account_id"]]
        words = BROKER_INCOME.get(t["category_detailed"])
        if bank["product"] != "investments" or not words or q(t["amount"]) >= 0:
            return None
        account = bank["account_id"]
        entity = ctx["accounts"][account]["entity_id"]
        if L.retirement(db, account):                     # inside a retirement account: its own category, never taxable income
            _, name = L.category("income", "category", BROKER_NAMES[t["category_detailed"]], True)
            category = self._account(db, entity, "income", "category", name)
            if category not in ctx["accounts"]:
                ctx["accounts"][category] = {"id": category, "name": name, "entity_id": entity, "type": "income", "subtype": "category",
                                             "is_financial": 0, "parent_id": None, "origin_ref": None, "entity": None}
            return {"action": "income", "category_id": category, "sure": True,
                    "why": "the broker reports it as such (inside a retirement account)"}
        fits = lambda c: c and c["type"] == "income" and c["entity_id"] == entity and any(w in c["name"].lower() for w in words)
        used = Counter()
        for (category,) in db.execute(
                "SELECT o.account_id FROM lines l JOIN entries e ON e.id = l.entry_id JOIN lines o ON o.entry_id = e.id AND o.id != l.id "
                "WHERE l.account_id = ? AND e.status = 'posted' AND l.asset_id = 'USD' AND "
                "(SELECT count(*) FROM lines x WHERE x.entry_id = e.id) = 2", (account,)):
            if fits(ctx["accounts"].get(category)):
                used[category] += 1
        if used:
            return {"action": "income", "category_id": used.most_common(1)[0][0], "sure": True, "why": "the broker reports it as such"}
        for c in sorted(ctx["accounts"].values(), key=lambda c: (c["parent_id"] is not None, c["name"])):
            if c["subtype"] == "category" and fits(c) and words[0] in c["name"].lower():
                return {"action": "income", "category_id": c["id"], "sure": True, "why": "the broker reports it as such"}
        return None

    # ---- the holdings check --------------------------------------------------------------------------------
    def _positions(self, db, b):
        """The broker's positions against the books': quantities, the broker's value and cost, the lots' cost."""
        account = b["account_id"]
        books = defaultdict(Decimal)
        cash = Decimal(0)
        if account:
            for asset, qty, amount in db.execute("SELECT l.asset_id, l.quantity, l.amount FROM lines l JOIN entries e ON e.id = l.entry_id "
                                                 "WHERE l.account_id = ? AND e.status = 'posted'", (account,)):
                if asset == "USD" or asset is None:
                    cash += q(amount)
                elif qty is not None:
                    books[asset] += q(qty)
        out, broker_cash, mapped = [], Decimal(0), set()
        for h in db.execute("SELECT h.*, s.asset_id, s.ticker, s.name, s.cash_equivalent FROM bank_holdings h JOIN bank_securities s "
                            "ON s.id = h.security_id WHERE h.bank_account_id = ?", (b["id"],)):
            if h["cash_equivalent"]:
                broker_cash += q(h["value"] if h["value"] is not None else h["quantity"])
                continue
            mine = books.get(h["asset_id"], Decimal(0)) if h["asset_id"] else None
            mapped.add(h["asset_id"])
            lots, covered = None, Decimal(0)
            if account and h["asset_id"]:
                rows = db.execute("SELECT quantity, cost FROM lots WHERE account_id = ? AND asset_id = ? AND CAST(quantity AS REAL) > 0",
                                  (account, h["asset_id"])).fetchall()
                covered = sum((q(r[0]) for r in rows), Decimal(0))
                known = rows and all(r[1] is not None for r in rows) and covered == mine   # lots for every share, each with a cost
                lots = store.text(sum((q(r[1]) for r in rows), Decimal(0))) if known else None
            out.append({"security": h["ticker"] or h["name"], "name": h["name"], "asset_id": h["asset_id"], "broker_quantity": h["quantity"],
                        "books_quantity": None if mine is None else store.text(mine), "price": h["price"], "value": h["value"],
                        "broker_cost": h["cost_basis"], "lots_cost": lots, "lots_quantity": store.text(covered),
                        "matches": mine is not None and mine == q(h["quantity"])})
        for asset, qty in books.items():
            if qty != 0 and asset not in mapped:
                symbol = db.execute("SELECT coalesce(symbol, name) FROM assets WHERE id = ?", (asset,)).fetchone()
                out.append({"security": symbol[0] if symbol else asset, "name": None, "asset_id": asset, "broker_quantity": "0",
                            "books_quantity": store.text(qty), "price": None, "value": None, "broker_cost": None, "lots_cost": None,
                            "lots_quantity": None,
                            "matches": False})
        out.sort(key=lambda p: (p["matches"], p["security"] or ""))
        return {"positions": out, "books_cash": store.text(cash), "broker_cash": store.text(broker_cash),
                "cash_matches": cash == broker_cash, "differ": sum(1 for p in out if not p["matches"]) + (cash != broker_cash)}

    # ---- the opening of a new brokerage account ------------------------------------------------------------
    def _investment_openings(self, db, ctx):
        counts = Counter()
        for b in ctx["bank"].values():
            if b["product"] != "investments" or not b["account_id"] or b["mode"] != "on" or b["ignored"]:
                continue
            account = ctx["accounts"][b["account_id"]]
            if account.get("origin_ref") != b["id"]:
                continue                                       # an account the books had before: no opening
            external = "opening:" + b["id"]
            if db.execute("SELECT 1 FROM questions WHERE origin = 'bank' AND external_id = ?", (external,)).fetchone():
                continue
            held = db.execute("SELECT h.*, s.asset_id, s.ticker, s.name, s.cash_equivalent FROM bank_holdings h JOIN bank_securities s "
                              "ON s.id = h.security_id WHERE h.bank_account_id = ?", (b["id"],)).fetchall()
            if any(h["asset_id"] is None and not h["cash_equivalent"] for h in held):
                continue                                       # once every security is identified
            on = b["start"] or ctx["today"].isoformat()
            cash = sum((q(h["value"] if h["value"] is not None else h["quantity"]) for h in held if h["cash_equivalent"]), Decimal(0))
            positions = [{"asset_id": h["asset_id"], "security": h["ticker"] or h["name"], "quantity": h["quantity"], "cost": h["cost_basis"],
                          "value": h["value"]} for h in held if not h["cash_equivalent"]]
            payload = {"tx": {"network": "bank", "tx_hash": external, "note": None, "failed": False, "movements": []},
                       "display": [{"asset": "USD", "label": "USD", "quantity": store.text(cash), "role": "principal", "counterparty": None}],
                       "options": ["opening", "ignore"],
                       "bank": {"institution": b["institution"], "account": b["name"], "mask": b["mask"], "date": on},
                       "investment_opening": {"day": on, "cash": store.text(cash), "positions": positions}}
            db.execute("INSERT INTO questions (id, kind, status, account_id, occurred_at, summary, payload, origin, external_id, created_at) "
                       "VALUES (?, 'investment_opening', 'open', ?, ?, ?, ?, 'bank', ?, ?)",
                       (new_id("q"), account["id"], on + "T00:00:00Z", f"{account['name']}: opening positions on {on}", json.dumps(payload),
                        external, now()))
            counts["opening_question"] += 1
        return counts

    def _answer_investment_opening(self, db, ctx, row, payload):
        opening = payload["investment_opening"]
        account = ctx["accounts"][row["account_id"]]
        equity = self._account(db, account["entity_id"], "equity", "opening_balance", "Opening balance")
        lines, lots = [], []
        total = Decimal(0)
        for p in opening["positions"]:
            cost = None if p["cost"] is None else q(p["cost"])
            line = Line(account["id"], cost or Decimal(0), p["asset_id"], q(p["quantity"]), "principal")
            lines.append(line)
            lots.append((line, p, cost))
            total += cost or Decimal(0)
        cash = q(opening["cash"])
        if cash:
            lines.append(Line(account["id"], cash, "USD", cash, "cash"))
        lines.append(Line(equity, -(total + cash), role="counter"))
        entry_id = Ledger(db, self.actor).post(Entry(opening["day"], "opening", "question:" + row["id"], lines,
                                                     memo="Opening positions from the broker (cost as the broker reports it; unknown where it reports none)",
                                                     external_id=row["external_id"]))
        for line, p, cost in lots:
            L.add_lot(db, account["id"], p["asset_id"], opening["day"], q(p["quantity"]), cost, "opening", line_id=line._id)
        return entry_id
