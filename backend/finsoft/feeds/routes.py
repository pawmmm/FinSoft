"""HTTP transport for feeds: questions and their answers, feed status and runs, and an entry's lots.
Requests are authorized by ``security/auth.py``; answers and lot changes are logged under the user."""

import json
from decimal import Decimal

from fastapi import HTTPException, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from ..ledger.read import LedgerUnavailable
from ..ledger.store import LedgerError, separate_books, text as store_text
from ..security.auth import actor
from . import lots as L
from .history import HISTORY_NETWORKS
from .model import family
from .questions import AnswerInput, QuestionsService, SplitInput  # noqa: F401 (AnswerInput: request model)

ID = r"^[A-Za-z0-9:._-]{1,80}$"


class SyncInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: str = Field(..., pattern="^(auto|daily|weekly|off)$")


class WalletInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    book: str = Field(..., pattern=r"^[A-Za-z0-9_-]{1,40}$")
    entity_id: str | None = Field(None, pattern=ID)
    name: str = Field(..., max_length=80)
    address: str = Field(..., min_length=1, max_length=120)
    networks: list[str] = Field(..., min_length=1, max_length=20)


class LotsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    method: str = Field(..., max_length=20)
    lots: list[tuple[str, str]] | None = Field(None, max_length=200)


