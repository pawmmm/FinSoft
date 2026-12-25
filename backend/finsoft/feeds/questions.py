"""Questions: what the feeds, property values and purchases ask the owner, and their answers. One service for the web
app's Questions page and for agents: list a book's questions with what each can be answered with, and send an answer to
the part of FinSoft that asked (the crypto feed, the bank feed, property values or purchases)."""

import json

from pydantic import BaseModel, ConfigDict, Field

from ..purchases import matching as purchase_matching
from .engine import ANSWERS

ID = r"^[A-Za-z0-9:._-]{1,80}$"
IN_BOOK = ("account_id IN (SELECT a.id FROM accounts a JOIN book_entities b ON b.entity_id = a.entity_id "
           "WHERE b.book_id = ?)")


class SplitInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category_id: str | None = Field(None, pattern=ID)
    new_category: str | None = Field(None, max_length=80)
    account_id: str | None = Field(None, pattern=ID)
    amount: str = Field(..., pattern=r"^-?[0-9]{1,12}(\.[0-9]{1,2})?$")
    memo: str | None = Field(None, max_length=200)


class AnswerInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str = Field(..., max_length=20)
    account_id: str | None = Field(None, pattern=ID)
    new_account: str | None = Field(None, max_length=80)
    entity_id: str | None = Field(None, pattern=ID)
    entry_id: str | None = Field(None, pattern=ID)
    document_id: str | None = Field(None, pattern=ID)
    category_id: str | None = Field(None, pattern=ID)
    new_category: str | None = Field(None, max_length=80)
    asset_id: str | None = Field(None, pattern=ID)
    payee: str | None = Field(None, max_length=120)
    memo: str | None = Field(None, max_length=500)
    always: bool = False
    symbol: str | None = Field(None, max_length=20)
    decimals: int | None = Field(None, ge=0, le=36)
    name: str | None = Field(None, max_length=80)
    prices: dict[str, str] | None = None
    amount: str | None = Field(None, pattern=r"^-?[0-9]{1,12}(\.[0-9]{1,2})?$")
    splits: list[SplitInput] | None = Field(None, min_length=2, max_length=30)


