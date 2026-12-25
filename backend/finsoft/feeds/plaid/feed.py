"""The bank feed: banks and cards through Plaid → staged transactions → rules or questions → ledger entries.

Sync (``sync``): for every connected institution (a Plaid *item*) read ``/transactions/sync`` from the
item's cursor, stage what was added, modified and removed in ``bank_transactions``, refresh balances, and
advance the cursor in the same database transaction.

Classification (``classify``), oldest first, for transactions of mapped accounts:

- **pending** — waits: only posted transactions reach the ledger (Plaid replaces a pending one when it posts);
- **already in the ledger** — a seed or manual entry on the account with the same amount within 4 days:
  ``covered``; more than 14 days before the account's feed start and not found: ``before_start`` (kept for
  review) — closer to the start it is new (imported history can miss charges dated just before it);
- **a transfer between connected accounts** — the other side (opposite amount within 5 days) posts with
  it, each side against *Transfers in transit* (or, across entities, contribution / distribution / due
  from-to); a transfer whose other side has not arrived waits up to 5 days, then asks;
- **a payee the owner answered "always" for**, or one the books filed the same way at least twice in the
  last three years (at least 80% of the time) — posted to that category or account;
- **anything else** — a question with a suggestion (history, earlier answers, Plaid's category).

New accounts (not in the ledger before) take their whole history; their opening balance — Plaid's
balance less the transactions synced — is a question, never posted unasked. Removed or changed
transactions void what they posted. Every posting, void and answer is in the audit log.

Loans and mortgages (Plaid Liabilities) are institutions of their own with no transaction feed: each sync
keeps the lender's figures (balance, rate, escrow, last payment, year-to-date principal and interest) and a
snapshot whenever they change. A payment from a connected account that matches a loan (its payment amount,
or Plaid's mortgage or student-loan category) waits up to 7 days for the lender to record it, then is
asked with a split suggestion: principal (the balance drop between the snapshots around the payment) to
the loan, interest (the year-to-date interest added) to the interest category, the rest — escrow — as the
books split the last payment. A loan already in the books whose balance differs from the lender's is a
question (adjust or leave it), never adjusted unasked.
"""

import json
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

from ...ledger import store
from ...ledger.store import Entry, Ledger, LedgerError, Line, Payees, new_id, now, system_account
from ...payees import Registry, Resolution, no_payee
from ...suggest.service import record_outcome
from ...documents import matching as documents
from ...purchases import matching as purchases
from .client import KEYS, SERVICE, Plaid, PlaidError, token_name
from .investments import RETIREMENT_SUBTYPES, InvestmentsMixin

ORIGIN = "feed:plaid"
MATCH_DAYS = 4                 # a seed or manual entry this close with the same amount is the same transaction
TRANSFER_MATCH_DAYS = 10       # a transfer can reach the receiving bank a week after the books dated it (ACH, a new bank)
CANDIDATE_DAYS = 45            # entries this close with the same amount are offered as "already in my books"
TRANSFER_DAYS = 5              # the two sides of a transfer post within this many days of each other
WAIT_DAYS = 5                  # a transfer waits this long for its other side before it is asked about
GRACE_DAYS = 14                # unmatched transactions this close before an account's start are new (the seed's last
                               # download can miss charges dated just before its last entry)
HISTORY_YEARS = 3
LOAN_WAIT_DAYS = 7             # a loan payment waits this long for the lender's figures before it is asked about
LOAN_DAYS = (3, 7)             # the lender records a payment from 3 days before to 7 days after the bank shows it
LOAN_CATEGORIES = {"LOAN_PAYMENTS_MORTGAGE_PAYMENT": "mortgage", "LOAN_PAYMENTS_STUDENT_LOAN_PAYMENT": "student"}
BANKISH = ("bank", "credit_card", "cash")
TRANSFER_DETAILED = {"LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"}
TRANSFER_PRIMARY = {"TRANSFER_IN", "TRANSFER_OUT"}
NOT_TRANSFERS = {"TRANSFER_OUT_WITHDRAWAL", "TRANSFER_IN_DEPOSIT"}      # cash at an ATM, a deposited check
ANSWERS = {
    "bank_outflow": ("document", "payment", "my_account", "match", "ignore"),      # document: pays an open bill
    "bank_inflow": ("document", "income", "refund", "my_account", "match", "ignore"),   # document: pays an open invoice
    "bank_transfer": ("my_account", "payment", "income", "refund", "match", "ignore"),
    "bank_opening": ("opening", "ignore"),
    "bank_balance": ("adjust", "ignore"),
    "investment_security": ("existing", "new"),
    "investment_opening": ("opening", "ignore"),
}
PRODUCTS = ("transactions", "liabilities", "investments")
# Plaid category → words to look for in the book's category names (first found is the suggestion); ``fits`` matches
HINTS = [
    ("FOOD_AND_DRINK_GROCERIES", ("grocer",)), ("FOOD_AND_DRINK", ("dining", "restaurant", "food")),
    ("TRANSPORTATION_GAS", ("fuel", "gasoline", "gas")), ("TRANSPORTATION_PARKING", ("parking",)),
    ("TRANSPORTATION_TOLLS", ("toll",)),
    ("TRANSPORTATION", ("auto", "transport", "car")), ("TRAVEL_FLIGHTS", ("airfare", "airline", "air", "flight", "travel")),
    ("TRAVEL_LODGING", ("hotel", "lodging", "travel")), ("TRAVEL", ("travel", "vacation")),
    ("ENTERTAINMENT", ("entertainment", "recreation")), ("GENERAL_MERCHANDISE_CLOTHING", ("cloth",)),
    ("GENERAL_MERCHANDISE", ("shopping", "household", "merchandise")), ("MEDICAL", ("medical", "health", "doctor")),
    ("PERSONAL_CARE", ("personal care", "personal")), ("RENT_AND_UTILITIES", ("utilit", "rent")),
    ("HOME_IMPROVEMENT", ("home", "house")), ("GOVERNMENT_AND_NON_PROFIT_DONATIONS", ("charit", "donation", "gift")),
    ("GOVERNMENT_AND_NON_PROFIT_TAX_PAYMENT", ("tax",)), ("GENERAL_SERVICES_INSURANCE", ("insurance",)),
    ("GENERAL_SERVICES_EDUCATION", ("education", "school", "tuition")), ("GENERAL_SERVICES", ("service",)),
    ("BANK_FEES_INTEREST_CHARGE", ("interest exp", "finance charge", "interest")), ("BANK_FEES", ("bank", "fee")),
    ("INCOME_SALARY", ("salary", "wage", "payroll")), ("INCOME_WAGES", ("salary", "wage", "payroll")),
    ("INCOME_INTEREST_EARNED", ("interest",)), ("INCOME_DIVIDENDS", ("dividend",)), ("INCOME_TAX_REFUND", ("tax",)),
    ("INCOME_LONG_TERM_CAPITAL_GAIN", ("long-term capital gain", "capital gain")),
    ("INCOME_SHORT_TERM_CAPITAL_GAIN", ("short-term capital gain", "capital gain")),
    ("INCOME", ("other inc", "income")),
]


def fits(name, word):
    """Whether a category's name has a hint word: at the start of one of its words ("grocer": Groceries; never inside
    one: "rent" is not in Parents). A word of three letters or fewer is a whole word or its plural ("car": Car,
    Cars — not Care)."""
    whole = r"(?:e?s)?\b" if len(word) <= 3 else ""
    return re.search(rf"\b{re.escape(word)}{whole}", name.lower()) is not None


def q(value):
    return Decimal(str(value))


def norm(text):
    """A payee key: lower case words, without words that carry digits (store numbers, dates, card ends)."""
    words = re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).split()
    return " ".join(w for w in words if not any(c.isdigit() for c in w))


# Words of bank wording that say what kind of transaction it is, not who the other party is. A description made
# only of these ("CHECK", "MOBILE DEPOSIT : REF NUMBER", "ATM WITHDRAWAL") never becomes a payee rule.
GENERIC = set("""check checks deposit deposits mobile edeposit ref reference number atm withdrawal withdraw cash transfer
transfers xfer online pmt payment payments ach debit credit card purchase pos recurring authorized on from to the of
bank fee fees wire in out branch teller id web pay bill auto autopay ins des indn co""".split())


def setting(db, name, default=None):
    row = db.execute("SELECT value FROM settings WHERE name = ?", (name,)).fetchone()
    return json.loads(row[0]) if row else default


def per_owner(value, entities, default=None):
    """A setting per owner: {entity: value}. An older single value holds for every owner."""
    if isinstance(value, dict):
        return {e: value.get(e, default) for e in entities}
    return {e: default if value is None else value for e in entities}


def edits_per_owner(value, entities):
    """Learned-payee edits per owner: {entity: {payee: edit}}. An older flat {payee: edit} holds for every owner."""
    value = value or {}
    if value and not set(value) & set(entities):                 # keyed by payee, not by owner
        return {e: dict(value) for e in entities}
    return {e: dict(value.get(e) or {}) for e in entities}


def generic(key):
    return key.startswith("name:") and set(key[5:].split()) <= GENERIC


def keys_of(t):
    """Rule keys of a staged transaction, most specific first (generic bank wording is no key)."""
    out = []
    if t.get("merchant_entity_id"):
        out.append("merchant:" + t["merchant_entity_id"])
    for text in (t.get("merchant_name"), t.get("name")):
        k = norm(text)
        if k and "name:" + k not in out and not generic("name:" + k):
            out.append("name:" + k)
    return out


def rate(details):
    """A loan's interest rate (percent) from Plaid's mortgage or student loan record."""
    value = details.get("interest_rate")
    return value.get("percentage") if isinstance(value, dict) else details.get("interest_rate_percentage")


def day(text):
    return date.fromisoformat(text[:10])


def _positive(value, what):
    """``value`` as an exact amount above zero, else ValueError naming ``what``."""
    try:
        number = Decimal(str(value))
    except ArithmeticError:
        number = Decimal("NaN")
    if not number.is_finite() or number <= 0:
        raise ValueError(f"{what} must be a number above zero")
    return number


def covered(rule):
    """The amounts a payee rule covers, in words (None: every amount)."""
    low, high = (None if rule.get(k) is None else f"${q(rule[k]):,.2f}" for k in ("at_least", "below"))
    if low and high:
        return f"from {low} to under {high}"
    return f"under {high}" if high else f"from {low}" if low else None


def shares(parts, total, zeros=False):
    """A split rule's ``parts`` of ``total``, by weight, in whole cents: each part ends at its rounded running share, so
    the amounts always add up to the total and none is negative. Parts that come to nothing are left out."""
    whole, run, before, out = sum(q(p["weight"]) for p in parts), Decimal(0), Decimal(0), []
    for i, p in enumerate(parts):
        run += q(p["weight"])
        end = total if i == len(parts) - 1 else (total * run / whole).quantize(Decimal("0.01"), ROUND_HALF_UP)
        if end != before or zeros:
            out.append({"category_id": p["category_id"], "amount": store.text(end - before), "memo": p.get("memo"), "by_rule": True})
        before = end
    return out