def install(app, ledger, engine, scheduler=None, editor=None, checks=None, banks=None, property_values=None, purchases=None):
    def guarded(call):
        try:
            return call()
        except KeyError:
            raise HTTPException(404, "Not found") from None
        except (ValueError, LedgerError) as error:
            raise HTTPException(422, str(error)) from None
        except LedgerUnavailable as error:
            raise HTTPException(503, str(error)) from None

    service = QuestionsService(ledger, engine, banks, property_values, purchases)
    book_filter = service.book_filter

    @app.get("/api/v1/questions")
    def list_questions(status: str = Query("open", pattern="^(open|answered|dismissed)$"), book: str | None = Query(None, pattern=ID)):
        """Questions, newest first: one book's (its owners' accounts) or, without ``book``, every book's."""
        return guarded(lambda: {"questions": service.list(status, book)})

    @app.get("/api/v1/questions/choices")
    def choices(entity_id: str = Query(..., pattern=ID), kind: str = Query("crypto", pattern="^(crypto|bank)$")):
        """What an answer can name: the owner's accounts (crypto questions: crypto accounts; bank questions: every
        open financial account but self-custody wallets, which hold coins and never a bank's dollars), of any entity but
        another company (two companies keep separate books), and this entity's categories."""
        def read():
            db = ledger.connect()
            try:
                asking = db.execute("SELECT kind FROM entities WHERE id = ?", (entity_id,)).fetchone()
                accounts = [{k: r[k] for k in ("id", "name", "entity_id", "subtype", "entity")} for r in db.execute(
                    "SELECT a.id, a.name, a.entity_id, a.subtype, e.name AS entity, e.kind FROM accounts a JOIN entities e ON e.id = a.entity_id "
                    "WHERE a.is_financial = 1 AND (? = 'bank' AND a.subtype != 'crypto_wallet' OR ? != 'bank' AND a.subtype LIKE 'crypto%') "
                    "AND a.closed_on IS NULL ORDER BY e.name, a.name COLLATE NOCASE", (kind, kind))
                    if not (asking and separate_books(asking[0], entity_id, r["kind"], r["entity_id"]))]
                categories = [dict(r) for r in db.execute(
                    "SELECT c.id, c.type, CASE WHEN p.name IS NULL THEN c.name ELSE p.name || ':' || c.name END AS name, "
                    "c.name AS label, p.name AS parent FROM accounts c LEFT JOIN accounts p ON p.id = c.parent_id WHERE c.entity_id = ? AND c.subtype IN "
                    "('category', 'crypto_income', 'crypto_payments') ORDER BY name COLLATE NOCASE", (entity_id,))]
                entities = [dict(r) for r in db.execute("SELECT id, name, kind FROM entities ORDER BY name")]
                return {"accounts": accounts, "categories": categories, "entities": entities}
            finally:
                db.close()
        return guarded(read)

    @app.get("/api/v1/questions/count")
    def count(book: str | None = Query(None, pattern=ID)):
        def read():
            db = ledger.connect()
            try:
                where, params = book_filter(db, book)
                return {"open": db.execute(f"SELECT count(*) FROM questions WHERE status = 'open' AND {where}", params).fetchone()[0]}
            finally:
                db.close()
        return guarded(read)

    @app.post("/api/v1/questions/{question_id}/answer")
    def answer(value: AnswerInput, request: Request, question_id: str = Path(..., pattern=ID)):
        return guarded(lambda: service.answer(question_id, value.model_dump(exclude_none=True), actor(request)))

    @app.get("/api/v1/feeds/status")
    def status():
        def read():
            db = ledger.connect()
            try:
                items = dict(db.execute("SELECT status, count(*) FROM feed_items GROUP BY status"))
                feed = json.loads((db.execute("SELECT value FROM settings WHERE name = 'feed'").fetchone() or ["{}"])[0])
                schedule = json.loads((db.execute("SELECT value FROM settings WHERE name = 'feed_schedule'").fetchone() or ["{}"])[0])
                return {"items": items, "start": feed.get("start"), "last": schedule,
                        "signals": db.execute("SELECT count(*) FROM sync_signals WHERE key LIKE 'source:%'").fetchone()[0],
                        "open_questions": db.execute("SELECT count(*) FROM questions WHERE status = 'open'").fetchone()[0],
                        "scheduler": scheduler.status if scheduler else None,
                        "sources_read": db.execute("SELECT count(*) FROM feed_cursors").fetchone()[0]}
            finally:
                db.close()
        return guarded(read)

    @app.post("/api/v1/feeds/run")
    def run(request: Request, check: bool = Query(False)):
        """Run the feed now; with ``check=true`` first check every due wallet for changes (queues their syncs)."""
        engine.actor = actor(request)
        out = {}
        if check and checks is not None:
            out["check"] = guarded(checks.run)
        out["feed"] = guarded(engine.run)
        return out

    @app.get("/api/v1/feeds/wallets")
    def wallets(book: str | None = Query(None, pattern=r"^[A-Za-z0-9_-]{1,40}$")):
        """Accounts that have wallet syncs (of one book's owners when ``book`` is given): how often each is
        checked and when it last moved."""
        def read():
            if checks is None:
                return {"wallets": [], "owners": owners_of(book), "networks": NETWORK_CHOICES}
            found, _ = checks._wallets()
            db = ledger.connect()
            try:
                tiers = json.loads((db.execute("SELECT value FROM settings WHERE name = 'sync_tiers'").fetchone() or ["{}"])[0])
                last = dict(db.execute("SELECT l.account_id, max(e.occurred_on) FROM lines l JOIN entries e ON e.id = l.entry_id "
                                       "WHERE e.status = 'posted' AND l.quantity IS NOT NULL AND l.quantity != '0' GROUP BY 1"))
                info = {r["id"]: dict(r) for r in db.execute(
                    "SELECT a.id, a.name, a.entity_id, e.name AS entity FROM accounts a JOIN entities e ON e.id = a.entity_id")}
                owners = ({r[0] for r in db.execute("SELECT entity_id FROM book_entities WHERE book_id = ?", (book,))} or {book}) if book else None
                checked = dict(db.execute("SELECT key, checked_at FROM sync_signals"))
            finally:
                db.close()
            by_account = {}
            for w in found:
                if owners is not None and info[w["account"]]["entity_id"] not in owners:
                    continue
                a = by_account.setdefault(w["account"], {
                    "account_id": w["account"], "name": info[w["account"]]["name"], "entity": info[w["account"]]["entity"],
                    "last_activity": last.get(w["account"]), "mode": tiers.get(w["account"], "auto"), "checked": w["tier"],
                    "networks": [], "last_checked": None})
                a["networks"].append(w["network"])
                stamp = checked.get(f"source:{w['id']}")
                if stamp and (a["last_checked"] is None or stamp > a["last_checked"]):
                    a["last_checked"] = stamp
            rows = sorted(by_account.values(), key=lambda a: (a["last_activity"] or "", a["name"].lower()), reverse=True)
            for a in rows:
                a["networks"] = sorted(set(a["networks"]))
            db = ledger.connect()
            try:
                unread = dict(db.execute("SELECT network, count(*) FROM feed_items WHERE status = 'unsupported' GROUP BY 1"))
            finally:
                db.close()
            return {"wallets": rows, "unread": unread, "owners": owners_of(book), "networks": NETWORK_CHOICES}
        return guarded(read)

    NETWORK_CHOICES = [{"id": n, "family": family(n)} for n in HISTORY_NETWORKS]

    def owners_of(book):
        """Who can own a wallet added from a book's Sources page: the book's owners (every owner without a book)."""
        db = ledger.connect()
        try:
            if book is None:
                return [dict(r) for r in db.execute("SELECT id, name FROM entities ORDER BY name")]
            return [dict(r) for r in db.execute("SELECT e.id, e.name FROM entities e JOIN book_entities b ON b.entity_id = e.id "
                                                "WHERE b.book_id = ? ORDER BY e.name", (book,))]
        finally:
            db.close()

    @app.post("/api/v1/feeds/wallets")
    def add_wallet(value: WalletInput, request: Request):
        """Add a self-custody wallet to one of a book's owners by its public address; its full history starts syncing."""
        def write():
            owners = [o["id"] for o in owners_of(value.book)]
            if not owners:
                raise KeyError(value.book)
            entity = value.entity_id or (owners[0] if len(owners) == 1 else None)
            if entity is None:
                raise ValueError("Choose whose wallet it is")
            if entity not in owners:
                raise ValueError("That owner is not in this book")
            unknown = [n for n in value.networks if n not in HISTORY_NETWORKS]
            if unknown:
                raise ValueError(f"FinSoft cannot sync wallets on {', '.join(unknown)} yet")
            account_id, not_started = engine.add_wallet(entity, value.name, value.address, value.networks, actor=actor(request))
            return {"account_id": account_id, "networks": list(dict.fromkeys(value.networks)), "not_started": not_started}
        return guarded(write)

    @app.put("/api/v1/feeds/wallets/{account_id}")
    def set_wallet(value: SyncInput, request: Request, account_id: str = Path(..., pattern=ID)):
        def write():
            db = ledger.connect()
            try:
                if not db.execute("SELECT 1 FROM accounts WHERE id = ?", (account_id,)).fetchone():
                    raise KeyError(account_id)
                tiers = json.loads((db.execute("SELECT value FROM settings WHERE name = 'sync_tiers'").fetchone() or ["{}"])[0])
            finally:
                db.close()
            if value.mode == "auto":
                tiers.pop(account_id, None)
            else:
                tiers[account_id] = value.mode
            editor.as_actor(actor(request)).set_setting("sync_tiers", tiers)
            return {"account_id": account_id, "mode": value.mode}
        return guarded(write)

    @app.get("/api/v1/ledger/entries/{entry_id}/lots")
    def entry_lots(entry_id: str = Path(..., pattern=ID)):
        def read():
            db = ledger.connect()
            try:
                entry = db.execute("SELECT id, origin, status, occurred_on FROM entries WHERE id = ?", (entry_id,)).fetchone()
                if entry is None:
                    raise KeyError(entry_id)
                reliefs = [dict(r) for r in db.execute(
                    "SELECT r.*, a.custody, a.name AS account FROM reliefs r JOIN accounts a ON a.id = r.account_id "
                    "WHERE r.entry_id = ? ORDER BY r.kind, r.acquired_on", (entry_id,))]
                for r in reliefs:
                    r["gain"] = (None if r["cost"] is None or r["proceeds"] is None
                                 else store_text(Decimal(r["proceeds"]) - Decimal(r["cost"])))
                disposal = [r for r in reliefs if r["kind"] != "transfer"]
                main = next((r for r in disposal if r["kind"] != "network fee"), disposal[0] if disposal else None)
                feed = entry["origin"].startswith(("feed:", "question:"))
                broker = bool(main) and main["custody"] == "broker"
                closed = db.execute("SELECT 1 FROM periods p JOIN accounts a ON a.entity_id = p.entity_id WHERE a.id = ? "
                                    "AND ? <= p.closed_through", (main["account_id"], entry["occurred_on"])).fetchone() if main else None
                why = None if feed and main and not broker and not closed else (
                    "Lots of transactions imported or entered elsewhere are fixed here" if not feed else
                    "At a broker lots are first in, first out unless you identified lots to the broker" if broker else
                    "This period is closed" if closed else "No lots were disposed of")
                open_lots = []
                if main and not why:
                    for lot in db.execute("SELECT id, acquired_on, quantity, cost FROM lots WHERE account_id = ? AND asset_id = ? AND "
                                          "(CAST(quantity AS REAL) > 0 OR id IN (SELECT lot_id FROM reliefs WHERE entry_id = ?)) ORDER BY acquired_on",
                                          (main["account_id"], main["asset_id"], entry_id)):
                        given = sum((Decimal(r["quantity"]) for r in reliefs if r["lot_id"] == lot["id"]), Decimal(0))
                        open_lots.append({"id": lot["id"], "acquired_on": lot["acquired_on"],
                                          "available": str(Decimal(lot["quantity"]) + given), "cost": lot["cost"],
                                          "cost_of_available": None if lot["cost"] is None else str(Decimal(lot["cost"]) + sum(
                                              (Decimal(r["cost"] or 0) for r in reliefs if r["lot_id"] == lot["id"]), Decimal(0)))})
                return {"entry_id": entry_id, "reliefs": reliefs, "can_change": why is None, "why_not": why,
                        "methods": [{"id": m, "label": L.LABELS[m]} for m in L.METHODS],
                        "standing": L.standing_method(db, main["account_id"]) if main else None,
                        "asset": main["asset_id"] if main else None, "open_lots": open_lots}
            finally:
                db.close()
        return guarded(read)

    @app.put("/api/v1/ledger/entries/{entry_id}/lots")
    def change_lots(value: LotsInput, request: Request, entry_id: str = Path(..., pattern=ID)):
        return guarded(lambda: {"entry_id": engine.relot(entry_id, value.method, value.lots, actor=actor(request))})