class QuestionsService:
    def __init__(self, ledger, engine, banks=None, property_values=None, purchases=None):
        """``ledger``: a ``ledger.read.LedgerFile``; the others answer their own questions."""
        self.ledger, self.engine, self.banks = ledger, engine, banks
        self.property_values, self.purchases = property_values, purchases

    @staticmethod
    def _asset_label(db, asset_id):
        row = db.execute("SELECT symbol, name FROM assets WHERE id = ?", (asset_id,)).fetchone()
        if row and row["symbol"] and ":" not in row["symbol"]:
            from ..ledger.assets import display
            return (display(asset_id) or (row["symbol"],))[0]
        return asset_id

    @staticmethod
    def book_filter(db, book):
        """(SQL condition, parameters) keeping a book's questions — those on its owners' accounts — or every question."""
        if book is None:
            return "1", ()
        if not db.execute("SELECT 1 FROM books WHERE id = ?", (book,)).fetchone():
            raise KeyError(book)
        return IN_BOOK, (book,)

    @staticmethod
    def _purchase_view(db, q, payload):
        info = payload.get("purchase")
        if info and q["origin"] == "purchases":
            info = {**info, **(purchase_matching.refile_view(db, info["payment"]) or {})}
        return info

    def list(self, status, book=None):
        """Questions with a status, newest first (at most 500): one book's (its owners' accounts) or every book's."""
        db = self.ledger.connect()
        try:
            where, params = self.book_filter(db, book)
            accounts = {r["id"]: dict(r) for r in db.execute(
                "SELECT a.id, a.name, a.entity_id, e.name AS entity FROM accounts a JOIN entities e ON e.id = a.entity_id")}
            book_of = {}
            for b, entity in db.execute("SELECT book_id, entity_id FROM book_entities"):
                book_of.setdefault(entity, b)
            out = []
            for q in db.execute(f"SELECT * FROM questions WHERE status = ? AND {where} ORDER BY occurred_at DESC, created_at DESC LIMIT 500",
                                (status, *params)):
                payload = json.loads(q["payload"])
                tx = payload["tx"]
                account = accounts.get(q["account_id"], {})
                matches = None
                if self.banks is not None and q["origin"] == "bank" and q["kind"] in ("bank_outflow", "bank_inflow", "bank_transfer") \
                        and q["status"] == "open":
                    matches = self.banks.matches(db, q["external_id"])      # entries already in the books it may be
                    options = [o for o in (payload.get("options") or []) if o != "match"]
                    if matches:
                        payload["options"] = options[:-1] + ["match"] + options[-1:]     # before "ignore"
                        payload["suggestion"] = {"action": "match", "entry_id": matches[0]["entry_id"]}
                    else:
                        payload["options"] = options
                out.append({
                    "id": q["id"], "kind": q["kind"], "status": q["status"], "summary": q["summary"], "occurred_at": q["occurred_at"],
                    "account": {"id": q["account_id"], "name": account.get("name"), "entity_id": account.get("entity_id"),
                                "entity": account.get("entity"), "book": book_of.get(account.get("entity_id"))},
                    "network": tx["network"], "tx_hash": tx["tx_hash"], "note": tx.get("note"), "failed": tx.get("failed"),
                    "movements": payload.get("display") or [{**m, "label": self._asset_label(db, m["asset"])} for m in tx["movements"]],
                    "options": payload.get("options") or list(ANSWERS.get(q["kind"], ())), "missing_price": payload.get("asset"),
                    "answer": json.loads(q["answer"]) if q["answer"] else None, "entry_id": q["entry_id"],
                    "bank": payload.get("bank"), "suggestion": payload.get("suggestion"), "opening": payload.get("opening"),
                    "loan": payload.get("loan"), "balance": payload.get("balance"), "security": payload.get("security"),
                    "candidates": payload.get("candidates"), "investment_opening": payload.get("investment_opening"),
                    "valuation": payload.get("valuation"), "purchase": self._purchase_view(db, q, payload), "matches": matches,
                    "document": payload.get("document"),
                    "ai": {k: (payload.get("ai") or {}).get(k) for k in ("payee_name", "category_id", "confidence", "reason", "applied")}
                    if payload.get("ai") else None})
            return out
        finally:
            db.close()

    def book_of(self, question_id):
        """The books a question belongs to (its account's owner's books), or None for an unknown question."""
        db = self.ledger.connect()
        try:
            row = db.execute("SELECT account_id FROM questions WHERE id = ?", (question_id,)).fetchone()
            if row is None:
                return None
            return {r[0] for r in db.execute("SELECT b.book_id FROM book_entities b JOIN accounts a ON a.entity_id = b.entity_id "
                                            "WHERE a.id = ?", (row[0],))}
        finally:
            db.close()

    def _origin(self, question_id):
        db = self.ledger.connect()
        try:
            row = db.execute("SELECT origin FROM questions WHERE id = ?", (question_id,)).fetchone()
            return row[0] if row else None
        finally:
            db.close()

    def answer(self, question_id, answer, actor):
        """Send an answer (an ``AnswerInput``'s fields) to the part of FinSoft that asked."""
        origin = self._origin(question_id)
        if self.purchases is not None and origin == "purchases":
            return self.purchases.answer(question_id, answer, actor=actor)
        if self.property_values is not None and origin == "property":
            return self.property_values.answer(question_id, answer, actor=actor)
        if self.banks is not None and origin == "bank":
            return self.banks.answer(question_id, answer, actor=actor)
        result = self.engine.answer(question_id, answer, actor=actor)
        for account_id, network, address in self.engine.started_accounts():
            if self.engine.on_new_account:
                self.engine.on_new_account(account_id, network, address)
        return result
