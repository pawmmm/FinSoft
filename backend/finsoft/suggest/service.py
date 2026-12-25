"""AI suggestions for bank questions (docs/payees.md, "AI suggestions"): when the rules, aliases and the books' history
could not decide a bank transaction's payee or category, one model call (batched, per owner) suggests both. A suggestion
only fills in the question; the owner's answer decides, and whether it was kept is recorded.

What is sent, the minimum: each transaction's bank wording, Plaid's merchant name and category, amount, direction, date,
account type and institution; the owner's kind of book (personal or company, never names); the owner's category list;
up to 30 likely payees, each with the category the books file it to most often. Each wording is sent once per owner (the
cache). Calls stop for the month at the spending cap, and stop altogether when OpenAI refuses the request itself (an
unknown model, a bad key, no quota) until the owner changes the model, the key or turns suggestions back on. The key is
in the secret store, never in the database or logs."""

import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal

from ..ledger import store
from ..ledger.store import Ledger, new_id, now
from ..payees import Registry, clean, norm
from .openai_client import OpenAI, OpenAIError

SERVICE = "org.finsoft.server"
KEY = "openai.key"
SETTING = "ai_suggestions"
DEFAULTS = {"enabled": False, "model": "gpt-6.2-sol", "monthly_cap_usd": "5",
            "price_input_per_mtok": "2.00", "price_output_per_mtok": "10.00",   # the model's list prices (US$ per million tokens)
            "paused": None}                    # {at, problem} once OpenAI refused the request itself
BATCH = 20
CANDIDATES = 30
KINDS = ("bank_outflow", "bank_inflow", "bank_transfer")   # a transfer only while nothing found its other side
PRICES = ("price_input_per_mtok", "price_output_per_mtok")
HARD = {400, 401, 403, 404}                    # the same request would be refused again: wait for the owner
HARD_CODES = {"insufficient_quota", "model_not_found", "invalid_api_key"}

INSTRUCTIONS = """You help keep household and small-company books. For each bank or card transaction, name its payee and
suggest its category.

Payee: the company that bills the charge, named as people know it ("Hulu", "Amazon", "Netflix"), in title case. A brand
billed by its parent goes under the parent (Prime Video is billed by Amazon: payee Amazon). A business with its own
accounts and invoices keeps its own name (Amazon Web Services). A card processor's prefix is not the payee: "SQ *", "TST*",
"SP *", "PAYPAL *" put the processor in front of the merchant's name. Store numbers, cities, phone numbers and order
references are not part of the name. A fee or interest charged by the account's own institution has that institution as
payee. The bank may call a transaction a transfer when it is really a payment, a fee or a tax withheld (a foreign tax
taken from a dividend, an account fee): name the company and the category then. A move between the owner's own
accounts, or a card payment, has no payee and no category: give neither. If one of the candidate payees is meant, give its id and no new name; otherwise give a new name and no id. If you
cannot tell who was paid, give neither.

Memo: what was bought, when the wording says it ("Prime Video Channels", "Hulu Plus", "Annual membership fee"); else null.

Alias: the shortest run of words, copied from the transaction's wording, that identifies this payee in future wording
(e.g. "hlu hulu", "bluedoor cafe"), without store numbers, cities or the processor's prefix; null if none.

Category: one id from the category list given, the one this book would file it to (a candidate payee's usual category
is a strong hint); null if unsure. Never invent an id.

Confidence: 0 to 1, how sure you are of the payee and category together. Reason: one short sentence."""

SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["items"],
    "properties": {"items": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["id", "payee_id", "new_payee_name", "memo", "alias_pattern", "category_id", "confidence", "reason"],
        "properties": {
            "id": {"type": "string"},
            "payee_id": {"type": ["string", "null"]},
            "new_payee_name": {"type": ["string", "null"]},
            "memo": {"type": ["string", "null"]},
            "alias_pattern": {"type": ["string", "null"]},
            "category_id": {"type": ["string", "null"]},
            "confidence": {"type": "number"},
            "reason": {"type": "string"},
        }}}},
}


def _setting(db):
    row = db.execute("SELECT value FROM settings WHERE name = ?", (SETTING,)).fetchone()
    value = json.loads(row[0]) if row else {}
    return {**DEFAULTS, **{k: v for k, v in value.items() if k in DEFAULTS}}


def month_start(moment):
    return moment.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat(timespec="seconds")