class BankFeed(InvestmentsMixin):
    def __init__(self, ledger_path, secret_store, transport=None, clock=None, actor="bank"):
        self.ledger_path, self.secrets, self.transport = ledger_path, secret_store, transport
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.actor = actor
        self.suggester = None                     # suggest.service.SuggestionService: AI suggestions for new questions

    # ---- keys and the client -----------------------------------------------------------------------
    def keys(self):
        value = self.secrets.get(SERVICE, KEYS) if self.secrets else None
        try:
            return json.loads(value) if value else None
        except ValueError:
            return None

    def configured(self):
        return bool(self.keys())

    def set_keys(self, client_id, secret, environment, actor="owner"):
        client_id, secret = (client_id or "").strip(), (secret or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9]{8,64}", client_id) or not re.fullmatch(r"[A-Za-z0-9]{8,64}", secret):
            raise ValueError("Enter Plaid's client id and secret as shown in the Plaid dashboard (letters and digits)")
        if environment not in ("sandbox", "production"):
            raise ValueError("Choose sandbox or production")
        self.secrets.set(SERVICE, KEYS, json.dumps({"client_id": client_id, "secret": secret, "environment": environment}))
        db = self._open()
        try:
            with db:
                Ledger(db, actor).log("bank_keys", "plaid", {"environment": environment, "client_id": client_id[:4] + "…"})
        finally:
            db.close()
        return {"configured": True, "environment": environment}

    def client(self):
        return Plaid(self.keys(), self.transport)

    def _token(self, item_id):
        value = self.secrets.get(SERVICE, token_name(item_id))
        if not value:
            raise PlaidError("NO_ACCESS_TOKEN", "This institution's access is missing; connect it again")
        return value

    def _open(self):
        db = store.connect(self.ledger_path)
        store.migrate(db)
        return db

    def _today(self):
        return self.clock().date()

    # ---- connecting -----------------------------------------------------------------------------------
    def link_token(self, item_id=None, user="owner", product="transactions"):
        if product not in PRODUCTS:
            raise ValueError("Choose bank accounts, loans or investments")
        plaid = self.client()
        return {"link_token": plaid.link_token(f"finsoft-{user}"[:60], self._token(item_id) if item_id else None, product=product),
                "environment": plaid.environment}

    def add_item(self, public_token, institution=None, actor="owner", product="transactions", book=None):
        """Exchange Link's public token, keep the access token in the secret store, record the item and its
        accounts with a suggested ledger account each (not mapped until the owner confirms). ``product``
        "liabilities": a lender (mortgages, student loans) — its figures are read now, it has no history. ``book``: the
        book it is connected from (its accounts not mapped yet are listed there)."""
        if product not in PRODUCTS:
            raise ValueError("Choose bank accounts, loans or investments")
        plaid = self.client()
        item_id, access = plaid.exchange(public_token)
        self.secrets.set(SERVICE, token_name(item_id), access)
        data = {"liabilities": plaid.liabilities, "investments": plaid.holdings}.get(product, plaid.accounts)(access)
        institution = institution or {}
        db = self._open()
        try:
            with db:
                db.execute("INSERT INTO bank_items (id, institution_id, institution, environment, status, product, created_at, book_id) "
                           "VALUES (?,?,?,?, 'ok', ?, ?, ?) ON CONFLICT(id) DO UPDATE SET status = 'ok', error = NULL, removed_at = NULL, "
                           "book_id = coalesce(bank_items.book_id, excluded.book_id)",
                           (item_id, institution.get("institution_id") or (data.get("item") or {}).get("institution_id"),
                            institution.get("name"), plaid.environment, product, now(), book))
                self._accounts(db, item_id, data.get("accounts") or [])
                if product == "liabilities":
                    self._loans(db, data)
                    db.execute("UPDATE bank_items SET last_sync_at = ? WHERE id = ?", (now(), item_id))
                if product == "investments":
                    self._securities(db, data.get("securities") or [])
                    self._holdings(db, data)
                Ledger(db, actor).log("bank_connect", item_id, {"institution": institution.get("name"), "product": product,
                                                                "accounts": len(data.get("accounts") or [])})
            return self.status(db, item_id=item_id)
        finally:
            db.close()

    def _accounts(self, db, item_id, accounts):
        stamp = now()
        for a in accounts:
            b = a.get("balances") or {}
            values = (a.get("name"), a.get("official_name"), a.get("mask"), a.get("type"), a.get("subtype"),
                      b.get("iso_currency_code") or b.get("unofficial_currency_code"),
                      *(None if b.get(k) is None else store.text(q(b[k])) for k in ("current", "available", "limit")), stamp)
            if db.execute("SELECT 1 FROM bank_accounts WHERE id = ?", (a["account_id"],)).fetchone():
                db.execute("UPDATE bank_accounts SET name = ?, official_name = ?, mask = ?, type = ?, subtype = ?, currency = ?, "
                           "balance_current = ?, balance_available = ?, balance_limit = ?, balance_at = ? WHERE id = ?",
                           values + (a["account_id"],))
            else:
                db.execute("INSERT INTO bank_accounts (id, item_id, name, official_name, mask, type, subtype, currency, balance_current, "
                           "balance_available, balance_limit, balance_at, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           (a["account_id"], item_id) + values + (stamp,))

    def _loans(self, db, data):
        """Keep each loan's figures from /liabilities/get, and a snapshot when they changed."""
        stamp = now()
        balances = {a["account_id"]: (a.get("balances") or {}).get("current") for a in data.get("accounts") or []}
        money = lambda v: None if v is None else store.text(q(v))
        for kind in ("mortgage", "student"):
            for rec in (data.get("liabilities") or {}).get(kind) or []:
                aid = rec.get("account_id")
                if not aid or not db.execute("SELECT 1 FROM bank_accounts WHERE id = ?", (aid,)).fetchone():
                    continue
                db.execute("INSERT INTO bank_loans (bank_account_id, kind, details, updated_at) VALUES (?,?,?,?) ON CONFLICT(bank_account_id) "
                           "DO UPDATE SET kind = excluded.kind, details = excluded.details, updated_at = excluded.updated_at",
                           (aid, kind, json.dumps(rec), stamp))
                snap = (money(balances.get(aid)), money(rec.get("ytd_principal_paid")), money(rec.get("ytd_interest_paid")),
                        money(rec.get("escrow_balance")), rec.get("last_payment_date"), money(rec.get("last_payment_amount")))
                last = db.execute("SELECT balance, ytd_principal, ytd_interest, escrow_balance, last_payment_date, last_payment_amount "
                                  "FROM bank_loan_snapshots WHERE bank_account_id = ? ORDER BY id DESC LIMIT 1", (aid,)).fetchone()
                if last is None or tuple(last) != snap:
                    db.execute("INSERT INTO bank_loan_snapshots (bank_account_id, taken_at, balance, ytd_principal, ytd_interest, escrow_balance, "
                               "last_payment_date, last_payment_amount) VALUES (?,?,?,?,?,?,?,?)", (aid, stamp) + snap)

    def remove_item(self, item_id, actor="owner"):
        """Disconnect an institution (Plaid stops billing for it); what it posted stays in the ledger."""
        db = self._open()
        try:
            if not db.execute("SELECT 1 FROM bank_items WHERE id = ?", (item_id,)).fetchone():
                raise KeyError(item_id)
            try:
                self.client().remove(self._token(item_id))
            except PlaidError as error:
                if error.code not in ("ITEM_NOT_FOUND", "NO_ACCESS_TOKEN", "INVALID_ACCESS_TOKEN"):
                    raise
            self.secrets.set(SERVICE, token_name(item_id), "")
            with db:
                db.execute("UPDATE bank_items SET status = 'removed', removed_at = ? WHERE id = ?", (now(), item_id))
                Ledger(db, actor).log("bank_disconnect", item_id, {})
            return {"id": item_id, "status": "removed"}
        finally:
            db.close()

    def map_account(self, bank_account_id, account_id=None, new=None, mode=None, actor="owner", ignored=None):
        """Map a connected account to a ledger account (existing, or ``new`` = {name, entity_id}), or switch
        it on or off. An existing account with entries starts after its last entry (earlier transactions are
        the books'); a new one takes its whole history and asks for its opening balance."""
        db = self._open()
        try:
            with db:
                row = db.execute("SELECT * FROM bank_accounts WHERE id = ?", (bank_account_id,)).fetchone()
                if row is None:
                    raise KeyError(bank_account_id)
                log = Ledger(db, actor)
                if new:
                    name = " ".join((new.get("name") or "").split())
                    entity = new.get("entity_id")
                    if not 1 <= len(name) <= 80:
                        raise ValueError("Name the account (1–80 characters)")
                    if not db.execute("SELECT 1 FROM entities WHERE id = ?", (entity,)).fetchone():
                        raise ValueError("Choose the account's owner")
                    type_, subtype = {"credit": ("liability", "credit_card"), "loan": ("liability", "loan"),
                                      "investment": ("asset", "investment")}.get(row["type"], ("asset", "bank"))
                    if row["type"] == "investment" and "crypto" in (row["subtype"] or "").lower():
                        subtype = "crypto_exchange"                    # a crypto exchange account
                    if db.execute("SELECT 1 FROM accounts WHERE entity_id = ? AND name = ? AND type = ?", (entity, name, type_)).fetchone():
                        raise ValueError("That account name is taken")
                    account_id = new_id("a")
                    institution = db.execute("SELECT institution FROM bank_items WHERE id = ?", (row["item_id"],)).fetchone()[0]
                    db.execute("INSERT INTO accounts (id, entity_id, type, subtype, name, number, is_financial, institution, connection_id, "
                               "origin, origin_ref, created_at) VALUES (?,?,?,?,?,?,1,?,?,?,?,?)",
                               (account_id, entity, type_, subtype, name, row["mask"], institution, "plaid", ORIGIN, bank_account_id, now()))
                    log.log("account_add", account_id, {"name": name, "entity": entity, "from": "plaid"})
                if account_id:
                    a = db.execute("SELECT id, is_financial, closed_on FROM accounts WHERE id = ?", (account_id,)).fetchone()
                    if a is None or not a["is_financial"]:
                        raise ValueError("Choose one of your accounts")
                    other = db.execute("SELECT id FROM bank_accounts WHERE account_id = ? AND id != ?", (account_id, bank_account_id)).fetchone()
                    if other:
                        raise ValueError("That account is already connected to another institution account")
                    last = db.execute("SELECT max(e.occurred_on) FROM lines l JOIN entries e ON e.id = l.entry_id "
                                      "WHERE l.account_id = ? AND e.status = 'posted'", (account_id,)).fetchone()[0]
                    product = db.execute("SELECT product FROM bank_items WHERE id = ?", (row["item_id"],)).fetchone()[0]
                    if product == "investments":
                        if last is None:                       # a new brokerage account starts today, its opening is asked
                            last = self._today().isoformat()
                        if new and (row["subtype"] or "").lower() in RETIREMENT_SUBTYPES:
                            db.execute("UPDATE accounts SET retirement = 1 WHERE id = ?", (account_id,))   # an IRA, a 401(k)…
                            log.log("account_retirement", account_id, {"to": True, "why": f"Plaid account type {row['subtype']}"})
                        if db.execute("SELECT custody FROM accounts WHERE id = ?", (account_id,)).fetchone()[0] is None:
                            db.execute("UPDATE accounts SET custody = 'broker' WHERE id = ?", (account_id,))   # lots first in, first out
                            log.log("account_custody", account_id, {"custody": "broker", "why": "connected brokerage account"})
                    db.execute("UPDATE bank_accounts SET account_id = ?, start = ? WHERE id = ?", (account_id, last, bank_account_id))
                    db.execute("UPDATE accounts SET connection_id = 'plaid' WHERE id = ?", (account_id,))
                    for table in ("bank_transactions", "bank_trades"):
                        db.execute(f"UPDATE {table} SET status = 'new', reason = NULL WHERE bank_account_id = ? AND status = 'unmapped'",
                                   (bank_account_id,))
                    log.log("bank_map", bank_account_id, {"account_id": account_id, "start": last})
                if ignored is not None:
                    db.execute("UPDATE bank_accounts SET ignored = ? WHERE id = ?", (int(ignored), bank_account_id))
                    if ignored:
                        db.execute("UPDATE bank_transactions SET status = 'ignored', reason = 'account ignored: not part of these books' "
                                   "WHERE bank_account_id = ? AND status IN ('new', 'unmapped', 'waiting', 'pending')", (bank_account_id,))
                        for (question,) in db.execute("SELECT question_id FROM bank_transactions WHERE bank_account_id = ? AND status = 'question'",
                                                      (bank_account_id,)).fetchall():
                            db.execute("UPDATE questions SET status = 'dismissed', answered_at = ?, answer = ? WHERE id = ? AND status = 'open'",
                                       (now(), json.dumps({"action": "withdrawn", "why": "account ignored"}), question))
                        db.execute("UPDATE bank_transactions SET status = 'ignored', reason = 'account ignored: not part of these books' "
                                   "WHERE bank_account_id = ? AND status = 'question'", (bank_account_id,))
                    else:
                        for table in ("bank_transactions", "bank_trades"):
                            db.execute(f"UPDATE {table} SET status = 'new', reason = NULL WHERE bank_account_id = ? AND status = 'ignored' "
                                       "AND reason = 'account ignored: not part of these books'", (bank_account_id,))
                    log.log("bank_ignore", bank_account_id, {"ignored": bool(ignored)})
                if mode:
                    db.execute("UPDATE bank_accounts SET mode = ? WHERE id = ?", (mode, bank_account_id))
                    if mode == "on":
                        for table in ("bank_transactions", "bank_trades"):
                            db.execute(f"UPDATE {table} SET status = 'new', reason = NULL WHERE bank_account_id = ? AND status = 'ignored' "
                                       "AND reason = 'account switched off'", (bank_account_id,))
                    log.log("bank_mode", bank_account_id, {"mode": mode})
            return self.status(db, item_id=row["item_id"])
        finally:
            db.close()

    def card_number(self, bank_account_id, last4, note=None, remove=False, actor="owner"):
        """Add (or remove) another number a connected card is used under — a virtual card, a reissued card — so a
        purchase paid with it matches this account's transactions. Adding one looks again for submitted purchases'
        charges on the account (re-filing what a rule filed, asking about what the owner filed)."""
        last4 = str(last4 or "").strip()
        if not re.fullmatch(r"\d{4}", last4):
            raise ValueError("Give the card number's last 4 digits")
        note = " ".join((note or "").split())[:40] or None
        db = self._open()
        try:
            with db:
                row = db.execute("SELECT * FROM bank_accounts WHERE id = ?", (bank_account_id,)).fetchone()
                if row is None:
                    raise KeyError(bank_account_id)
                log = Ledger(db, actor)
                if remove:
                    gone = db.execute("DELETE FROM bank_card_numbers WHERE bank_account_id = ? AND last4 = ?", (bank_account_id, last4)).rowcount
                    if gone:
                        log.log("bank_card_number", bank_account_id, {"removed": last4})
                else:
                    if not row["account_id"] or row["ignored"]:
                        raise ValueError("Map the account to one of yours first")
                    if last4 == row["mask"]:
                        raise ValueError(f"••{last4} is already this account's number")
                    other = db.execute(
                        "SELECT b.name, b.mask FROM bank_accounts b LEFT JOIN bank_card_numbers c ON c.bank_account_id = b.id AND c.last4 = ? "
                        "WHERE b.id != ? AND b.account_id IS NOT NULL AND b.ignored = 0 AND (b.mask = ? OR c.last4 IS NOT NULL) LIMIT 1",
                        (last4, bank_account_id, last4)).fetchone()
                    if other:
                        raise ValueError(f"••{last4} is already the number of {other['name'] or 'another account'} ••{other['mask']}")
                    added = db.execute("INSERT OR IGNORE INTO bank_card_numbers (bank_account_id, last4, note, added_by, created_at) "
                                       "VALUES (?,?,?,?,?)", (bank_account_id, last4, note, actor, now())).rowcount
                    if not added:
                        db.execute("UPDATE bank_card_numbers SET note = ? WHERE bank_account_id = ? AND last4 = ?", (note, bank_account_id, last4))
                    log.log("bank_card_number", bank_account_id, {"added": last4, "note": note})
                    purchases.charge_first(db, actor)
            return self.status(db, item_id=row["item_id"])
        finally:
            db.close()

    # ---- syncing --------------------------------------------------------------------------------------
    def run(self):
        """Sync every connected institution, then classify. Not configured: nothing to do."""
        if not self.configured():
            return {"skipped": "Plaid is not set up"}
        out = self.sync()
        out.update(self.classify())
        if self.suggester is not None:                # after the questions exist: never holds up classification
            out["suggestions"] = self.suggester.fill()
        return out

    def sync(self):
        plaid = self.client()
        db = self._open()
        try:
            items = [dict(r) for r in db.execute("SELECT * FROM bank_items WHERE status != 'removed'")]
        finally:
            db.close()
        totals = Counter()
        for item in items:
            try:
                totals.update(self._sync_item(plaid, item))
                totals["items"] += 1
            except PlaidError as error:
                status = "login_required" if error.code in ("ITEM_LOGIN_REQUIRED", "PENDING_EXPIRATION", "PENDING_DISCONNECT") else "error"
                db = self._open()
                try:
                    with db:
                        db.execute("UPDATE bank_items SET status = ?, error = ?, last_sync_at = ? WHERE id = ?",
                                   (status, f"{error.code}: {error.message}"[:300], now(), item["id"]))
                finally:
                    db.close()
                totals["failed"] += 1
        return dict(totals)

    def _sync_item(self, plaid, item):
        access = self._token(item["id"])
        if item.get("product") == "liabilities":
            data = plaid.liabilities(access)
            db = self._open()
            try:
                with db:
                    self._accounts(db, item["id"], data.get("accounts") or [])
                    self._loans(db, data)
                    db.execute("UPDATE bank_items SET status = 'ok', error = NULL, last_sync_at = ? WHERE id = ?", (now(), item["id"]))
            finally:
                db.close()
            return Counter(loans=len(data.get("accounts") or []))
        if item.get("product") == "investments":
            return self._sync_investments(plaid, item)
        for attempt in range(3):
            cursor, added, modified, removed, accounts, status = item["cursor"], [], [], [], {}, None
            try:
                while True:
                    page = plaid.sync(access, cursor)
                    added += page.get("added") or []
                    modified += page.get("modified") or []
                    removed += page.get("removed") or []
                    for a in page.get("accounts") or []:
                        accounts[a["account_id"]] = a
                    status = page.get("transactions_update_status") or status
                    if not page.get("next_cursor"):
                        break                       # not ready yet: keep the old cursor
                    cursor = page["next_cursor"]
                    if not page.get("has_more"):
                        break
                break
            except PlaidError as error:
                if error.code != "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION" or attempt == 2:
                    raise
        balances = plaid.accounts(access).get("accounts") or []
        updated, failed = self._bank_status(plaid, access, "transactions")
        db = self._open()
        try:
            with db:
                self._accounts(db, item["id"], list(accounts.values()) + balances)
                counts = self._stage(db, item["id"], added, modified, removed)
                db.execute("UPDATE bank_items SET cursor = ?, update_status = ?, status = 'ok', error = NULL, last_sync_at = ?, "
                           "bank_updated_at = coalesce(?, bank_updated_at), bank_failed_at = coalesce(?, bank_failed_at) WHERE id = ?",
                           (cursor, status, now(), updated, failed, item["id"]))
        finally:
            db.close()
        return counts

    @staticmethod
    def _bank_status(plaid, access, product):
        """``(updated, failed)``: when Plaid last fetched ``product`` ("transactions" or "investments") from the
        institution, and when an attempt of its own last failed; None where Plaid does not say. A sync only receives
        what Plaid already has, so the first shows how current the institution's data is; a failure later than it
        means Plaid cannot reach the institution (rather than its next fetch not having happened yet). The status
        call failing does not fail the sync."""
        try:
            status = (plaid.item(access).get("status") or {}).get(product) or {}
        except PlaidError:
            return None, None
        return status.get("last_successful_update"), status.get("last_failed_update")

    def _stage(self, db, item_id, added, modified, removed):
        counts = Counter()
        stamp = now()
        for t in added + modified:
            pfc = t.get("personal_finance_category") or {}
            values = (t["account_id"], t["date"], t.get("authorized_date"), store.text(q(t["amount"])),
                      t.get("iso_currency_code") or t.get("unofficial_currency_code"), t.get("name"), t.get("merchant_name"),
                      t.get("merchant_entity_id"), pfc.get("primary"), pfc.get("detailed"), int(bool(t.get("pending"))),
                      t.get("pending_transaction_id"), json.dumps(t))
            old = db.execute("SELECT * FROM bank_transactions WHERE id = ?", (t["transaction_id"],)).fetchone()
            if not db.execute("SELECT 1 FROM bank_accounts WHERE id = ?", (t["account_id"],)).fetchone():
                db.execute("INSERT INTO bank_accounts (id, item_id, created_at) VALUES (?,?,?)", (t["account_id"], item_id, stamp))
            if old is None:
                db.execute("INSERT INTO bank_transactions (id, bank_account_id, date, authorized_date, amount, currency, name, merchant_name, "
                           "merchant_entity_id, category, category_detailed, pending, pending_transaction_id, payload, status, created_at, updated_at) "
                           "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'new', ?, ?)", (t["transaction_id"],) + values + (stamp, stamp))
                counts["added"] += 1
                continue
            changed = old["amount"] != values[3] or old["date"] != values[1] or old["pending"] != values[10]
            db.execute("UPDATE bank_transactions SET bank_account_id = ?, date = ?, authorized_date = ?, amount = ?, currency = ?, name = ?, "
                       "merchant_name = ?, merchant_entity_id = ?, category = ?, category_detailed = ?, pending = ?, pending_transaction_id = ?, "
                       "payload = ?, updated_at = ? WHERE id = ?", values + (stamp, t["transaction_id"]))
            if changed:
                self._undo(db, old, "changed by the institution")
                db.execute("UPDATE bank_transactions SET status = 'new', reason = 'changed by the institution', entry_id = NULL, "
                           "matched_id = NULL WHERE id = ?", (t["transaction_id"],))
            counts["modified"] += 1
        for r in removed:
            old = db.execute("SELECT * FROM bank_transactions WHERE id = ?", (r["transaction_id"],)).fetchone()
            if old is None:
                continue
            self._undo(db, old, "removed by the institution")
            db.execute("UPDATE bank_transactions SET status = 'removed', reason = 'removed by the institution', updated_at = ? WHERE id = ?",
                       (stamp, old["id"]))
            counts["removed"] += 1
        return counts

    def _undo(self, db, row, why):
        """Void what a transaction posted (both sides of a matched transfer) and withdraw its open question."""
        log = Ledger(db, self.actor)
        if row["status"] == "posted" and row["entry_id"]:
            entry = db.execute("SELECT origin, status FROM entries WHERE id = ?", (row["entry_id"],)).fetchone()
            if entry and entry["status"] == "posted" and (entry["origin"].startswith(ORIGIN) or entry["origin"].startswith("question:")):
                db.execute("UPDATE entries SET status = 'void' WHERE id = ?", (row["entry_id"],))
                log.log("void", row["entry_id"], {"why": why, "bank_transaction": row["id"]})
        if row["matched_id"]:
            other = db.execute("SELECT * FROM bank_transactions WHERE id = ?", (row["matched_id"],)).fetchone()
            if other and other["status"] == "posted":
                if other["entry_id"] and other["entry_id"] != row["entry_id"]:
                    db.execute("UPDATE entries SET status = 'void' WHERE id = ? AND origin LIKE 'feed:plaid%'", (other["entry_id"],))
                    log.log("void", other["entry_id"], {"why": f"the other side was {why}", "bank_transaction": other["id"]})
                db.execute("UPDATE bank_transactions SET status = 'new', reason = ?, entry_id = NULL, matched_id = NULL WHERE id = ?",
                           (f"the other side was {why}", other["id"]))
        if row["question_id"]:
            db.execute("UPDATE questions SET status = 'dismissed', answered_at = ?, answer = ? WHERE id = ? AND status = 'open'",
                       (now(), json.dumps({"action": "withdrawn", "why": why}), row["question_id"]))

    # ---- classification -------------------------------------------------------------------------------
    def _context(self, db):
        ctx = {"today": self._today()}
        ctx["accounts"] = {r["id"]: dict(r) for r in db.execute(
            "SELECT a.id, a.name, a.entity_id, a.type, a.subtype, a.is_financial, a.parent_id, a.origin_ref, e.name AS entity, "
            "e.kind AS entity_kind "
            "FROM accounts a JOIN entities e ON e.id = a.entity_id")}
        ctx["bank"] = {r["id"]: dict(r) for r in db.execute(
            "SELECT b.*, i.institution, i.update_status, i.product FROM bank_accounts b JOIN bank_items i ON i.id = b.item_id")}
        on = [b for b in ctx["bank"].values() if b["account_id"] and b["mode"] == "on" and not b["ignored"]]
        ctx["linked"] = {b["account_id"] for b in on if b["product"] in ("transactions", "investments")}   # with a transaction feed
        ctx["linked"] |= {r[0] for r in db.execute("SELECT id FROM exchange_connections WHERE status = 'ok'")}   # exchanges
        ctx["loans"] = {}                                                                   # ledger account → lender's figures
        for b in on:
            loan = db.execute("SELECT kind, details FROM bank_loans WHERE bank_account_id = ?", (b["id"],)).fetchone() \
                if b["product"] == "liabilities" else None
            if loan:
                snaps = [dict(r) for r in db.execute("SELECT * FROM bank_loan_snapshots WHERE bank_account_id = ? ORDER BY id", (b["id"],))]
                ctx["loans"][b["account_id"]] = {"bank": b, "kind": loan["kind"], "details": json.loads(loan["details"]), "snapshots": snaps}
        ctx["loan_busy"] = set()                                                            # loans with a payment not yet in the books
        ctx["rules"] = defaultdict(dict)                     # payee key → owner (None: any) → rule; the latest wins
        for r in db.execute("SELECT params FROM rules WHERE kind = 'bank_payee' ORDER BY effective_from, created_at"):
            p = json.loads(r[0])
            if not generic(p["key"]):
                ctx["rules"][p["key"]][p.get("entity_id")] = p
        hints = db.execute("SELECT value FROM settings WHERE name = 'bank_category_hints'").fetchone()
        ctx["hints"] = json.loads(hints[0]) if hints else {}
        ctx["entities"] = [r[0] for r in db.execute("SELECT id FROM entities")]
        ctx["account_rules"] = {}                                    # ledger account → {id, account_id, category_id, mode}
        for r in db.execute("SELECT id, params FROM rules WHERE kind = 'bank_account' ORDER BY created_at"):
            ctx["account_rules"][json.loads(r["params"])["account_id"]] = {**json.loads(r["params"]), "id": r["id"]}
        # per owner (entity): the Rules page of a book sets them for the book's owners
        ctx["review_above"] = {e: Decimal(v) for e, v in per_owner(setting(db, "bank_review_above"), ctx["entities"]).items() if v}
        ctx["learned_edits"] = edits_per_owner(setting(db, "bank_learned_edits"), ctx["entities"])  # owner → payee → edit
        ctx["learn"] = per_owner(setting(db, "bank_learn_from_history", True), ctx["entities"], True)  # owner → bool
        ctx["history"], ctx["history_sides"] = self._history(db, ctx)
        ctx["payees"], ctx["resolved"] = Registry(db), {}
        return ctx

    def _resolution(self, ctx, t):
        """Which payee the transaction's wording means (docs/payees.md), worked out once per classification."""
        if t["id"] not in ctx["resolved"]:
            bank = ctx["bank"][t["bank_account_id"]]
            ctx["resolved"][t["id"]] = ctx["payees"].resolve(self._description(t), t.get("merchant_name"), t.get("merchant_entity_id"),
                                                             bank.get("institution"))
        return ctx["resolved"][t["id"]]

    def _keys(self, ctx, t):
        """Rule keys of a transaction, most specific first: its payee (``payee:<id>``, and the payee's name, under which
        the books' history pools every wording of it), then the wording's own keys (``keys_of``). An institution's own
        fee or interest is the other way round: the wording says what it is (interest paid, a late fee), while the
        institution's name pools everything done with it, transfers included."""
        res, out = self._resolution(ctx, t), []
        if res.how != "unresolved" and res.payee_id:
            out += ["payee:" + res.payee_id, "name:" + norm(ctx["payees"].display.get(res.payee_id))]
        elif res.how in ("institution", "plaid") and res.name:
            out.append("name:" + norm(res.name))
        keys = keys_of(t) + out if res.how == "institution" else out + keys_of(t)
        return [k for k in dict.fromkeys(keys) if k != "name:" and not generic(k)]

    def _payee_of(self, db, ctx, t, named, origin):
        """(payee id or None, payee text, the alias's memo) for an entry posted from this transaction. ``named``: the
        payee an answer, a rule or an order gave — found by name, else created. An owner's answer for wording no alias
        knew teaches it (a text alias, and Plaid's merchant); a payee the wording resolved to is created when new (an
        institution, a Plaid merchant). Unresolved wording keeps Plaid's text and no payee."""
        res, payees, learn = self._resolution(ctx, t), Payees(db, self.actor), []
        if named and not origin.startswith("question:") and res.how != "unresolved":
            named = None                               # a rule's or order's stored name gives way to the payee the wording means
        if named:
            payee_id = payees.ensure(named, origin)
            resolved = res.payee_id or (payees.find(res.name) if res.how in ("institution", "plaid") and res.name else None)
            if origin.startswith("question:") and (res.how == "unresolved" or resolved == payee_id):
                hint = (ctx.get("alias_hint") or {}).get(t["id"])
                learn = [a for a in (hint or res.alias, ("merchant", t.get("merchant_entity_id"))) if a and a[1]]
            memo = res.memo if resolved == payee_id else None
        elif res.how == "unresolved":
            return None, self._payee(t), None
        else:
            payee_id = res.payee_id or payees.ensure(res.name, origin)
            learn, memo = [res.alias] if res.alias else [], res.memo
        for kind, pattern in learn:
            try:
                payees.add_alias(payee_id, kind, pattern, origin)
            except LedgerError:
                pass                                   # it already means another payee, or is too short to be one
        ctx["resolved"][t["id"]] = Resolution("alias", payee_id, memo=memo)
        return payee_id, payees.name(payee_id), memo

    def _history(self, db, ctx):
        """How the books filed each payee on bank and card accounts in the last three years:
        {payee key: Counter({("category", id, None) | ("account", id, seen on account): n})} — a transfer target
        depends on which side it was seen from (a card payment is "to the card" from checking, "from checking"
        on the card). An entry with no payee (imported books often have none for a bank's interest or fees) is kept
        under ``wording:`` and its bank wording (description): only an institution's own fee or interest learns from
        it, since any other wording without a payee is an unknown counterparty, always asked. Also, by the same keys,
        which ways the money went for each target ("in" to the bank or card account, "out" of it): what the books only
        ever paid a payee is not what they would file money received from it (rent paid to someone, then a deposit
        from them, is not less rent)."""
        since = (ctx["today"] - timedelta(days=365 * HISTORY_YEARS)).isoformat()
        entries = defaultdict(list)
        for r in db.execute(
                "SELECT e.id, e.payee, e.description, e.link_id, l.account_id, l.amount FROM entries e "
                "JOIN lines l ON l.entry_id = e.id WHERE e.status = 'posted' AND coalesce(e.payee, e.description) IS NOT NULL "
                "AND e.occurred_on >= ? AND e.kind != 'opening'", (since,)):
            entries[r["id"]].append(r)
        bank_of_link = defaultdict(set)
        for lines in entries.values():
            for l in lines:
                if l["link_id"] and ctx["accounts"][l["account_id"]]["subtype"] in BANKISH + ("investment", "crypto_exchange", "loan"):
                    bank_of_link[l["link_id"]].add((l["id"], l["account_id"]))
        out = defaultdict(lambda: defaultdict(Counter))       # owner → payee key → filed to
        ways = defaultdict(lambda: defaultdict(lambda: defaultdict(set)))    # owner → payee key → filed to → {"in", "out"}
        for entry_id, lines in entries.items():
            if len(lines) != 2:
                continue                                      # splits teach nothing about a payee
            bank = [l for l in lines if ctx["accounts"][l["account_id"]]["subtype"] in BANKISH]
            if len(bank) != 1:
                continue
            other = ctx["accounts"][next(l for l in lines if l is not bank[0])["account_id"]]
            if other["subtype"] in ("category",) or other["type"] in ("income", "expense") and other["subtype"] not in ("clearing",):
                target = ("category", other["id"], None)
            elif other["subtype"] == "in_transit":
                sides = {a for e, a in bank_of_link.get(lines[0]["link_id"], ()) if e != entry_id}
                if len(sides) != 1:
                    continue
                target = ("account", sides.pop(), bank[0]["account_id"])
            elif other["is_financial"]:
                target = ("account", other["id"], bank[0]["account_id"])
            else:
                continue
            key = norm(lines[0]["payee"]) if lines[0]["payee"] else norm(lines[0]["description"]) and "wording:" + norm(lines[0]["description"])
            if key:
                owner = ctx["accounts"][bank[0]["account_id"]]["entity_id"]
                out[owner][key][target] += 1
                ways[owner][key][target].add("in" if q(bank[0]["amount"]) > 0 else "out")
        return out, ways

    def _learned(self, ctx, t):
        """(target, sure) from the books' history for this payee on this account, or (None, False). The owner's edits on
        the Rules page win: a payee turned off teaches nothing, a chosen category or account replaces the history's,
        and "automatic" or "suggestion" replaces the history's verdict. An institution's own fee or interest is never a
        transfer: only the categories its wording and the institution were filed to count."""
        mine = ctx["bank"][t["bank_account_id"]]["account_id"]
        owner = ctx["accounts"][mine]["entity_id"]
        history, edits = ctx["history"].get(owner) or {}, ctx["learned_edits"].get(owner) or {}
        sides = ctx["history_sides"].get(owner) or {}
        side = "in" if q(t["amount"]) < 0 else "out"          # Plaid: positive is money out of the account
        charge = self._resolution(ctx, t).how == "institution"
        for k in self._keys(ctx, t):
            if not k.startswith("name:"):
                continue
            edit = edits.get(k[5:]) or {}
            if edit.get("mode") == "off":
                return None, False
            pooled = Counter(history.get(k[5:]) or {}) + (Counter(history.get("wording:" + k[5:]) or {}) if charge else Counter())
            counts = Counter({target: n for target, n in pooled.items()
                              if target[0] == "category" or target[2] == mine and not charge})
            target, sure = None, False
            if counts:
                (target, n), total = counts.most_common(1)[0], sum(counts.values())
                sure = ctx["learn"].get(owner, True) and n >= 2 and n / total >= 0.8
                seen = set(sides.get(k[5:], {}).get(target, ())) | (set(sides.get("wording:" + k[5:], {}).get(target, ())) if charge else set())
                sure = sure and side in seen                  # money the other way than the books ever filed it: asked
            if edit.get("target"):
                kind, target_id = edit["target"]
                target = ("category", target_id, None) if kind == "category" else ("account", target_id, mine)
            if target is None:
                continue
            return target, {"auto": True, "suggest": False}.get(edit.get("mode"), sure)
        return None, False

    def _rule(self, ctx, t):
        """The payee rule of the account's owner for this transaction (a rule names its owner: another owner's charges
        at the same merchant are not filed by it)."""
        owner = ctx["accounts"][ctx["bank"][t["bank_account_id"]]["account_id"]]["entity_id"]
        for k in self._keys(ctx, t):
            found = ctx["rules"].get(k) or {}
            rule = found.get(owner) or found.get(None)
            if rule:
                return rule
        return None

    def classify(self):
        db = self._open()
        try:
            with db:                                          # open purchases: their charges already in the feed
                purchases.charge_first(db, self.actor)
            ctx = self._context(db)
            claimed = {(r[0], r[1]) for r in db.execute(
                "SELECT b.account_id, t.entry_id FROM bank_transactions t JOIN bank_accounts b ON b.id = t.bank_account_id "
                "WHERE t.entry_id IS NOT NULL AND b.account_id IS NOT NULL")}
            seen = self._seen(db, ctx)
            counts = Counter()
            rows = [dict(r) for r in db.execute(
                "SELECT * FROM bank_transactions WHERE status IN ('new', 'waiting', 'unmapped', 'pending', 'question', 'before_start') "
                "ORDER BY date, id")]
            done = set()
            for t in rows:
                if t["id"] in done:
                    continue
                try:
                    with db:
                        outcome = self._take(db, ctx, t, claimed, seen, done)
                except (LedgerError, ValueError) as error:
                    outcome = "error"
                    with db:
                        db.execute("UPDATE bank_transactions SET reason = ? WHERE id = ?", (str(error)[:300], t["id"]))
                counts[outcome] += 1
            with db:
                purchases.settle(db)                          # purchases asked about: matched once answered
                counts.update(self._identify_securities(db, ctx))
            counts.update(self._classify_trades(db, ctx, claimed))
            with db:
                counts.update(self._openings(db, ctx))
                counts.update(self._investment_openings(db, ctx))
                counts.update(self._balances(db, ctx))
            return {k: v for k, v in counts.items() if k not in ("same",)}
        finally:
            db.close()

    def _seen(self, db, ctx):
        """Entries on each connected ledger account (an entry this account's own feed made is claimed by it; one
        an answer on another account posted here — a payment to this card — is not), by what the entry moved on
        the account — a split's lines together, as the bank shows one amount: {account: {amount: [(day, entry)]}}."""
        out = defaultdict(lambda: defaultdict(list))
        linked = {b["account_id"] for b in ctx["bank"].values() if b["account_id"]}
        if not linked:
            return out
        marks = ",".join("?" * len(linked))
        totals = defaultdict(Decimal)
        days = {}
        for r in db.execute(f"SELECT l.account_id, l.amount, e.occurred_on, e.id FROM lines l JOIN entries e ON e.id = l.entry_id "
                            f"WHERE l.account_id IN ({marks}) AND e.status = 'posted' AND e.kind != 'opening' "
                            f"AND (l.asset_id = 'USD' OR l.asset_id IS NULL)", tuple(linked)):
            totals[(r[0], r[3])] += q(r[1])
            days[r[3]] = r[2]
        for (account, entry_id), total in totals.items():
            out[account][store.text(total)].append((days[entry_id], entry_id))
        return out

    def _set(self, db, t, status, reason=None, entry_id=None, question_id=None, matched_id=None):
        db.execute("UPDATE bank_transactions SET status = ?, reason = ?, entry_id = coalesce(?, entry_id), question_id = coalesce(?, question_id), "
                   "matched_id = coalesce(?, matched_id), updated_at = ? WHERE id = ?",
                   (status, reason, entry_id, question_id, matched_id, now(), t["id"]))
        t["status"] = status

    def _take(self, db, ctx, t, claimed, seen, done):
        bank = ctx["bank"].get(t["bank_account_id"])
        was = t["status"]
        if bank is not None and bank["ignored"]:
            if was != "ignored":
                self._set(db, t, "ignored", "account ignored: not part of these books")
            return "ignored"
        if bank is None or not bank["account_id"]:
            if was != "unmapped":
                self._set(db, t, "unmapped", "the account is not mapped to one of yours yet")
            return "unmapped"
        if bank["mode"] == "off":
            self._set(db, t, "ignored", "account switched off")
            return "off"
        if t["pending"]:
            if was != "pending":
                self._set(db, t, "pending", "waits until it posts")
            return "pending"
        if (t["currency"] or "USD") != "USD":
            self._set(db, t, "unsupported", f"{t['currency']}: only US dollar accounts are read")
            return "unsupported"
        partner = self._pass_through(db, ctx, t)
        if partner is not None:                               # a bill-pay card passing a loan payment through
            why = "passes a loan payment through: paid from another account, nothing stays on this one"
            for side in (t, partner):
                if side["status"] == "question" and side.get("question_id"):
                    db.execute("UPDATE questions SET status = 'dismissed', answered_at = ?, answer = ? WHERE id = ? AND status = 'open'",
                               (now(), json.dumps({"action": "withdrawn", "why": why}), side["question_id"]))
                self._set(db, side, "ignored", why)
                done.add(side["id"])
            return "pass_through"
        account = bank["account_id"]
        amount = -q(t["amount"])                              # the line on the account
        if amount == 0:                                       # nothing moved (a $0 notice): never a transfer or a question
            if was == "question" and t.get("question_id"):
                db.execute("UPDATE questions SET status = 'dismissed', answered_at = ?, answer = ? WHERE id = ? AND status = 'open'",
                           (now(), json.dumps({"action": "withdrawn", "why": "no money moved"}), t["question_id"]))
            self._set(db, t, "ignored", "no money moved")
            return "ignored"
        when = day(t["date"])                                 # already in the books?
        window = TRANSFER_MATCH_DAYS if self._transfer_like(t) else MATCH_DAYS
        for d, entry_id in sorted(seen[account].get(store.text(amount), ()), key=lambda x: abs((day(x[0]) - when).days)):
            if (account, entry_id) not in claimed and abs((day(d) - when).days) <= window:
                claimed.add((account, entry_id))
                if was == "question" and t.get("question_id"):
                    db.execute("UPDATE questions SET status = 'dismissed', answered_at = ?, answer = ? WHERE id = ? AND status = 'open'",
                               (now(), json.dumps({"action": "withdrawn", "why": "already in the books"}), t["question_id"]))
                self._set(db, t, "covered", "already in the books", entry_id=entry_id)
                return "covered"
        bought = purchases.plan(db, ctx, t)                  # a submitted purchase this pays: filed by its items
        refile = bool(bought and bought["refile"])           # a charge from the books before the feed start, released to be
        if was == "before_start" and not refile:             # filed again by its order: posted by the order, start or not
            return "same"
        closed = Ledger(db).closed_through(ctx["accounts"][account]["entity_id"])
        if closed and t["date"] <= closed:                    # a filed year is never posted to
            if was == "question" and t.get("question_id"):
                db.execute("UPDATE questions SET status = 'dismissed', answered_at = ?, answer = ? WHERE id = ? AND status = 'open'",
                           (now(), json.dumps({"action": "withdrawn", "why": "in a closed period"}), t["question_id"]))
            self._set(db, t, "before_start", "in a closed (filed) period: kept for review, never posted")
            return "before_start"
        if was != "question" and not refile and bank["start"] and day(t["date"]) < day(bank["start"]) - timedelta(days=GRACE_DAYS):
            self._set(db, t, "before_start", "before the account's feed start and not found in the books")
            return "before_start"
        paid = documents.find(db, ctx["accounts"][account]["entity_id"], amount, t["date"],   # an open bill or invoice it pays
                              " ".join(filter(None, (self._description(t), t.get("merchant_name"), t.get("name")))), self._payee_name(ctx, t))
        if paid and paid["sure"]:
            entry_id = self._post_document(db, ctx, t, paid["document"], ORIGIN)
            d = paid["document"]["row"]
            if was == "question" and t.get("question_id"):
                db.execute("UPDATE questions SET status = 'answered', answer = ?, entry_id = ?, answered_at = ? WHERE id = ? AND status = 'open'",
                           (json.dumps({"action": "document", "document_id": d["id"], "by_rule": True}), entry_id, now(), t["question_id"]))
            self._set(db, t, "posted", f"pays {d['kind']} {d['number']}", entry_id=entry_id)
            return "posted"
        ctx.setdefault("documents", {})[t["id"]] = paid       # not sure: the question offers it
        if amount < 0:
            loan = self._loan_for(ctx, t)
            if loan is not None:
                other = self._counterpart(db, ctx, t)          # money moved to a connected account first (a card that
                if other is not None and self._transfer_like(other):     # pays the lender): a transfer, not the payment
                    self._transfer(db, ctx, t, other, done)
                    return "transfer"
                return self._loan_payment(db, ctx, t, loan)
        if bought is not None:
            plan = bought if bought["refile"] else self._review(ctx, t, bought)
        else:
            plan = self._plan(ctx, t) or self._broker_plan(db, ctx, t)
        if plan and plan.get("learned") and plan.get("action") != "my_account" and self._transfer_like(t):
            other = self._counterpart(db, ctx, t)            # a transfer both banks show beats what the payee's history says
            if other is not None and self._transfer_like(other):   # (the owner's own rules still win)
                self._transfer(db, ctx, t, other, done)
                return "transfer"
        if plan is None and self._transfer_like(t) or plan and plan.get("action") == "my_account" and plan.get("account_id") in ctx["linked"]:
            other = self._counterpart(db, ctx, t)
            if other is not None:
                self._transfer(db, ctx, t, other, done)
                return "transfer"
            others = ctx["linked"] - {account}
            if others and (ctx["today"] - day(t["date"])).days < WAIT_DAYS:
                if was != "waiting":
                    self._set(db, t, "waiting", "waiting for the other side of the transfer")
                return "waiting"
            if plan is None or plan.get("action") == "my_account":
                if was == "question":
                    self._resuggest(db, ctx, t, plan)
                    return "same"
                self._ask(db, ctx, t, "bank_transfer", plan)
                return "question"
        if plan and plan.get("sure"):
            entry_id = self._post(db, ctx, t, plan, origin=ORIGIN, memo=plan.get("memo") if bought else None)
            if bought:
                purchases.link(db, plan, t, entry_id)
            if was == "question" and t.get("question_id"):
                db.execute("UPDATE questions SET status = 'answered', answer = ?, entry_id = ?, answered_at = ? WHERE id = ? AND status = 'open'",
                           (json.dumps({**{k: v for k, v in plan.items() if k not in ("sure", "learned", "own_limit")}, "by_rule": True}), entry_id, now(),
                            t["question_id"]))
            self._set(db, t, "posted", plan.get("why"), entry_id=entry_id)
            return "posted"
        if was == "question" and not (bought and db.execute("SELECT status FROM purchase_payments WHERE id = ?",
                                                             (bought["purchase_payment"],)).fetchone()[0] != "asked"):
            if bought is None:                               # a purchase's question is filed by its items
                self._resuggest(db, ctx, t, plan)
            return "same"
        self._ask(db, ctx, t, "bank_outflow" if amount < 0 else "bank_inflow", plan)
        if bought:
            purchases.link(db, plan, t, asked=True)
        return "question"

    def _transfer_like(self, t):
        if t["category_detailed"] in NOT_TRANSFERS:
            return False
        return t["category"] in TRANSFER_PRIMARY or t["category_detailed"] in TRANSFER_DETAILED

    # ---- loan payments ---------------------------------------------------------------------------------
    def _loan_for(self, ctx, t):
        """The connected loan a payment goes to: one whose payment amount (last or next) is this amount, else
        the only connected loan of the kind Plaid's category names (mortgage, student loan). None otherwise."""
        if not ctx["loans"]:
            return None
        paid = q(t["amount"])
        for account, loan in ctx["loans"].items():
            amounts = {s["last_payment_amount"] for s in loan["snapshots"] if s["last_payment_amount"]}
            nxt = loan["details"].get("next_monthly_payment") or loan["details"].get("minimum_payment_amount")
            if nxt is not None:
                amounts.add(store.text(q(nxt)))
            if any(q(a) == paid for a in amounts):
                return account
        kind = LOAN_CATEGORIES.get(t["category_detailed"])
        same = [a for a, loan in ctx["loans"].items() if loan["kind"] == kind]
        return same[0] if kind and len(same) == 1 else None

    def _pass_through(self, db, ctx, t):
        """The other half of a loan payment a card only passes through (a bill-pay card: the lender is paid
        from the bank account, and the card shows a credit "payment" and a charge to the lender of the same
        amount within 2 days): the other half's row, or None. Only on credit accounts, only for a charge that
        is a connected loan's payment, only with a credit labelled a transfer, income, or the same as the charge
        (issuers label the bill-pay credit any of these ways; a card earns no income, so none is a refund, and a
        credit labelled like the charge that reverses it leaves nothing on the card either)."""
        if not ctx["loans"] or (ctx["bank"].get(t["bank_account_id"]) or {}).get("type") != "credit":
            return None
        when = day(t["date"])
        for o in db.execute("SELECT * FROM bank_transactions WHERE bank_account_id = ? AND amount = ? AND id != ? AND pending = 0 "
                            "AND status NOT IN ('removed', 'posted')", (t["bank_account_id"], store.text(-q(t["amount"])), t["id"])):
            o = dict(o)
            if abs((day(o["date"]) - when).days) > 2:
                continue
            charge, credit = (t, o) if q(t["amount"]) > 0 else (o, t)
            labelled = (self._transfer_like(credit) or credit["category"] == "INCOME"
                        or credit["category_detailed"] and credit["category_detailed"] == charge["category_detailed"])
            if labelled and self._loan_for(ctx, charge) is not None:
                return o
        return None

    def _loan_figures(self, ctx, account, t):
        """Principal and interest of this payment from the lender's snapshots around it: the snapshot that first
        shows a payment of this amount dated near the bank's date, against the last snapshot before the lender's
        figures moved. Lenders update the balance and year-to-date figures and the last payment date separately,
        in either order: when the figures moved before the date, the earlier snapshots with the previous date are
        looked back through; when the date moved first, the later snapshots with this date are looked ahead to.
        None while the lender has not recorded it (or when FinSoft did not see the figures before it)."""
        snaps = ctx["loans"][account]["snapshots"]
        paid, when = q(t["amount"]), day(t["date"])
        moved = lambda a, b: any(a[k] != b[k] for k in ("balance", "ytd_principal", "ytd_interest"))
        for i in range(1, len(snaps)):
            before, after = snaps[i - 1], snaps[i]
            if not after["last_payment_date"] or after["last_payment_date"] == before["last_payment_date"]:
                continue
            gap = (day(after["last_payment_date"]) - when).days
            if not -LOAN_DAYS[0] <= gap <= LOAN_DAYS[1]:
                continue
            if after["last_payment_amount"] is not None and q(after["last_payment_amount"]) != paid:
                continue
            j = i - 1                                   # figures moved before the date: back to the last snapshot before they did
            while j > 0 and not moved(snaps[j], after) and snaps[j - 1]["last_payment_date"] == before["last_payment_date"]:
                j -= 1
            before = snaps[j]
            k = i                                       # the date moved first: ahead to the first snapshot that shows the figures
            while not moved(before, snaps[k]) and k + 1 < len(snaps) and snaps[k + 1]["last_payment_date"] == after["last_payment_date"]:
                k += 1
            if not moved(before, snaps[k]):
                return None                             # the lender has the date, not yet the figures
            after = snaps[k]
            principal = None
            if before["ytd_principal"] is not None and after["ytd_principal"] is not None and q(after["ytd_principal"]) >= q(before["ytd_principal"]):
                principal = q(after["ytd_principal"]) - q(before["ytd_principal"])
            elif before["balance"] is not None and after["balance"] is not None:
                principal = q(before["balance"]) - q(after["balance"])
            interest = None
            if after["ytd_interest"] is not None:
                if before["ytd_interest"] is not None and q(after["ytd_interest"]) >= q(before["ytd_interest"]):
                    interest = q(after["ytd_interest"]) - q(before["ytd_interest"])
                elif after["last_payment_date"][:4] != (before["last_payment_date"] or "")[:4]:
                    interest = q(after["ytd_interest"])            # the first payment of a new year
            if principal is None or interest is None or principal < 0 or interest < 0 or principal + interest > paid:
                return None
            return {"principal": principal, "interest": interest, "escrow": paid - principal - interest,
                    "as_of": after["last_payment_date"], "balance": after["balance"]}
        return None

    def _last_split(self, db, ctx, mine, loan_account):
        """How the books split the last payment from this account to the loan: [(account, amount, memo)] of the
        entry's other lines, a line to Transfers in transit standing for the loan when its linked entry is the loan's."""
        for (entry_id,) in db.execute(
                "SELECT e.id FROM entries e WHERE e.status = 'posted' AND e.kind != 'opening' AND EXISTS (SELECT 1 FROM lines l "
                "WHERE l.entry_id = e.id AND l.account_id = ?) ORDER BY e.occurred_on DESC LIMIT 400", (mine,)):
            lines = db.execute("SELECT l.account_id, l.amount, l.memo, e.link_id FROM lines l JOIN entries e ON e.id = l.entry_id "
                               "WHERE l.entry_id = ? AND l.account_id != ?", (entry_id, mine)).fetchall()
            out, found = [], False
            for account, amount, memo, link in lines:
                a = ctx["accounts"].get(account)
                if account == loan_account:
                    found = True
                elif a and a["subtype"] == "in_transit" and link and db.execute(
                        "SELECT 1 FROM entries e JOIN lines l ON l.entry_id = e.id WHERE e.link_id = ? AND e.id != ? AND e.status = 'posted' "
                        "AND l.account_id = ?", (link, entry_id, loan_account)).fetchone():
                    account, found = loan_account, True
                out.append((account, q(amount), memo))
            if found and len(out) >= 2:
                return out
        return None

    def _loan_suggestion(self, db, ctx, t, account, figures):
        """A split for a loan payment: principal to the loan, interest, and the rest (escrow) — amounts from the
        lender's figures when FinSoft has them, else as the books split the last payment."""
        mine = ctx["accounts"][ctx["bank"][t["bank_account_id"]]["account_id"]]
        paid = q(t["amount"])
        last = self._last_split(db, ctx, mine["id"], account) or []
        interest_of = lambda a: (ctx["accounts"].get(a) or {}).get("type") == "expense" and "interest" in ctx["accounts"][a]["name"].lower()
        principal_line = next((x for x in last if x[0] == account), None)
        interest_line = next((x for x in last if interest_of(x[0])), None)
        rest = [x for x in last if x is not principal_line and x is not interest_line]
        interest_category = interest_line[0] if interest_line else self._interest_category(ctx, mine["entity_id"], ctx["loans"][account]["kind"])
        text = lambda v: None if v is None else store.text(v)
        complete = False
        if figures:
            principal, interest, escrow = figures["principal"], figures["interest"], figures["escrow"]
            # fully explained: principal and interest from the lender, and the rest equal to the escrow lines of the last
            # payment (no escrow change) — then it can post without asking
            complete = interest_category is not None and (
                (bool(rest) and all(x[0] for x in rest) and sum(x[1] for x in rest) == escrow) or (not rest and escrow == 0))
            if rest and sum(x[1] for x in rest) != escrow and len(rest) == 1:
                rest = [(rest[0][0], escrow, rest[0][2])]
            elif not rest and escrow:
                rest = [(None, escrow, "Escrow")]
            source = "lender"
        else:
            principal = principal_line[1] if principal_line else None
            interest = interest_line[1] if interest_line else None
            source = "last_payment" if last else None
        splits = [{"account_id": account, "amount": text(principal), "memo": "Principal"},
                  {"category_id": interest_category, "amount": text(interest), "memo": "Interest"}]
        for a, value, memo in rest:
            is_category = a is not None and (ctx["accounts"].get(a) or {}).get("type") in ("income", "expense")
            splits.append({"category_id" if is_category or a is None else "account_id": a, "amount": text(value), "memo": memo})
        return {"action": "payment", "splits": splits, "source": source, "complete": complete}, \
            {"account": ctx["accounts"][account]["name"], "account_id": account, "kind": ctx["loans"][account]["kind"],
             "lender": ctx["loans"][account]["bank"]["institution"], "source": source,
             **({k: text(figures[k]) for k in ("principal", "interest", "escrow")} | {"as_of": figures["as_of"], "balance": figures["balance"]}
                if figures else {}),
             "rate": rate(ctx["loans"][account]["details"])}

    def _interest_category(self, ctx, entity, kind):
        """The owner's interest category for a loan: one named for mortgage (or loan) interest, else any interest expense."""
        words = ("mortgage interest", "interest mortgage") if kind == "mortgage" else ("loan interest", "student loan")
        found = None
        for c in sorted(ctx["accounts"].values(), key=lambda c: (c["parent_id"] is not None, c["name"])):
            if c["entity_id"] == entity and c["type"] == "expense" and c["subtype"] == "category" and "interest" in c["name"].lower():
                if any(w in c["name"].lower() for w in words):
                    return c["id"]
                found = found or c["id"]
        return found

    def _loan_payment(self, db, ctx, t, account):
        """A payment to a connected loan: wait for the lender's figures (up to 7 days); post it split by them when they
        explain it fully (principal, interest, and escrow as the last payment's), else ask with the split filled in."""
        ctx["loan_busy"].add(account)
        was = t["status"]
        figures = self._loan_figures(ctx, account, t)
        if figures is None and (ctx["today"] - day(t["date"])).days < LOAN_WAIT_DAYS:
            if was == "question":
                return "same"
            if was != "waiting":
                self._set(db, t, "waiting", "waiting for the lender to record the payment")
            return "waiting"
        suggestion, loan = self._loan_suggestion(db, ctx, t, account, figures)
        if suggestion["complete"]:
            plan = {"action": "payment", "splits": suggestion["splits"]}
            entry_id = self._post(db, ctx, t, plan, origin=ORIGIN, payee=loan["lender"])
            if was == "question" and t.get("question_id"):
                db.execute("UPDATE questions SET status = 'answered', answer = ?, entry_id = ?, answered_at = ? WHERE id = ? AND status = 'open'",
                           (json.dumps({**plan, "by_rule": True}), entry_id, now(), t["question_id"]))
            self._set(db, t, "posted", "a loan payment split by the lender's figures", entry_id=entry_id)
            return "posted"
        if was == "question":
            old = db.execute("SELECT payload FROM questions WHERE id = ?", (t["question_id"],)).fetchone()
            asked = (json.loads(old[0]).get("loan") or {}) if old else {}
            if not figures or asked.get("source") == "lender" and all(
                    asked.get(k) == loan.get(k) for k in ("principal", "interest", "escrow")):
                return "same"                           # asked already, with these figures
        self._ask(db, ctx, t, "bank_outflow", extra={"suggestion": suggestion, "loan": loan})
        return "question"

    def _balances(self, db, ctx):
        """A loan already in the books whose balance differs from the lender's: asked once (adjust or leave it),
        while no payment to it is waiting or asked."""
        counts = Counter()
        for account, loan in ctx["loans"].items():
            b = loan["bank"]
            if not b["start"] or b["balance_current"] is None or account in ctx["loan_busy"]:
                continue
            external = "balance:" + b["id"]
            if db.execute("SELECT 1 FROM questions WHERE origin = 'bank' AND external_id = ?", (external,)).fetchone():
                continue
            books = sum((q(r[0]) for r in db.execute(
                "SELECT l.amount FROM lines l JOIN entries e ON e.id = l.entry_id WHERE l.account_id = ? AND e.status = 'posted' "
                "AND (l.asset_id = 'USD' OR l.asset_id IS NULL)", (account,))), Decimal(0))
            lender = -q(b["balance_current"])
            difference = lender - books
            if difference == 0:
                continue
            a = ctx["accounts"][account]
            interest = self._interest_category(ctx, a["entity_id"], loan["kind"])
            on = (b["balance_at"] or now())[:10]
            payload = {"tx": {"network": "bank", "tx_hash": external, "note": None, "failed": False, "movements": []},
                       "display": [{"asset": "USD", "label": "USD", "quantity": store.text(difference), "role": "principal", "counterparty": b["institution"]}],
                       "options": list(ANSWERS["bank_balance"]),
                       "bank": {"institution": b["institution"], "account": b["name"], "mask": b["mask"], "date": on},
                       "balance": {"books": store.text(books), "lender": store.text(lender), "difference": store.text(difference), "day": on,
                                   "category_id": interest}}
            db.execute("INSERT INTO questions (id, kind, status, account_id, occurred_at, summary, payload, origin, external_id, created_at) "
                       "VALUES (?, 'bank_balance', 'open', ?, ?, ?, ?, 'bank', ?, ?)",
                       (new_id("q"), account, on + "T23:59:59Z",
                        f"{a['name']}: the books say ${store.text(-books)} owed, {b['institution'] or 'the lender'} says ${store.text(-lender)}",
                        json.dumps(payload), external, now()))
            counts["balance_question"] += 1
        return counts

    def _plan(self, ctx, t):
        """What a rule or the books' history says, with the exception for large charges applied. A rule naming
        another company's account no longer applies (two companies keep separate books): it is asked."""
        plan = self._match(ctx, t)
        if plan and plan.get("action") == "my_account" and self._separate(
                ctx, ctx["bank"][t["bank_account_id"]]["account_id"], plan.get("account_id")):
            plan = None
        return self._review(ctx, t, plan)

    def _review(self, ctx, t, plan):
        """The exception: a charge above the owner's amount (Rules page) is always asked, whatever rule matched — but a
        split rule with its own upper limit, which stands in for the book's amount for that payee."""
        if plan and plan.get("own_limit"):
            return plan
        limit = ctx["review_above"].get(ctx["accounts"][ctx["bank"][t["bank_account_id"]]["account_id"]]["entity_id"])
        if plan and plan.get("sure") and limit is not None and plan.get("action") != "my_account" and q(t["amount"]) > limit:
            return {**plan, "sure": False, "why": f"{plan.get('why')}; charges above ${limit:,.2f} are always asked"}
        return plan

    def _match(self, ctx, t):
        """What a rule or the books' history says: {action, category_id | account_id, sure, why} or None. An account
        rule (everything on this account to one category) comes first; transfers and card payments are not charges,
        so they still pair with the other side."""
        account_rule = ctx["account_rules"].get(ctx["bank"][t["bank_account_id"]]["account_id"])
        if account_rule and not self._transfer_like(t):
            category = ctx["accounts"].get(account_rule["category_id"])
            if category is not None:
                amount = -q(t["amount"])
                action = "income" if category["type"] == "income" else ("payment" if amount < 0 else "refund")
                return {"action": action, "category_id": category["id"], "sure": account_rule.get("mode", "auto") == "auto",
                        "why": "the account's rule"}
        rule, over = self._rule(ctx, t), None
        if rule and not self._covers(ctx, rule, t):
            rule, over = None, rule                   # the rule covers other amounts only: this one is asked
        if rule and rule.get("parts"):
            return {"action": "payment", "splits": shares(rule["parts"], q(t["amount"])), "sure": True,
                    "own_limit": rule.get("below") is not None, "why": "a split rule for this payee"}
        if rule:
            return {**{k: rule[k] for k in ("action", "category_id", "account_id", "payee") if rule.get(k)}, "sure": True,
                    "why": "a rule for this payee"}
        plan = self._from_history(ctx, t)
        if plan and over:
            plan = {**plan, "sure": False, "why": f"{plan['why']}; the payee's rule covers {covered(over) or 'other charges'}"}
        return plan

    def _covers(self, ctx, rule, t):
        """Whether a payee rule is for this amount. A split rule shares out charges only (a refund is asked), and only
        while every category it names is still there."""
        amount = q(t["amount"])                       # Plaid: positive is money out of the account
        if rule.get("parts") and (amount <= 0 or any(p["category_id"] not in ctx["accounts"] for p in rule["parts"])):
            return False
        return (rule.get("below") is None or abs(amount) < q(rule["below"])) and (
            rule.get("at_least") is None or abs(amount) >= q(rule["at_least"]))

    def _from_history(self, ctx, t):
        target, sure = self._learned(ctx, t)
        if target is None:
            return None
        kind, target_id = target[0], target[1]
        entity = ctx["accounts"][ctx["bank"][t["bank_account_id"]]["account_id"]]["entity_id"]
        if kind == "category":
            category = ctx["accounts"].get(target_id)
            if category is None or category["entity_id"] != entity:
                return None
            amount = -q(t["amount"])
            action = "income" if category["type"] == "income" else ("payment" if amount < 0 else "refund")
            return {"action": action, "category_id": target_id, "sure": sure, "why": "filed this way before", "learned": True}
        if target_id == ctx["bank"][t["bank_account_id"]]["account_id"]:
            return None
        if self._separate(ctx, ctx["bank"][t["bank_account_id"]]["account_id"], target_id):
            return None                                       # another company's account: its books are its own
        return {"action": "my_account", "account_id": target_id, "sure": sure and target_id not in ctx["linked"],
                "why": "moved to this account before", "learned": True}

    def _counterpart(self, db, ctx, t):
        """The other side of a transfer among connected accounts: the opposite amount within 5 days."""
        mine = ctx["bank"][t["bank_account_id"]]["account_id"]
        when = day(t["date"])
        best = None
        for o in db.execute("SELECT * FROM bank_transactions t WHERE amount = ? AND id != ? AND pending = 0 AND matched_id IS NULL "
                            "AND (status IN ('new', 'waiting', 'question', 'covered', 'before_start') OR status = 'posted' AND EXISTS ("
                            "SELECT 1 FROM lines l JOIN accounts a ON a.id = l.account_id WHERE l.entry_id = t.entry_id AND (a.subtype = 'in_transit' "
                            "OR a.type = 'equity' AND a.subtype IN ('transfers', 'contributions', 'distributions') "
                            "AND (SELECT count(*) FROM lines x WHERE x.entry_id = t.entry_id) = 2)))",
                            (store.text(-q(t["amount"])), t["id"])):
            b = ctx["bank"].get(o["bank_account_id"])
            if not b or not b["account_id"] or b["account_id"] == mine or b["mode"] != "on" or b["ignored"]:
                continue
            if self._separate(ctx, mine, b["account_id"]):
                continue                                      # another company's account: each book files its own side
            if self._pass_through(db, ctx, dict(o)) is not None:
                continue                                      # half of a card's pass-through, not a transfer
            gap = abs((day(o["date"]) - when).days)
            if gap > TRANSFER_DAYS:
                continue
            if o["status"] in ("new", "waiting") and b["start"] and day(o["date"]) < day(b["start"]) - timedelta(days=GRACE_DAYS):
                continue                                      # before its account's start: kept for review, never paired
            if q(o["amount"]) == 0:
                continue
            if o["status"] == "covered" and not self._transfer_like(dict(o)) and not self._transfer_like(t):
                continue
            score = (gap, not self._transfer_like(dict(o)))
            if best is None or score < best[0]:
                best = (score, dict(o))
        return best and best[1]

    def _transfer(self, db, ctx, t, other, done):
        """Post both sides of a transfer between connected accounts (a side the books already have stays)."""
        link = "bank:" + ":".join(sorted((t["id"], other["id"])))
        sides = [t] + ([other] if other["status"] not in ("covered", "before_start", "posted") else [])
        a = ctx["accounts"][ctx["bank"][t["bank_account_id"]]["account_id"]]
        b = ctx["accounts"][ctx["bank"][other["bank_account_id"]]["account_id"]]
        for side in sides:
            mine, theirs = (a, b) if side is t else (b, a)
            amount = -q(side["amount"])
            if mine["entity_id"] == theirs["entity_id"]:
                counter = [Line(self._account(db, mine["entity_id"], "asset", "in_transit", "Transfers in transit"), -amount, role="counter")]
            else:
                src, dst = (mine, theirs) if amount < 0 else (theirs, mine)
                pair = self._between(db, src["entity_id"], dst["entity_id"], abs(amount))
                counter = [pair[0] if mine is src else pair[1]]
            entry = Entry(side["date"], "transfer", ORIGIN, [Line(mine["id"], amount, "USD", amount, "cash", cleared="c")] + counter,
                          payee=self._payee(side), memo=self._memo(side), description=self._description(side),
                          external_id=self._external(db, side), link_id=link)
            entry_id = Ledger(db, self.actor).post(entry)
            if side.get("question_id") and side["status"] == "question":
                db.execute("UPDATE questions SET status = 'answered', answer = ?, entry_id = ?, answered_at = ? WHERE id = ? AND status = 'open'",
                           (json.dumps({"action": "my_account", "account_id": theirs["id"], "by_rule": True}), entry_id, now(), side["question_id"]))
            self._set(db, side, "posted", f"transfer with {theirs['name']}", entry_id=entry_id,
                      matched_id=other["id"] if side is t else t["id"])
            done.add(side["id"])
        if other["status"] in ("covered", "before_start", "posted"):
            db.execute("UPDATE bank_transactions SET matched_id = ? WHERE id = ?", (t["id"], other["id"]))

    def _between(self, db, src_entity, dst_entity, amount):
        """Money crossing entities: person → company is a contribution, company → person a distribution, otherwise a
        transfer between them. Two companies' books are separate: never a transfer. Returns (src line, dst line)."""
        src, dst = store.between_accounts(db, src_entity, dst_entity, ORIGIN)
        return (Line(src, amount, role="counter"), Line(dst, -amount, role="counter"))

    def _separate(self, ctx, account_a, account_b):
        """Whether the two accounts are in two companies' separate books."""
        a, b = ctx["accounts"].get(account_a), ctx["accounts"].get(account_b)
        return bool(a and b) and store.separate_books(a["entity_kind"], a["entity_id"], b["entity_kind"], b["entity_id"])

    def _account(self, db, entity, type_, subtype, name):
        return system_account(db, entity, type_, subtype, name, ORIGIN)

    def _payload(self, t):
        return json.loads(t["payload"]) if isinstance(t.get("payload"), str) else (t.get("payload") or {})

    def _description(self, t):
        return self._payload(t).get("original_description") or t.get("name")

    def _payee(self, t):
        return t.get("merchant_name") or t.get("name")

    def _memo(self, t):
        payload = json.loads(t["payload"]) if isinstance(t.get("payload"), str) else (t.get("payload") or {})
        memo = payload.get("original_description") or t.get("name")
        return None if memo == self._payee(t) else memo

    def _external(self, db, t):
        n = db.execute("SELECT count(*) FROM entries WHERE external_id = ? OR external_id LIKE ?", (t["id"], t["id"] + "#%")).fetchone()[0]
        return t["id"] if n == 0 else f"{t['id']}#{n}"

    def _to_account(self, db, ctx, mine, account_id, counter):
        """Lines that send ``counter`` (the amount the other account receives) to another account of the owner's."""
        other = ctx["accounts"].get(account_id)
        if other is None or not other["is_financial"] or other["id"] == mine["id"]:
            raise ValueError("Choose another account of yours")
        if other["subtype"] == "crypto_wallet":
            raise ValueError(f"{other['name']} is a self-custody wallet: it holds coins, not dollars from a bank")
        if self._separate(ctx, mine["id"], other["id"]):
            raise ValueError("That account is in another company's books, and each company keeps its own: "
                             "file this as a payment or income here")
        if other["id"] in ctx["linked"]:                  # its own feed posts the other side
            if other["entity_id"] != mine["entity_id"]:   # across owners: a contribution, distribution or transfer, paired later
                src, dst = (mine, other) if counter > 0 else (other, mine)
                pair = self._between(db, src["entity_id"], dst["entity_id"], abs(counter))
                return [pair[0] if mine is src else pair[1]]
            return [Line(self._account(db, mine["entity_id"], "asset", "in_transit", "Transfers in transit"), counter, role="counter")]
        if other["entity_id"] == mine["entity_id"]:
            return [Line(other["id"], counter, "USD", counter, "cash")]
        src, dst = (mine, other) if counter > 0 else (other, mine)
        pair = self._between(db, src["entity_id"], dst["entity_id"], abs(counter))
        return [Line(other["id"], counter, "USD", counter, "cash"), *pair]

    def _side_on(self, db, ctx, t, account_id):
        """The other side of a transfer the owner says went to (or came from) ``account_id``, an account with its own
        feed: the opposite amount there within 10 days, not paired with anything yet, closest first — or None."""
        mine = ctx["accounts"][ctx["bank"][t["bank_account_id"]]["account_id"]]
        if self._separate(ctx, mine["id"], account_id):
            return None
        when, best = day(t["date"]), None
        for o in db.execute("SELECT t.* FROM bank_transactions t JOIN bank_accounts b ON b.id = t.bank_account_id WHERE b.account_id = ? "
                            "AND t.amount = ? AND t.id != ? AND t.pending = 0 AND t.matched_id IS NULL "
                            "AND t.status IN ('new', 'waiting', 'question', 'covered', 'posted')",
                            (account_id, store.text(-q(t["amount"])), t["id"])):
            gap = abs((day(o["date"]) - when).days)
            if gap <= TRANSFER_MATCH_DAYS and (best is None or gap < best[0]):
                best = (gap, dict(o))
        return best and best[1]

    def _pair_answered(self, db, ctx, t, other):
        """Post the owner's "to my own account" answer with the other account's side of it. A side its feed already
        filed some other way (a deposit from the owner filed by the payee's history, say) is re-filed to the transfer
        first: the owner's answer says both are one movement of money. Returns this side's entry."""
        if other["status"] in ("covered", "posted") and other["entry_id"]:
            mine = ctx["accounts"][ctx["bank"][t["bank_account_id"]]["account_id"]]
            theirs = ctx["accounts"][ctx["bank"][other["bank_account_id"]]["account_id"]]
            amount = -q(other["amount"])                  # on the other account
            if mine["entity_id"] == theirs["entity_id"]:
                want = self._account(db, theirs["entity_id"], "asset", "in_transit", "Transfers in transit")
            else:
                src, dst = (theirs, mine) if amount < 0 else (mine, theirs)
                pair = self._between(db, src["entity_id"], dst["entity_id"], abs(amount))
                want = (pair[0] if theirs is src else pair[1]).account_id
            lines = db.execute("SELECT l.id, l.account_id, l.asset_id FROM lines l JOIN entries e ON e.id = l.entry_id "
                               "WHERE l.entry_id = ? AND e.status = 'posted'", (other["entry_id"],)).fetchall()
            counter = [l for l in lines if l["account_id"] != theirs["id"]]
            if len(lines) != 2 or len(counter) != 1 or counter[0]["asset_id"] not in (None, "USD"):
                raise ValueError(f"{theirs['name']}'s side of this transfer is already in the books, split: change it there first")
            closed = Ledger(db).closed_through(theirs["entity_id"])
            if closed and other["date"] <= closed:
                raise ValueError(f"{theirs['name']}'s side of this transfer is in a closed (filed) year")
            if counter[0]["account_id"] != want:
                before = counter[0]["account_id"]
                db.execute("UPDATE lines SET account_id = ?, asset_id = NULL, quantity = NULL WHERE id = ?", (want, counter[0]["id"]))
                Ledger(db, self.actor).log("move_line", other["entry_id"], {
                    "line": counter[0]["id"], "from": before, "from_name": (ctx["accounts"].get(before) or {}).get("name"), "to": want,
                    "amount": store.text(-amount), "why": "the owner answered that it is a transfer with " + mine["name"]})
        done = set()
        self._transfer(db, ctx, t, other, done)
        return db.execute("SELECT entry_id FROM bank_transactions WHERE id = ?", (t["id"],)).fetchone()[0]

    def _payee_name(self, ctx, t):
        res = self._resolution(ctx, t)
        return ctx["payees"].display.get(res.payee_id) or (res.name if res.how != "unresolved" else None)

    def _post_document(self, db, ctx, t, doc, origin):
        """Record the transaction as the payment of an open invoice or bill: the money account on one side, the
        document's lines on the other (split as it still owes), and the document's payment record, in one transaction."""
        mine = ctx["accounts"][ctx["bank"][t["bank_account_id"]]["account_id"]]
        amount = -q(t["amount"])
        d = doc["row"]
        parts, rest = documents.lines_for(doc, abs(amount))
        lines = [Line(mine["id"], amount, "USD", amount, "cash", cleared="c")]
        for account_id, value, memo in rest:
            financial = (ctx["accounts"].get(account_id) or {}).get("is_financial")
            lines.append(Line(account_id, value, "USD" if financial else None, value if financial else None, role="counter", memo=memo))
        payees = Payees(db, self.actor)
        payee_id = payees.ensure(d["counterparty"], origin)
        ledger = Ledger(db, self.actor)
        entry_id = ledger.post(Entry(t["date"], "payment" if amount < 0 else "deposit", origin, lines, payee_id=payee_id,
                                     memo=f"{d['kind'].capitalize()} {d['number']} paid", number=d["number"][:40],
                                     description=self._description(t), external_id=self._external(db, t)))
        documents.record(db, ledger, doc, entry_id, t["date"], abs(amount), parts)
        return entry_id

    def _payee_suggestion(self, ctx, t):
        """The payee a question offers: the one the wording resolved to, else a suggested name (to create)."""
        res = self._resolution(ctx, t)
        payee_id = res.payee_id or (ctx["payees"].names.get(res.name.lower()) if res.name else None)
        name = ctx["payees"].display.get(payee_id) or res.name or self._payee(t)
        if not payee_id and no_payee(self._description(t) or t.get("name")):
            name = None                                # a bare account movement (a transfer, an ATM): no company to name
        return {"id": payee_id, "name": (name or "")[:120] or None, "how": res.how, "memo": res.memo, "processor": res.processor}

    def _post(self, db, ctx, t, plan, origin, payee=None, memo=None):
        mine = ctx["accounts"][ctx["bank"][t["bank_account_id"]]["account_id"]]
        amount = -q(t["amount"])
        action = plan["action"]
        lines = [Line(mine["id"], amount, "USD", amount, "cash", cleared="c")]
        kind = "payment" if amount < 0 else "deposit"
        if plan.get("splits"):
            sign = 1 if amount < 0 else -1                # a split's amount is in the transaction's direction
            total = Decimal(0)
            for part in plan["splits"]:
                value = q(part["amount"])
                total += value
                counter = sign * value
                if part.get("account_id"):
                    for line in self._to_account(db, ctx, mine, part["account_id"], counter):
                        line.memo = line.memo or part.get("memo")
                        lines.append(line)
                else:
                    category = ctx["accounts"].get(part.get("category_id"))
                    if part.get("by_rule") and category is not None and category["entity_id"] != mine["entity_id"]:
                        # another owner's spending, paid from this account: a distribution (or transfer) to that owner
                        # here, and the spending in that owner's books, in this one entry
                        for line in (*self._between(db, mine["entity_id"], category["entity_id"], counter),
                                     Line(category["id"], counter, role="counter")):
                            line.memo = part.get("memo")
                            lines.append(line)
                        continue
                    if category is None or category["type"] not in ("income", "expense") or category["entity_id"] != mine["entity_id"]:
                        raise ValueError("Each split needs a category of this account's owner, or one of your accounts")
                    lines.append(Line(category["id"], counter, role="counter", memo=part.get("memo")))
            if total != abs(amount):
                raise ValueError(f"The splits add up to {store.text(total)}, not {store.text(abs(amount))}")
        elif action in ("payment", "income", "refund"):
            category = ctx["accounts"].get(plan.get("category_id"))
            if category is None or category["type"] not in ("income", "expense") or category["entity_id"] != mine["entity_id"]:
                raise ValueError("Choose a category of this account's owner")
            lines.append(Line(category["id"], -amount, role="counter"))
        elif action == "my_account":
            kind = "transfer"
            lines += self._to_account(db, ctx, mine, plan.get("account_id"), -amount)
        else:
            raise ValueError(f"'{action}' cannot be posted")
        payee_id, payee, alias_memo = self._payee_of(db, ctx, t, payee or plan.get("payee"), origin)
        if memo is not None:
            memo = memo.strip() or None                   # an answer's empty memo stays empty
        else:                                             # a known payee: the wording is the description, not the memo
            memo = alias_memo if payee_id else self._memo(t)
        entry = Entry(t["date"], kind, origin, lines, payee=payee, payee_id=payee_id, memo=memo,
                      description=self._description(t), external_id=self._external(db, t))
        return Ledger(db, self.actor).post(entry)

    def _suggest(self, db, ctx, t, plan):
        """A suggestion for a question: a rule or history, else an earlier answer for this Plaid category (the
        detailed one: an answer for fuel says nothing about tolls, though both are transportation), else the first of
        the book's categories whose name fits Plaid's category."""
        if plan:
            return {k: v for k, v in plan.items() if k in ("action", "category_id", "account_id", "splits")}
        entity = ctx["accounts"][ctx["bank"][t["bank_account_id"]]["account_id"]]["entity_id"]
        amount = -q(t["amount"])
        detailed = t["category_detailed"] or t["category"] or ""
        hint = ctx["hints"].get(f"{entity}:{detailed}") if detailed else None
        if hint and hint in ctx["accounts"]:
            c = ctx["accounts"][hint]
            return {"action": "income" if c["type"] == "income" else ("payment" if amount < 0 else "refund"), "category_id": hint}
        for prefix, words in HINTS:
            if not detailed.startswith(prefix):
                continue
            want = "income" if prefix.startswith("INCOME") else "expense"
            for c in sorted((c for c in ctx["accounts"].values() if c["entity_id"] == entity and c["type"] == want
                             and c["subtype"] == "category"), key=lambda c: (c["parent_id"] is not None, c["name"])):
                if any(fits(c["name"], w) for w in words):
                    return {"action": "income" if want == "income" else ("payment" if amount < 0 else "refund"), "category_id": c["id"]}
        return None

    def _resuggest(self, db, ctx, t, plan):
        """An open question's suggestion follows what the books know now (a rule, the history, an earlier answer for
        Plaid's category). What a bill, a loan's figures, a split or a model suggested stays."""
        row = db.execute("SELECT payload FROM questions WHERE id = ? AND status = 'open'", (t.get("question_id"),)).fetchone()
        if row is None:
            return
        payload = json.loads(row[0])
        old = payload.get("suggestion") or {}
        if payload.get("document") or payload.get("loan") or old.get("splits") or old.get("source") == "ai":
            return
        new = self._suggest(db, ctx, t, plan)
        if new != payload.get("suggestion"):
            payload["suggestion"] = new
            db.execute("UPDATE questions SET payload = ? WHERE id = ?", (json.dumps(payload), t["question_id"]))

    def _ask(self, db, ctx, t, kind, plan=None, extra=None):
        bank = ctx["bank"][t["bank_account_id"]]
        account = ctx["accounts"][bank["account_id"]]
        amount = -q(t["amount"])
        payee = self._payee(t) or "a transaction"
        summary = f"{account['name']}: {'paid' if amount < 0 else 'received'} ${store.text(abs(amount))} " \
                  f"{'to' if amount < 0 else 'from'} {payee}"
        payload = {
            "tx": {"network": "bank", "tx_hash": t["id"], "note": self._memo(t), "failed": False, "movements": []},
            "display": [{"asset": "USD", "label": "USD", "quantity": store.text(amount), "role": "principal", "counterparty": payee}],
            "options": [o for o in ANSWERS[kind] if o != "document" or (ctx.get("documents") or {}).get(t["id"])],
            "bank": {"institution": bank["institution"], "account": bank["name"], "mask": bank["mask"], "merchant": t.get("merchant_name"),
                     "name": t.get("name"), "category": t["category"], "category_detailed": t["category_detailed"],
                     "date": t["date"], "authorized_date": t.get("authorized_date"), "keys": self._keys(ctx, t),
                     "description": self._description(t), "check_number": self._payload(t).get("check_number"),
                     "can_always": bool(self._keys(ctx, t)), "payee": self._payee_suggestion(ctx, t)},
            "suggestion": self._suggest(db, ctx, t, plan), **(extra or {})}
        offered = (ctx.get("documents") or {}).get(t["id"])
        if offered:                                       # an open bill or invoice of this amount: offered first
            payload["document"] = documents.view(offered)
            payload["suggestion"] = {"action": "document", "document_id": offered["document"]["row"]["id"]}
        row = db.execute("SELECT id FROM questions WHERE origin = 'bank' AND external_id = ?", (t["id"],)).fetchone()
        if row:
            db.execute("UPDATE questions SET kind = ?, status = 'open', summary = ?, payload = ?, answer = NULL, answered_at = NULL WHERE id = ?",
                       (kind, summary, json.dumps(payload), row[0]))
            qid = row[0]
        else:
            qid = new_id("q")
            db.execute("INSERT INTO questions (id, kind, status, account_id, occurred_at, summary, payload, origin, external_id, created_at) "
                       "VALUES (?,?,'open',?,?,?,?,'bank',?,?)", (qid, kind, account["id"], t["date"] + "T12:00:00Z", summary,
                                                                    json.dumps(payload), t["id"], now()))
        self._set(db, t, "question", None, question_id=qid)
        return qid

    # ---- opening balances of new accounts ---------------------------------------------------------------
    def _openings(self, db, ctx):
        """A new account (whole history) asks for its opening balance once its history is complete: Plaid's
        balance less the transactions synced, dated the day before the first one."""
        counts = Counter()
        for b in ctx["bank"].values():
            if not b["account_id"] or b["start"] or b["mode"] != "on" or b["ignored"] or b["balance_current"] is None:
                continue
            if b["product"] == "transactions" and b["update_status"] != "HISTORICAL_UPDATE_COMPLETE":
                continue
            external = "opening:" + b["id"]
            if db.execute("SELECT 1 FROM questions WHERE origin = 'bank' AND external_id = ?", (external,)).fetchone():
                continue
            if db.execute("SELECT 1 FROM lines l JOIN entries e ON e.id = l.entry_id WHERE l.account_id = ? AND e.status = 'posted' "
                          "AND e.kind = 'opening'", (b["account_id"],)).fetchone():
                continue
            rows = db.execute("SELECT date, amount FROM bank_transactions WHERE bank_account_id = ? AND pending = 0 AND status != 'removed'",
                              (b["id"],)).fetchall()
            target = q(b["balance_current"]) * (-1 if b["type"] in ("credit", "loan") else 1)
            moved = sum((-q(r["amount"]) for r in rows), Decimal(0))
            first = min((r["date"] for r in rows), default=None)
            on = (day(first) - timedelta(days=1)).isoformat() if first else (b["balance_at"] or ctx["today"].isoformat())[:10]
            account = ctx["accounts"][b["account_id"]]
            opening = target - moved
            payload = {"tx": {"network": "bank", "tx_hash": external, "note": None, "failed": False, "movements": []},
                       "display": [{"asset": "USD", "label": "USD", "quantity": store.text(opening), "role": "principal", "counterparty": None}],
                       "options": list(ANSWERS["bank_opening"]),
                       "bank": {"institution": b["institution"], "account": b["name"], "mask": b["mask"], "date": on},
                       "opening": {"amount": store.text(opening), "day": on, "balance": store.text(target),
                                   "synced": store.text(moved), "transactions": len(rows), "balance_at": b["balance_at"]}}
            db.execute("INSERT INTO questions (id, kind, status, account_id, occurred_at, summary, payload, origin, external_id, created_at) "
                       "VALUES (?, 'bank_opening', 'open', ?, ?, ?, ?, 'bank', ?, ?)",
                       (new_id("q"), account["id"], on + "T00:00:00Z",
                        f"{account['name']}: opening balance ${store.text(opening)} on {on}", json.dumps(payload), external, now()))
            counts["opening_question"] += 1
        return counts

    # ---- answers -------------------------------------------------------------------------------------
    def answer(self, question_id, answer, actor="owner"):
        db = self._open()
        try:
            row = db.execute("SELECT * FROM questions WHERE id = ? AND origin = 'bank'", (question_id,)).fetchone()
            if row is None:
                raise KeyError(question_id)
            if row["status"] != "open":
                raise ValueError("This question is already answered")
            action = answer.get("action")
            if action not in ANSWERS.get(row["kind"], ()):
                raise ValueError(f"'{action}' does not answer this question")
            self.actor = actor
            ctx = self._context(db)
            payload = json.loads(row["payload"])
            entry_id = None
            if row["kind"] == "bank_opening":
                entry_id = self._answer_opening(db, ctx, row, payload, answer) if action == "opening" else None
            elif row["kind"] == "bank_balance":
                entry_id = self._answer_balance(db, ctx, row, payload, answer) if action == "adjust" else None
            elif row["kind"] == "investment_security":
                answer = {**answer, "asset_id": self._answer_security(db, row, payload, answer)}
            elif row["kind"] == "investment_opening":
                entry_id = self._answer_investment_opening(db, ctx, row, payload) if action == "opening" else None
            else:
                t = db.execute("SELECT * FROM bank_transactions WHERE id = ?", (row["external_id"],)).fetchone()
                if t is None:
                    raise KeyError(question_id)
                t = dict(t)
                if action == "ignore":
                    self._set(db, t, "ignored", "the owner chose to ignore it")
                elif action == "document":                # pays an open bill or invoice: split by its lines
                    mine = ctx["accounts"][ctx["bank"][t["bank_account_id"]]["account_id"]]
                    amount = -q(t["amount"])
                    doc = next((d for d in documents._open(db, mine["entity_id"], "bill" if amount < 0 else "invoice")
                                if d["row"]["id"] == answer.get("document_id")), None)
                    if doc is None or doc["balance"] != abs(amount):
                        raise ValueError("Choose an open bill or invoice that still owes exactly this amount")
                    entry_id = self._post_document(db, ctx, t, doc, "question:" + question_id)
                    self._set(db, t, "posted", f"pays {doc['row']['kind']} {doc['row']['number']}", entry_id=entry_id)
                elif action == "match":                   # already in the books: that entry is this transaction
                    if answer.get("entry_id") not in {m["entry_id"] for m in self.matches(db, t["id"])}:
                        raise ValueError("Choose one of the entries offered")
                    entry_id = answer["entry_id"]
                    self._set(db, t, "covered", "already in the books (matched by the owner)", entry_id=entry_id)
                elif action == "my_account" and answer.get("account_id") in ctx["linked"] and not answer.get("splits") \
                        and (other := self._side_on(db, ctx, t, answer["account_id"])) is not None:
                    entry_id = self._pair_answered(db, ctx, t, other)
                    self._learn(db, ctx, t, answer)
                else:
                    answer = self._prepare(db, ctx, t, answer)
                    ctx = self._context(db)
                    ai = payload.get("ai") or {}
                    if ai.get("alias") and " ".join((answer.get("payee") or "").split()).lower() == (ai.get("payee_name") or "").lower():
                        ctx["alias_hint"] = {t["id"]: ("text", ai["alias"])}     # the suggested payee kept: its alias too
                    entry_id = self._post(db, ctx, t, answer, origin="question:" + question_id, payee=answer.get("payee"), memo=answer.get("memo"))
                    self._set(db, t, "posted", action, entry_id=entry_id)
                    self._learn(db, ctx, t, answer)
            status = "dismissed" if action == "ignore" else "answered"
            db.execute("UPDATE questions SET status = ?, answer = ?, entry_id = ?, answered_at = ? WHERE id = ?",
                       (status, json.dumps(answer), entry_id, now(), question_id))
            if action != "ignore":
                record_outcome(db, question_id, payload, answer)
            Ledger(db, actor).log("answer", question_id, answer)
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
        settled = self.classify() if answer.get("always") or row["kind"] == "investment_security" else {}
        return {"id": question_id, "status": status, "entry_id": entry_id, "settled": settled.get("posted", 0)}

    def matches(self, db, external_id):
        """Entries already in the books a bank question's transaction may be: on its account, moving the same amount
        there within 45 days, not already matched to another transaction — closest first (at most 10)."""
        t = db.execute("SELECT t.*, b.account_id FROM bank_transactions t JOIN bank_accounts b ON b.id = t.bank_account_id WHERE t.id = ?",
                       (external_id,)).fetchone()
        if t is None or not t["account_id"]:
            return []
        amount, when = -q(t["amount"]), day(t["date"])
        claimed = {r[0] for r in db.execute("SELECT entry_id FROM bank_transactions WHERE entry_id IS NOT NULL AND id != ?", (t["id"],))}
        totals = defaultdict(Decimal)
        info = {}
        for r in db.execute("SELECT e.id, e.occurred_on, e.payee, e.memo, l.amount FROM lines l JOIN entries e ON e.id = l.entry_id "
                            "WHERE l.account_id = ? AND e.status = 'posted' AND e.kind != 'opening' AND e.occurred_on BETWEEN ? AND ? "
                            "AND (l.asset_id = 'USD' OR l.asset_id IS NULL)",
                            (t["account_id"], (when - timedelta(days=CANDIDATE_DAYS)).isoformat(), (when + timedelta(days=CANDIDATE_DAYS)).isoformat())):
            totals[r["id"]] += q(r["amount"])
            info[r["id"]] = r
        found = [{"entry_id": i, "date": info[i]["occurred_on"], "payee": info[i]["payee"], "memo": info[i]["memo"], "amount": store.text(v)}
                 for i, v in totals.items() if v == amount and i not in claimed]
        found.sort(key=lambda m: (abs((day(m["date"]) - when).days), m["date"]))
        return found[:10]

    def _prepare(self, db, ctx, t, answer):
        answer = dict(answer)
        entity = ctx["accounts"][ctx["bank"][t["bank_account_id"]]["account_id"]]["entity_id"]
        if answer["action"] in ("payment", "income", "refund") and not answer.get("category_id") and not answer.get("splits"):
            name = " ".join((answer.get("new_category") or "").split())
            if not name:
                raise ValueError("Choose or name a category")
            type_ = "income" if answer["action"] == "income" else "expense"
            found = db.execute("SELECT id FROM accounts WHERE entity_id = ? AND type = ? AND subtype = 'category' AND name = ? AND parent_id IS NULL",
                               (entity, type_, name)).fetchone()
            answer["category_id"] = found[0] if found else self._account(db, entity, type_, "category", name)
        if answer["action"] == "my_account" and not answer.get("account_id") and not answer.get("splits"):
            raise ValueError("Choose the account")
        if answer.get("splits"):
            if answer["action"] not in ("payment", "income", "refund", "split"):
                raise ValueError("Splits go with a payment, income or refund")
            parts = []
            for part in answer["splits"]:
                part = dict(part)
                if not part.get("category_id") and not part.get("account_id"):
                    name = " ".join((part.get("new_category") or "").split())
                    if not name:
                        raise ValueError("Each split needs a category or an account")
                    type_ = "income" if answer["action"] == "income" else "expense"
                    found = db.execute("SELECT id FROM accounts WHERE entity_id = ? AND type = ? AND subtype = 'category' AND name = ? "
                                       "AND parent_id IS NULL", (entity, type_, name)).fetchone()
                    part["category_id"] = found[0] if found else self._account(db, entity, type_, "category", name)
                parts.append(part)
            answer["splits"], answer["always"] = parts, False   # a split is this transaction's, never a rule
        return answer

    def _learn(self, db, ctx, t, answer):
        """An "always" answer becomes a payee rule; a category answer is remembered for Plaid's category (the detailed
        one, not the group it belongs to)."""
        entity = ctx["accounts"][ctx["bank"][t["bank_account_id"]]["account_id"]]["entity_id"]
        key = t["category_detailed"] or t["category"]
        if answer.get("category_id") and not answer.get("splits") and key:
            hints = {**ctx["hints"], f"{entity}:{key}": answer["category_id"]}
            db.execute("INSERT INTO settings VALUES ('bank_category_hints', ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                       (json.dumps(hints),))
        if answer.get("always"):
            keys = self._keys(ctx, t)
            if not keys:
                return
            params = {"key": keys[0], "action": answer["action"], "entity_id": entity,
                      **{k: answer[k] for k in ("category_id", "account_id", "payee") if answer.get(k)}}
            db.execute("INSERT INTO rules (id, scope, kind, params, description, effective_from, created_at) VALUES (?, 'global', 'bank_payee', ?, ?, ?, ?)",
                       (new_id("rule"), json.dumps(params), f"Always: {answer['action']} for {self._payee(t)}", date.today().isoformat(), now()))

    def _answer_opening(self, db, ctx, row, payload, answer):
        b = next(b for b in ctx["bank"].values() if "opening:" + b["id"] == row["external_id"])
        account = ctx["accounts"][b["account_id"]]
        amount = q(answer.get("amount") or payload["opening"]["amount"])
        on = payload["opening"]["day"]
        equity = self._account(db, account["entity_id"], "equity", "opening_balance", "Opening balance")
        entry = Entry(on, "opening", "question:" + row["id"], [Line(account["id"], amount, "USD", amount, "cash"), Line(equity, -amount, role="counter")],
                      memo=f"Opening balance: Plaid's balance {payload['opening']['balance']} less {payload['opening']['transactions']} synced transactions",
                      external_id="opening:" + b["id"])
        return Ledger(db, self.actor).post(entry)

    def _answer_balance(self, db, ctx, row, payload, answer):
        """Bring a loan to the lender's balance: the difference against a category the owner names (the lender's
        figures say what is owed; the books' past payments put too much or too little on principal)."""
        account = ctx["accounts"][row["account_id"]]
        category_id = answer.get("category_id")
        if not category_id:
            name = " ".join((answer.get("new_category") or "").split())
            if not name:
                raise ValueError("Choose or name a category for the difference")
            category_id = self._account(db, account["entity_id"], "expense", "category", name)
            ctx = self._context(db)
        category = ctx["accounts"].get(category_id)
        if category is None or category["type"] not in ("income", "expense") or category["entity_id"] != account["entity_id"]:
            raise ValueError("Choose a category of this loan's owner")
        difference = q(payload["balance"]["difference"])
        b = payload["bank"]
        entry = Entry(payload["balance"]["day"], "adjustment", "question:" + row["id"],
                      [Line(account["id"], difference, "USD", difference, "cash"), Line(category_id, -difference, role="counter", memo=answer.get("memo"))],
                      payee=b.get("institution"),
                      memo=f"Brought to the lender's balance: {b.get('institution') or 'the lender'} {payload['balance']['lender']}, "
                           f"the books {payload['balance']['books']}", external_id=row["external_id"])
        return Ledger(db, self.actor).post(entry)

    # ---- status ----------------------------------------------------------------------------------------
    def status(self, db=None, item_id=None, book=None):
        """Connected institutions and their accounts. ``book``: only accounts of that book's owners, and — for an
        institution connected from that book — its accounts not mapped yet or ignored, unless the same account (same
        institution, type and last digits) is mapped to another book's account through another connection (one sign-in
        connected from two books); an institution with nothing for the book is left out."""
        own = db is None
        db = db or self._open()
        try:
            keys = self.keys()
            owners = ({r[0] for r in db.execute("SELECT entity_id FROM book_entities WHERE book_id = ?", (book,))} or {book}) if book else None
            entity_of = dict(db.execute("SELECT id, entity_id FROM accounts WHERE is_financial = 1"))
            items = [dict(r) for r in db.execute("SELECT id, institution, environment, status, error, update_status, last_sync_at, bank_updated_at, "
                                                 "bank_failed_at, created_at, product, book_id "
                                                 "FROM bank_items WHERE status != 'removed' AND (? IS NULL OR id = ?) ORDER BY institution",
                                                 (item_id, item_id))]
            names = {r["id"]: dict(r) for r in db.execute(
                "SELECT a.id, a.name, a.subtype, e.name AS entity FROM accounts a JOIN entities e ON e.id = a.entity_id WHERE a.is_financial = 1")}
            counts = defaultdict(Counter)
            for table in ("bank_transactions", "bank_trades"):
                for b, status, n in db.execute(f"SELECT bank_account_id, status, count(*) FROM {table} GROUP BY 1, 2"):
                    counts[b][status] += n
            newest = {}                    # the latest transaction date the institution has sent for each account
            for table in ("bank_transactions", "bank_trades"):
                for b, day in db.execute(f"SELECT bank_account_id, max(date) FROM {table} WHERE status != 'removed' GROUP BY 1"):
                    newest[b] = max(day, newest.get(b, day))
            pending = defaultdict(Decimal)
            for b, amount in db.execute("SELECT bank_account_id, amount FROM bank_transactions WHERE pending = 1 AND status = 'pending'"):
                pending[b] -= q(amount)
            elsewhere = {}                 # (institution, type, mask) → owner of the ledger account it is mapped to
            for institution, kind, mask, account_id in db.execute(
                    "SELECT i.institution, b.type, b.mask, b.account_id FROM bank_accounts b JOIN bank_items i ON i.id = b.item_id "
                    "WHERE i.status != 'removed' AND b.account_id IS NOT NULL AND b.mask IS NOT NULL"):
                elsewhere[(institution, kind, mask)] = entity_of.get(account_id)
            for item in items:
                item["accounts"] = []
                for b in db.execute("SELECT * FROM bank_accounts WHERE item_id = ? ORDER BY type, name", (item["id"],)):
                    b = dict(b)
                    ledger = None
                    if b["account_id"]:
                        ledger = sum((q(r[0]) for r in db.execute(
                            "SELECT l.amount FROM lines l JOIN entries e ON e.id = l.entry_id WHERE l.account_id = ? AND e.status = 'posted' "
                            "AND (l.asset_id = 'USD' OR l.asset_id IS NULL)", (b["account_id"],))), Decimal(0))
                    expected = None if b["balance_current"] is None else q(b["balance_current"]) * (-1 if b["type"] in ("credit", "loan") else 1)
                    loan = db.execute("SELECT kind, details FROM bank_loans WHERE bank_account_id = ?", (b["id"],)).fetchone()
                    if loan:
                        d = json.loads(loan["details"])
                        b["loan"] = {"kind": loan["kind"], "rate": rate(d), "escrow_balance": d.get("escrow_balance"),
                                     "next_payment_due": d.get("next_payment_due_date"),
                                     "next_payment": d.get("next_monthly_payment") or d.get("minimum_payment_amount"),
                                     "last_payment_date": d.get("last_payment_date"), "last_payment": d.get("last_payment_amount"),
                                     "ytd_interest": d.get("ytd_interest_paid"), "ytd_principal": d.get("ytd_principal_paid"),
                                     "maturity": d.get("maturity_date") or d.get("expected_payoff_date"),
                                     "past_due": d.get("past_due_amount") or None}
                    if item["product"] == "investments":   # the books valued at the broker's prices, against the broker's total
                        b["holdings"] = self._positions(db, b)
                        if ledger is not None:
                            ledger += sum((q(p["books_quantity"]) * q(p["price"]) for p in b["holdings"]["positions"]
                                           if p["books_quantity"] is not None and p["price"] is not None), Decimal(0))
                            ledger = ledger.quantize(Decimal("0.01"))
                    if owners is not None and (entity_of.get(b["account_id"]) not in owners if b["account_id"]
                                               else (item["book_id"] or book) != book
                                               or (item["institution"], b["type"], b["mask"]) in elsewhere
                                               and elsewhere[(item["institution"], b["type"], b["mask"])] not in owners):
                        item["elsewhere"] = item.get("elsewhere", 0) + 1     # an account of another book
                        continue
                    b["card_numbers"] = [dict(r) for r in db.execute(
                        "SELECT last4, note, added_by, created_at FROM bank_card_numbers WHERE bank_account_id = ? ORDER BY created_at", (b["id"],))]
                    b.update(ledger_account=names.get(b["account_id"]), ledger_balance=None if ledger is None else store.text(ledger),
                             institution_balance=None if expected is None else store.text(expected),
                             difference=None if ledger is None or expected is None else store.text(expected - ledger),
                             pending=store.text(pending.get(b["id"], Decimal(0))), counts=dict(counts.get(b["id"], {})),
                             newest=newest.get(b["id"]),
                             suggestion=None if b["account_id"] else self._suggest_account(db, b, names))
                    item["accounts"].append(b)
            if owners is not None:
                items = [i for i in items if i["accounts"]]
            return {"configured": bool(keys), "environment": (keys or {}).get("environment"), "items": items}
        finally:
            if own:
                db.close()

    def _suggest_account(self, db, b, names):
        """The open ledger account that best fits a connected one: the same kind, a name sharing words."""
        want = {"credit": "credit_card", "loan": "loan", "investment": "investment"}.get(b["type"], "bank")
        if want == "investment" and "crypto" in (b["subtype"] or "").lower():
            want = "crypto_exchange"
        mapped = {r[0] for r in db.execute("SELECT account_id FROM bank_accounts WHERE account_id IS NOT NULL")}
        words = set(norm(" ".join(filter(None, (b["name"], b["official_name"])))).split()) - ({"loan", "loans"} if want == "loan" else set())
        best = None
        for r in db.execute("SELECT id, name, secured_by FROM accounts WHERE is_financial = 1 AND subtype = ? AND closed_on IS NULL", (want,)):
            if r["id"] in mapped:
                continue
            score = len(words & set(norm(r["name"]).split())) + (b["subtype"] == "mortgage" and r["secured_by"] is not None)
            if score and (best is None or score > best[0]):
                best = (score, r["id"])
        return best and best[1]

    # ---- match rules -------------------------------------------------------------------------------------
    def owners(self, db, book):
        """The owners (entities) of a book."""
        return [r[0] for r in db.execute("SELECT entity_id FROM book_entities WHERE book_id = ?", (book,))] or [book]

    def rules(self, book=None):
        """The classification rules of a book (its owners' rules, and the rules that hold for every book), with names
        for what they point at, and what the books' history teaches (payees filed the same way at least twice)."""
        db = self._open()
        try:
            ctx = self._context(db)
            owners = self.owners(db, book) if book else ctx["entities"]
            name = lambda i: (ctx["accounts"].get(i) or {}).get("name")
            full = {}
            for i, a in ctx["accounts"].items():
                parent = ctx["accounts"].get(a["parent_id"]) if a["parent_id"] else None
                full[i] = f"{parent['name']}:{a['name']}" if parent else a["name"]
            out, accounts = [], []
            for r in db.execute("SELECT * FROM rules ORDER BY created_at DESC"):
                p = json.loads(r["params"])
                owner = r["scope"][7:] if r["scope"].startswith("entity:") else p.get("entity_id")
                if r["kind"] == "bank_account":
                    owner = (ctx["accounts"].get(p["account_id"]) or {}).get("entity_id")
                if owner is not None and owner not in owners:
                    continue                                   # another book's rule
                if r["kind"] == "bank_account":
                    account = ctx["accounts"].get(p["account_id"]) or {}
                    accounts.append({"id": r["id"], "account_id": p["account_id"], "account": account.get("name"),
                                     "entity_id": account.get("entity_id"), "category_id": p["category_id"],
                                     "category": full.get(p["category_id"]), "mode": p.get("mode", "auto"), "since": r["effective_from"]})
                    continue
                item = {"id": r["id"], "kind": r["kind"], "description": r["description"], "since": r["effective_from"],
                        "created_at": r["created_at"], "removable": r["kind"] in ("bank_payee", "counterparty", "token"), "active": True,
                        "all_books": owner is None}
                if r["kind"] == "bank_payee":
                    key = p["key"]
                    match = ("Plaid merchant " + key[9:]) if key.startswith("merchant:") else \
                        f"Payee {ctx['payees'].display.get(key[6:], '(merged or removed)')}" if key.startswith("payee:") else f"Description “{key[5:]}”"
                    if covered(p):
                        match += f", {covered(p)}"
                    item.update(feed="bank", match=match, below=p.get("below"),
                                action=p["action"], target=full.get(p.get("category_id")) or name(p.get("account_id")), payee=p.get("payee"),
                                active=not generic(key))
                    if p.get("parts"):
                        whole = sum(q(x["weight"]) for x in p["parts"])
                        entity = lambda i: (ctx["accounts"].get(i) or {}).get("entity_id")
                        item.update(action="split", target=" · ".join(
                            f"{full.get(x['category_id'], '(removed category)')}"
                            + (f" ({ctx['accounts'][x['category_id']]['entity']})" if entity(x["category_id"]) not in (None, p["entity_id"]) else "")
                            + f" {q(x['weight']) * 100 / whole:.1f}%" for x in p["parts"]))
                    if generic(key):
                        item["why_inactive"] = "only generic bank wording — it would catch unrelated transactions"
                elif r["kind"] == "counterparty":
                    item.update(feed="crypto", match=f"{p.get('direction') == 'out' and 'To' or 'From'} {p.get('address')} ({p.get('family')})",
                                action=p.get("action"), target=full.get(p.get("category_id")) or name(p.get("account_id")), payee=p.get("payee"))
                elif r["kind"] == "token":
                    item.update(feed="crypto", match=f"Token {p.get('token')}", action="spam" if p.get("spam") else "keep",
                                target=p.get("asset_id"))
                else:
                    item.update(feed="books", match=None, action=r["kind"], target=None)
                out.append(item)
            learned = []
            for owner, key in {(o, k) for o in owners for k in set(ctx["history"].get(o) or {}) | set(ctx["learned_edits"].get(o) or {})}:
                edits, learn = ctx["learned_edits"].get(owner) or {}, ctx["learn"].get(owner, True)
                counts = (ctx["history"].get(owner) or {}).get(key) or Counter()
                total = sum(counts.values())
                (target, n), = counts.most_common(1) or [((None, None, None), 0)]
                edit = edits.get(key) or {}
                if n < 2 and not edit:
                    continue
                computed = bool(learn and n >= 2 and n / total >= 0.8)
                if edit.get("target"):
                    target = (edit["target"][0], edit["target"][1], target[2] if target[0] == "account" else None)
                account = ctx["accounts"].get(target[1]) or {}
                learned.append({"payee": key, "times": n, "of": total, "kind": target[0], "target": full.get(target[1]) or name(target[1]),
                                "target_id": target[1], "entity_id": owner,
                                "seen_on": name(target[2]) if target[0] == "account" else None,
                                "mode": edit.get("mode") or ("auto" if computed else "suggest"),
                                "automatic": {"auto": True, "suggest": False, "off": False}.get(edit.get("mode"), computed),
                                "removed": edit.get("mode") == "off", "edited": bool(edit)})
            learned.sort(key=lambda x: (-x["times"], x["payee"]))
            accounts.sort(key=lambda x: (x["account"] or "").lower())
            review = {ctx["review_above"].get(o) for o in owners}
            return {"book": book, "rules": out, "account_rules": accounts, "learned": learned,
                    "learn_from_history": all(ctx["learn"].get(o, True) for o in owners),
                    "review_above": None if review == {None} or len(review) != 1 else store.text(review.pop()),
                    "owner_equity": self._owner_equity(db, owners)}
        finally:
            db.close()

    def _owner_equity(self, db, owners):
        """For each company among ``owners``: the equity accounts its owners' money in (contributions) and out
        (distributions) is filed on — the one chosen, else the only one FinSoft would use (None: it keeps its own
        "Owner contributions — <owner>"), and the accounts that can be chosen."""
        out = []
        for entity_id, name, kind in db.execute("SELECT id, name, kind FROM entities ORDER BY name"):
            if entity_id not in owners or kind not in store.COMPANY_KINDS:
                continue
            choices, chosen = store.owner_equity_choices(db, entity_id), store.owner_equity_chosen(db, entity_id)
            item = {"entity_id": entity_id, "entity": name}
            for subtype, accounts in choices.items():
                used = chosen.get(subtype) or (accounts[0][0] if len(accounts) == 1 else None)
                item[subtype] = {"chosen": chosen.get(subtype), "account_id": used, "account": dict(accounts).get(used),
                                 "choices": [{"id": i, "name": n} for i, n in accounts]}
            out.append(item)
        return out

    def set_owner_equity(self, entity_id, subtype, account_id=None, actor="owner"):
        """Choose the equity account a company files its owners' money on: ``subtype`` contributions (money in) or
        distributions (money out); None lets FinSoft decide again. Bank and crypto feeds use it from then on; what is
        already in the books stays. Logged."""
        if subtype not in store.OWNER_EQUITY_NAMES:
            raise ValueError("Choose contributions or distributions")
        db = self._open()
        try:
            company = db.execute("SELECT kind FROM entities WHERE id = ?", (entity_id,)).fetchone()
            if company is None:
                raise KeyError(entity_id)
            if company[0] not in store.COMPANY_KINDS:
                raise ValueError("Only a company files its owners' money on its own equity accounts")
            if account_id is not None and account_id not in dict(store.owner_equity_choices(db, entity_id)[subtype]):
                raise ValueError(f"Choose one of the company's open {subtype} accounts")
            with db:
                every = setting(db, store.OWNER_EQUITY_SETTING) or {}
                mine = {k: v for k, v in (every.get(entity_id) or {}).items() if k != subtype}
                if account_id is not None:
                    mine[subtype] = account_id
                every = {**{k: v for k, v in every.items() if k != entity_id}, **({entity_id: mine} if mine else {})}
                db.execute("INSERT INTO settings VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                           (store.OWNER_EQUITY_SETTING, json.dumps(every, sort_keys=True)))
                Ledger(db, actor).log("setting", store.OWNER_EQUITY_SETTING, {"owner": entity_id, subtype: account_id})
            return {"entity_id": entity_id, subtype: account_id}
        finally:
            db.close()

    def remove_rule(self, rule_id, actor="owner"):
        db = self._open()
        try:
            row = db.execute("SELECT * FROM rules WHERE id = ?", (rule_id,)).fetchone()
            if row is None:
                raise KeyError(rule_id)
            if row["kind"] not in ("bank_payee", "bank_account", "counterparty", "token"):
                raise ValueError("Rules of the books' setup are changed with the books, not here")
            with db:
                db.execute("DELETE FROM rules WHERE id = ?", (rule_id,))
                Ledger(db, actor).log("rule_remove", rule_id, {"kind": row["kind"], "params": json.loads(row["params"]),
                                                               "description": row["description"]})
            return {"id": rule_id, "removed": True}
        finally:
            db.close()

    def set_payee_rule(self, key, category_id, payee=None, below=None, actor="owner"):
        """File a payee's charges and refunds (``key``: ``merchant:<Plaid merchant id>`` or ``name:<payee words>``) to
        one category, for the category's owner only; with ``below``, only amounts under it (larger ones are asked).
        Setting it again for the same payee and owner replaces it. Logged."""
        kind, _, value = (key or "").partition(":")
        if kind == "name":
            value = norm(value)
        if kind not in ("merchant", "name") or not value or generic(f"{kind}:{value}"):
            raise ValueError("Name the payee by its Plaid merchant id or its words (not generic bank wording)")
        key = f"{kind}:{value}"
        if below is not None and q(below) <= 0:
            raise ValueError("The amount limit must be above zero")
        db = self._open()
        try:
            category = db.execute("SELECT id, name, entity_id, type, is_financial FROM accounts WHERE id = ?", (category_id,)).fetchone()
            if category is None:
                raise KeyError(category_id)
            if category["is_financial"] or category["type"] not in ("income", "expense"):
                raise ValueError("Choose a spending or income category")
            params = {"key": key, "action": "income" if category["type"] == "income" else "payment", "entity_id": category["entity_id"],
                      "category_id": category_id, **({"payee": payee} if payee else {}),
                      **({"below": store.text(q(below))} if below is not None else {})}
            label = f"Always: {params['action']} for {payee or value} to {category['name']}" + (
                f" under ${q(below):,.2f}" if below is not None else "")
            with db:
                old = db.execute("SELECT id FROM rules WHERE kind = 'bank_payee' AND json_extract(params, '$.key') = ? "
                                 "AND json_extract(params, '$.entity_id') = ?", (key, category["entity_id"])).fetchone()
                rule_id = old["id"] if old else new_id("rule")
                if old:
                    db.execute("UPDATE rules SET params = ?, description = ? WHERE id = ?", (json.dumps(params), label, rule_id))
                else:
                    db.execute("INSERT INTO rules (id, scope, kind, params, description, effective_from, created_at) "
                               "VALUES (?, 'global', 'bank_payee', ?, ?, ?, ?)", (rule_id, json.dumps(params), label, date.today().isoformat(), now()))
                Ledger(db, actor).log("rule_set", rule_id, {"kind": "bank_payee", "params": params})
            return {"id": rule_id, **params}
        finally:
            db.close()

    def set_split_rule(self, payee_id, entity_id, parts, at_least=None, below=None, actor="owner", books=None, example=None,
                       dry_run=False):
        """Share out every charge of a payee on ``entity_id``'s accounts between categories, by weight (``parts``:
        [{category_id, weight, memo}] — the amounts of a typical bill will do). A part may be a category of another owner
        the payer is not a separate company of (a company paying its owner's costs): it posts as a distribution or transfer to
        that owner, and as the spending in that owner's books, in the same entry. Only charges from ``at_least`` up to
        ``below`` are shared out; others, and refunds, are asked. With ``below`` the rule is not subject to the book's
        "always ask above" amount. It replaces the owner's other rules for the payee. ``books``: the only books it may
        touch. ``example``: an amount to show the split of. Logged."""
        db = self._open()
        try:
            allowed = {o for b in books for o in self.owners(db, b)} if books is not None else None
            payee = db.execute("SELECT name FROM payees WHERE id = ?", (payee_id,)).fetchone()
            payer = db.execute("SELECT id, name, kind FROM entities WHERE id = ?", (entity_id,)).fetchone()
            if payee is None or payer is None or allowed is not None and entity_id not in allowed:
                raise KeyError(payee_id if payee is None else entity_id)
            if len(parts) < 2:
                raise ValueError("A split needs at least two parts")
            low, high = (None if v is None else _positive(v, "An amount limit") for v in (at_least, below))
            if low is not None and high is not None and low >= high:
                raise ValueError("The lower limit must be under the upper one")
            clean, names = [], []
            for part in parts:
                c = db.execute("SELECT a.id, a.name, a.type, a.is_financial, a.entity_id, e.name AS entity, e.kind FROM accounts a "
                               "JOIN entities e ON e.id = a.entity_id WHERE a.id = ?", (part.get("category_id"),)).fetchone()
                if c is None or allowed is not None and c["entity_id"] not in allowed:
                    raise KeyError(part.get("category_id"))
                if c["is_financial"] or c["type"] != "expense":
                    raise ValueError(f"{c['name']} is not a spending category")
                if store.separate_books(payer["kind"], payer["id"], c["kind"], c["entity_id"]):
                    raise ValueError("Two companies keep separate books: a charge of one is not shared with the other")
                memo = " ".join((part.get("memo") or "").split())
                clean.append({"category_id": c["id"], "weight": store.text(_positive(part.get("weight"), "A part's weight")),
                              **({"memo": memo} if memo else {})})
                names.append((c["name"], c["entity"]))
            params = {"key": "payee:" + payee_id, "action": "payment", "entity_id": entity_id, "parts": clean,
                      **({"at_least": store.text(low)} if low is not None else {}), **({"below": store.text(high)} if high is not None else {})}
            out = {"payee": payee["name"], **params}
            if example is not None:
                out["example"] = [{"category": name, "owner": owner, "amount": x["amount"]} for (name, owner), x in
                                  zip(names, shares(clean, _positive(example, "The example amount"), zeros=True))]
            old = db.execute("SELECT id, params FROM rules WHERE kind = 'bank_payee' AND json_extract(params, '$.key') = ? "
                             "AND json_extract(params, '$.entity_id') = ? ORDER BY effective_from, created_at",
                             (params["key"], entity_id)).fetchall()
            out["replaces"] = [json.loads(r["params"]) for r in old]
            if dry_run:
                return {"status": "preview", **out}
            label = f"Split: {payee['name']} between " + ", ".join(name for name, _ in names)
            rule_id = new_id("rule")
            with db:
                db.executemany("DELETE FROM rules WHERE id = ?", [(r["id"],) for r in old])
                db.execute("INSERT INTO rules (id, scope, kind, params, description, effective_from, created_at) "
                           "VALUES (?, 'global', 'bank_payee', ?, ?, ?, ?)", (rule_id, json.dumps(params), label, date.today().isoformat(), now()))
                Ledger(db, actor).log("rule_set", rule_id, {"kind": "bank_payee", "params": params,
                                                            "replaces": [{"id": r["id"], "params": json.loads(r["params"])} for r in old]})
            return {"status": "set", "id": rule_id, **out}
        finally:
            db.close()

    def set_account_rule(self, account_id, category_id, mode="auto", actor="owner"):
        """File everything on an account (charges and refunds, not transfers) to one category of its owner, ahead of
        every other rule: automatically, or as the suggestion on a question. One rule per account; setting it again
        replaces it. Logged."""
        if mode not in ("auto", "suggest"):
            raise ValueError("Choose automatic or suggestion")
        db = self._open()
        try:
            account = db.execute("SELECT id, name, entity_id, is_financial FROM accounts WHERE id = ?", (account_id,)).fetchone()
            category = db.execute("SELECT id, name, entity_id, type, is_financial FROM accounts WHERE id = ?", (category_id,)).fetchone()
            if account is None or category is None:
                raise KeyError(account_id if account is None else category_id)
            if not account["is_financial"]:
                raise ValueError("Choose one of your accounts")
            if category["is_financial"] or category["type"] not in ("income", "expense"):
                raise ValueError("Choose a spending or income category")
            if category["entity_id"] != account["entity_id"]:
                raise ValueError("Choose a category of the account's owner")
            with db:
                old = db.execute("SELECT id, params FROM rules WHERE kind = 'bank_account' AND json_extract(params, '$.account_id') = ?",
                                 (account_id,)).fetchone()
                params = {"account_id": account_id, "category_id": category_id, "mode": mode}
                if old:
                    db.execute("UPDATE rules SET params = ?, description = ? WHERE id = ?",
                               (json.dumps(params), f"Everything on {account['name']} to {category['name']}", old["id"]))
                    rule_id = old["id"]
                else:
                    rule_id = new_id("rule")
                    db.execute("INSERT INTO rules (id, scope, kind, params, description, effective_from, created_at) "
                               "VALUES (?, 'global', 'bank_account', ?, ?, ?, ?)",
                               (rule_id, json.dumps(params), f"Everything on {account['name']} to {category['name']}",
                                date.today().isoformat(), now()))
                Ledger(db, actor).log("rule_set", rule_id, {"kind": "bank_account", "from": json.loads(old["params"]) if old else None,
                                                            "to": params})
            return {"id": rule_id, **params}
        finally:
            db.close()

    def set_review_above(self, amount, actor="owner", book=None):
        """The exception: a charge above ``amount`` (US dollars) in a book is always asked, even when a rule would file
        it. None turns it off. Logged."""
        value = None
        if amount not in (None, ""):
            try:
                value = Decimal(str(amount).replace(",", "").replace("$", "").strip())
            except Exception:
                raise ValueError("Enter an amount in dollars") from None
            if not value.is_finite() or value <= 0:
                raise ValueError("Enter an amount above zero")
        db = self._open()
        try:
            with db:
                owners = self.owners(db, book) if book else [r[0] for r in db.execute("SELECT id FROM entities")]
                current = per_owner(setting(db, "bank_review_above"), [r[0] for r in db.execute("SELECT id FROM entities")])
                current.update({o: None if value is None else store.text(value) for o in owners})
                db.execute("INSERT INTO settings VALUES ('bank_review_above', ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                           (json.dumps(current, sort_keys=True),))
                Ledger(db, actor).log("setting", "bank_review_above", {"owners": owners, "value": None if value is None else store.text(value)})
            return {"review_above": None if value is None else store.text(value)}
        finally:
            db.close()

    def edit_learned(self, payee, mode=None, target_id=None, reset=False, actor="owner", entity_id=None):
        """The owner's edit of one payee learned from the books (Rules page): ``mode`` auto (filed without asking),
        suggest (asked, with the suggestion) or off (removed: never suggested); ``target_id`` a category or account to
        file it to instead; ``reset`` back to what the books' history says. Kept in the ledger's settings, logged."""
        key = norm(payee)
        if not key:
            raise ValueError("Which payee?")
        if mode not in (None, "auto", "suggest", "off"):
            raise ValueError("Choose automatic, suggestion or off")
        db = self._open()
        try:
            with db:
                entities = [r[0] for r in db.execute("SELECT id FROM entities ORDER BY kind != 'individual', rowid")]
                owner = entity_id or entities[0]
                if owner not in entities:
                    raise KeyError(owner)
                every = edits_per_owner(setting(db, "bank_learned_edits"), entities)
                edits = every.setdefault(owner, {})
                before = edits.get(key)
                if reset:
                    edits.pop(key, None)
                else:
                    edit = dict(edits.get(key) or {})
                    if mode:
                        edit["mode"] = mode
                    if target_id:
                        target = db.execute("SELECT id, is_financial, type FROM accounts WHERE id = ?", (target_id,)).fetchone()
                        if target is None:
                            raise KeyError(target_id)
                        if not target["is_financial"] and target["type"] not in ("income", "expense"):
                            raise ValueError("Choose a category or one of your accounts")
                        edit["target"] = ["account" if target["is_financial"] else "category", target_id]
                    if not edit:
                        raise ValueError("Nothing to change")
                    edits[key] = edit
                db.execute("INSERT INTO settings VALUES ('bank_learned_edits', ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                           (json.dumps({o: e for o, e in every.items() if e}, sort_keys=True),))
                Ledger(db, actor).log("learned_edit", key, {"owner": owner, "from": before, "to": edits.get(key)})
            return {"payee": key, "edit": edits.get(key)}
        finally:
            db.close()

    def set_learning(self, value, actor="owner", book=None):
        """Whether the books' history files payees on its own in a book (False: it only suggests)."""
        db = self._open()
        try:
            with db:
                entities = [r[0] for r in db.execute("SELECT id FROM entities ORDER BY kind != 'individual', rowid")]
                owners = self.owners(db, book) if book else entities
                current = per_owner(setting(db, "bank_learn_from_history", True), entities, True)
                current.update({o: bool(value) for o in owners})
                db.execute("INSERT INTO settings VALUES ('bank_learn_from_history', ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                           (json.dumps(current, sort_keys=True),))
                Ledger(db, actor).log("setting", "bank_learn_from_history", {"owners": owners, "value": bool(value)})
            return {"learn_from_history": bool(value)}
        finally:
            db.close()