class SuggestionService:
    def __init__(self, ledger_path, secret_store, transport=None, clock=None):
        self.ledger_path, self.secrets, self.transport = ledger_path, secret_store, transport
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    # ---- settings and the key ------------------------------------------------------------------
    def _key(self):
        return self.secrets.get(SERVICE, KEY) if self.secrets else None

    def status(self):
        db = store.connect(self.ledger_path, readonly=True)
        try:
            s = _setting(db)
            spent = sum((Decimal(r[0]) for r in db.execute("SELECT cost_usd FROM ai_usage WHERE at >= ?", (month_start(self.clock()),))),
                        Decimal(0))
            calls = db.execute("SELECT count(*), coalesce(sum(items), 0) FROM ai_usage WHERE at >= ? AND outcome = 'ok'",
                               (month_start(self.clock()),)).fetchone()
            last_error = db.execute("SELECT at, outcome FROM ai_usage WHERE outcome NOT IN ('ok') ORDER BY id DESC LIMIT 1").fetchone()
            o = db.execute("SELECT sum(payee_suggested), sum(payee_suggested AND payee_kept), sum(category_suggested), "
                           "sum(category_suggested AND category_kept) FROM ai_outcomes").fetchone()
            return {"key_set": bool(self._key()), "enabled": bool(s["enabled"]) and bool(self._key()), "model": s["model"],
                    "monthly_cap_usd": s["monthly_cap_usd"], "spent_this_month_usd": store.text(spent),
                    "calls_this_month": calls[0], "transactions_this_month": calls[1],
                    "price_input_per_mtok": s["price_input_per_mtok"], "price_output_per_mtok": s["price_output_per_mtok"],
                    "paused": s["paused"], "last_problem": dict(last_error) if last_error else None,
                    "acceptance": {"payees_suggested": o[0] or 0, "payees_kept": o[1] or 0,
                                   "categories_suggested": o[2] or 0, "categories_kept": o[3] or 0}}
        finally:
            db.close()

    def set_settings(self, actor="owner", enabled=None, model=None, monthly_cap_usd=None, price_input_per_mtok=None,
                     price_output_per_mtok=None):
        db = store.connect(self.ledger_path)
        try:
            with db:
                s = _setting(db)
                before = dict(s)
                if enabled is not None:
                    if enabled and not self._key():
                        raise ValueError("Enter an OpenAI API key first")
                    s["enabled"] = bool(enabled)
                if model is not None:
                    if not re.fullmatch(r"[A-Za-z0-9._:-]{2,60}", model.strip()):
                        raise ValueError("Enter a model name as OpenAI lists it (e.g. gpt-5-mini)")
                    s["model"] = model.strip()
                if monthly_cap_usd is not None:
                    cap = store.dec(str(monthly_cap_usd), "cap")
                    if not Decimal(0) <= cap <= Decimal(1000):
                        raise ValueError("The monthly cap is between $0 and $1,000")
                    s["monthly_cap_usd"] = store.text(cap)
                for name, value in zip(PRICES, (price_input_per_mtok, price_output_per_mtok)):
                    if value is not None:
                        price = store.dec(str(value), name)
                        if not Decimal(0) <= price <= Decimal(1000):
                            raise ValueError("A price per million tokens is between $0 and $1,000")
                        s[name] = store.text(price)
                if s["enabled"] and (enabled or model is not None or price_input_per_mtok is not None):
                    s["paused"] = None                 # the owner changed something: try again
                db.execute("INSERT INTO settings VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                           (SETTING, json.dumps(s, sort_keys=True)))
                Ledger(db, actor).log("setting", SETTING, {"from": before, "to": s})
        finally:
            db.close()
        return self.status()

    def set_key(self, key, actor="owner"):
        key = (key or "").strip()
        if not re.fullmatch(r"sk-[A-Za-z0-9_-]{20,300}", key):
            raise ValueError("Enter the OpenAI API key as shown when it was created (it begins with sk-)")
        self.secrets.set(SERVICE, KEY, key)
        db = store.connect(self.ledger_path)
        try:
            with db:
                s = _setting(db)
                s["enabled"] = True                            # on once a key is entered; the owner may turn it off
                s["paused"] = None
                db.execute("INSERT INTO settings VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                           (SETTING, json.dumps(s, sort_keys=True)))
                Ledger(db, actor).log("ai_key", "openai", {"set": True, "ends": "…" + key[-4:]})
        finally:
            db.close()
        return self.status()

    def clear_key(self, actor="owner"):
        self.secrets.set(SERVICE, KEY, "")
        db = store.connect(self.ledger_path)
        try:
            with db:
                Ledger(db, actor).log("ai_key", "openai", {"set": False})
        finally:
            db.close()
        return self.status()

    # ---- suggesting ----------------------------------------------------------------------------
    def fill(self):
        """Suggest for open bank questions that have none yet: cached wording at once, the rest in batched calls, until
        the month's cap. Returns counts. Never raises for OpenAI's errors: they are logged and the questions keep the
        suggestions they had."""
        key = self._key()
        db = store.connect(self.ledger_path)
        counts = Counter()
        try:
            settings = _setting(db)
            if not key or not settings["enabled"] or settings["paused"]:
                return {}                              # paused: OpenAI refused; the settings show why
            todo = defaultdict(list)                           # owner → [(question row, payload, item)]
            for q in db.execute(f"SELECT id, kind, account_id, payload FROM questions WHERE origin = 'bank' AND status = 'open' "
                                f"AND kind IN ({','.join('?' * len(KINDS))}) ORDER BY created_at", KINDS).fetchall():
                payload = json.loads(q["payload"])
                bank = payload.get("bank") or {}
                if "ai" in payload or not bank or payload.get("document"):
                    continue                                   # an open bill or invoice it pays is offered instead
                if (bank.get("payee") or {}).get("how") not in ("unresolved", None) and payload.get("suggestion"):
                    continue                                   # payee and category known: nothing to ask a model
                if q["kind"] == "bank_transfer" and ((bank.get("payee") or {}).get("how") != "unresolved" or payload.get("suggestion")):
                    continue                                   # its other account is known, or no company is named
                account = db.execute("SELECT a.entity_id, a.subtype, e.kind FROM accounts a JOIN entities e ON e.id = a.entity_id "
                                     "WHERE a.id = ?", (q["account_id"],)).fetchone()
                if account is None:
                    continue
                todo[account["entity_id"]].append((q, payload, self._item(q, payload, account)))
            registry = Registry(db)
            for entity, rows in todo.items():
                misses = []
                for q, payload, item in rows:
                    cached = db.execute("SELECT id, result FROM ai_suggestions WHERE entity_id = ? AND wording_key = ?",
                                        (entity, item["key"])).fetchone()
                    if cached:
                        self._apply(db, registry, q, payload, json.loads(cached["result"]), cached["id"])
                        counts["cached"] += 1
                    else:
                        misses.append((q, payload, item))
                db.commit()
                for start in range(0, len(misses), BATCH):
                    batch = misses[start:start + BATCH]
                    if self._spent(db) >= Decimal(settings["monthly_cap_usd"]):
                        self._usage(db, settings["model"], len(batch), {}, Decimal(0), "capped")
                        db.commit()
                        counts["capped"] += len(misses) - start
                        break
                    counts.update(self._call(db, registry, key, settings, entity, batch))
                    db.commit()
                    if counts.get("paused"):
                        return dict(counts)
            return dict(counts)
        finally:
            db.close()

    def _item(self, q, payload, account):
        bank = payload["bank"]
        amount = Decimal((payload.get("display") or [{}])[0].get("quantity") or "0")
        wording = bank.get("description") or bank.get("name") or ""
        direction = "paid" if amount < 0 else "received"
        return {"key": f"{direction}|{clean(wording)}|{norm(bank.get('merchant'))}", "wording": wording, "direction": direction,
                "amount": store.text(abs(amount)), "date": bank.get("date"), "plaid_merchant": bank.get("merchant"),
                "plaid_category": bank.get("category_detailed") or bank.get("category"), "institution": bank.get("institution"),
                "account_type": account["subtype"], "book": "company" if account["kind"] in store.COMPANY_KINDS else "personal"}

    def _spent(self, db):
        return sum((Decimal(r[0]) for r in db.execute("SELECT cost_usd FROM ai_usage WHERE at >= ?", (month_start(self.clock()),))),
                   Decimal(0))

    def _usage(self, db, model, items, usage, cost, outcome):
        db.execute("INSERT INTO ai_usage (at, model, items, input_tokens, output_tokens, cost_usd, outcome) VALUES (?,?,?,?,?,?,?)",
                   (self.clock().isoformat(timespec="seconds"), model, items, usage.get("input_tokens", 0), usage.get("output_tokens", 0),
                    store.text(cost), outcome))

    @staticmethod
    def _categories(db, entity):
        rows = db.execute("SELECT a.id, a.name, a.type, p.name AS parent FROM accounts a LEFT JOIN accounts p ON p.id = a.parent_id "
                          "WHERE a.entity_id = ? AND a.type IN ('income', 'expense') AND a.subtype = 'category' AND coalesce(a.is_hidden, 0) = 0 "
                          "ORDER BY a.type, coalesce(p.name, a.name), a.name", (entity,)).fetchall()
        return [{"id": r["id"], "name": f"{r['parent']}:{r['name']}" if r["parent"] else r["name"], "type": r["type"]} for r in rows]

    @staticmethod
    def _candidates(db, registry, entity, items):
        """Up to 30 payees whose name or aliases share words with the batch's wording, each with its usual category."""
        words = set()
        for item in items:
            words |= {w for w in f"{clean(item['wording'])} {norm(item['plaid_merchant'])}".split() if len(w) > 2}
        score = Counter()
        texts = defaultdict(set)
        for name, payee_id in registry.names.items():
            texts[payee_id] |= set(norm(name).split())
        for alias in registry.aliases:
            if alias.kind == "text":
                texts[alias.payee_id] |= set(alias.pattern.split())
        for payee_id, ws in texts.items():
            shared = len(ws & words)
            if shared:
                score[payee_id] = shared
        out = []
        for payee_id, _n in score.most_common(CANDIDATES):
            usual = db.execute("""SELECT l.account_id, count(*) n FROM entries e JOIN lines l ON l.entry_id = e.id
                                  JOIN accounts a ON a.id = l.account_id
                                  WHERE e.payee_id = ? AND e.status = 'posted' AND a.entity_id = ? AND a.type IN ('income', 'expense')
                                  GROUP BY l.account_id ORDER BY n DESC LIMIT 1""", (payee_id, entity)).fetchone()
            out.append({"id": payee_id, "name": registry.display.get(payee_id), "usual_category_id": usual["account_id"] if usual else None})
        return out

    def _call(self, db, registry, key, settings, entity, batch):
        items = [item for _q, _p, item in batch]
        categories = self._categories(db, entity)
        candidates = self._candidates(db, registry, entity, items)
        request = {"book": items[0]["book"], "categories": categories, "candidate_payees": candidates,
                   "transactions": [{"id": f"t{n}", **{k: v for k, v in item.items() if k not in ("key", "book")}}
                                    for n, item in enumerate(items)]}
        try:
            answer, usage = OpenAI(key, self.transport).respond(settings["model"], INSTRUCTIONS, json.dumps(request), SCHEMA, "payee_category")
        except OpenAIError as error:
            self._usage(db, settings["model"], len(batch), {}, Decimal(0), f"error: {error.code}"[:80])
            if error.status in HARD or error.code in HARD_CODES:
                self._pause(db, settings, f"OpenAI refused: {error.code}")
                return {"errors": len(batch), "paused": 1}
            return {"errors": len(batch)}
        cost = (Decimal(usage["input_tokens"]) * Decimal(settings["price_input_per_mtok"]) +
                Decimal(usage["output_tokens"]) * Decimal(settings["price_output_per_mtok"])) / Decimal(1_000_000)
        by_id = {a.get("id"): a for a in (answer.get("items") or []) if isinstance(a, dict)}
        valid = {c["id"]: c for c in categories}
        allowed = {c["id"] for c in candidates}
        made = Counter()
        for n, (q, payload, item) in enumerate(batch):
            result = self.validate(by_id.get(f"t{n}"), item, valid, allowed, registry)
            if result is None:                         # nothing usable: kept too, so the wording is not sent again
                made["invalid"] += 1
                result = {"payee_id": None, "payee_name": None, "memo": None, "alias": None, "category_id": None,
                          "confidence": 0.0, "reason": None}
            else:
                made["suggested"] += 1
            db.execute("INSERT INTO ai_suggestions (id, entity_id, wording_key, result, model, created_at) VALUES (?,?,?,?,?,?) "
                       "ON CONFLICT(entity_id, wording_key) DO NOTHING",
                       (new_id("ais"), entity, item["key"], json.dumps(result), settings["model"], now()))
            suggestion_id = db.execute("SELECT id FROM ai_suggestions WHERE entity_id = ? AND wording_key = ?",
                                       (entity, item["key"])).fetchone()[0]
            self._apply(db, registry, q, payload, result, suggestion_id)
        self._usage(db, settings["model"], len(batch), usage, cost, "ok" if made["suggested"] else "invalid")
        return made

    def _pause(self, db, settings, problem):
        """Stop calling until the owner changes the model, the key or turns suggestions back on."""
        settings = {**settings, "paused": {"at": self.clock().isoformat(timespec="seconds"), "problem": problem}}
        db.execute("INSERT INTO settings VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                   (SETTING, json.dumps(settings, sort_keys=True)))
        Ledger(db, "system").log("setting", SETTING, {"paused": settings["paused"]})

    @staticmethod
    def validate(raw, item, categories, candidates, registry):
        """The model's answer for one transaction with every field checked; a field that fails is dropped. None when
        nothing usable is left."""
        if not isinstance(raw, dict):
            return None
        out = {"payee_id": None, "payee_name": None, "memo": None, "alias": None, "category_id": None, "confidence": 0.0, "reason": None}
        payee_id = raw.get("payee_id")
        if isinstance(payee_id, str) and payee_id in candidates and payee_id in registry.display:
            out["payee_id"], out["payee_name"] = payee_id, registry.display[payee_id]
        else:
            name = " ".join(str(raw.get("new_payee_name") or "").split())
            if 1 <= len(name) <= 120:
                known = registry.names.get(name.lower())
                out["payee_id"], out["payee_name"] = known, registry.display.get(known, name) if known else name
        memo = " ".join(str(raw.get("memo") or "").split())
        out["memo"] = memo[:200] or None
        alias = norm(raw.get("alias_pattern"))
        if len(alias) >= 3 and f" {alias} " in f" {clean(item['wording'])} {norm(item['plaid_merchant'])} ":
            out["alias"] = alias
        if raw.get("category_id") in categories:
            out["category_id"] = raw["category_id"]
        try:
            out["confidence"] = max(0.0, min(1.0, float(raw.get("confidence") or 0)))
        except (TypeError, ValueError):
            pass
        out["reason"] = " ".join(str(raw.get("reason") or "").split())[:300] or None
        return out if out["payee_name"] or out["category_id"] else None

    @staticmethod
    def _apply(db, registry, q, payload, result, suggestion_id):
        """Fill the question in: the payee where the wording was unresolved, the category where there was no suggestion."""
        bank = payload["bank"]
        payee = bank.get("payee") or {}
        applied = []
        if result.get("payee_name") and payee.get("how") in ("unresolved", None):
            payee_id = result.get("payee_id") if result.get("payee_id") in registry.display else None
            bank["payee"] = {**payee, "id": payee_id, "name": registry.display.get(payee_id, result["payee_name"]), "how": "ai",
                             "memo": result.get("memo") or payee.get("memo")}
            applied.append("payee")
        if result.get("category_id") and not payload.get("suggestion"):
            category = db.execute("SELECT type FROM accounts WHERE id = ?", (result["category_id"],)).fetchone()
            amount = Decimal((payload.get("display") or [{}])[0].get("quantity") or "0")
            if category:
                action = "income" if category["type"] == "income" else ("payment" if amount < 0 else "refund")
                if action in {"bank_outflow": ("payment",), "bank_inflow": ("income", "refund"),
                              "bank_transfer": ("payment", "income", "refund")}.get(q["kind"], ()):
                    payload["suggestion"] = {"action": action, "category_id": result["category_id"], "source": "ai"}
                    applied.append("category")
        payload["ai"] = {**result, "suggestion_id": suggestion_id, "applied": applied}
        db.execute("UPDATE questions SET payload = ? WHERE id = ? AND status = 'open'", (json.dumps(payload), q["id"]))


def record_outcome(db, question_id, payload, answer):
    """Whether the owner kept what the model suggested (its payee, its category), for the acceptance rate."""
    ai = payload.get("ai")
    if not ai or not ai.get("applied"):
        return
    payee_suggested = "payee" in ai["applied"]
    category_suggested = "category" in ai["applied"]
    named = " ".join((answer.get("payee") or "").split()).lower()
    payee_kept = payee_suggested and named == (ai.get("payee_name") or "").lower()
    category_kept = category_suggested and answer.get("category_id") == ai.get("category_id")
    db.execute("INSERT OR REPLACE INTO ai_outcomes (question_id, suggestion_id, payee_suggested, payee_kept, category_suggested, "
               "category_kept, at) VALUES (?,?,?,?,?,?,?)",
               (question_id, ai.get("suggestion_id"), int(payee_suggested), int(payee_kept), int(category_suggested),
                int(category_kept), now()))
