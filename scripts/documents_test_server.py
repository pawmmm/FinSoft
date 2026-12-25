"""A synthetic installation for the invoices and bills browser test (e2e/documents.spec.ts): the test ledger plus a
company with an open (overdue) invoice, a paid one, a void one and an open bill. No users, no worker. Data in
<workspace>/local-data/documents-test (replaced at every start). Port 8775:

    .venv/bin/python scripts/documents_test_server.py
    FINSOFT_DOCUMENTS_TEST_URL=http://127.0.0.1:8775 npx --prefix frontend playwright test e2e/documents.spec.ts
"""
import shutil, sys
from datetime import date, timedelta
from pathlib import Path
REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "backend"), str(REPO / "tests")]
import uvicorn
from finsoft.api import create_app
from finsoft.documents.service import DocumentsService
from finsoft.ledger import store
from finsoft.security.secrets import memory_secrets
from ledger_fixture import make_ledger

d = lambda n: (date.today() - timedelta(days=n)).isoformat()
home = REPO.parent / "local-data" / "documents-test"
shutil.rmtree(home, ignore_errors=True)
home.mkdir()
ledger = make_ledger(home / "finsoft.sqlite")
db = store.connect(ledger)
now = store.now()
db.executemany("INSERT INTO accounts (id, entity_id, type, subtype, name, is_financial, origin, created_at) VALUES (?,?,?,?,?,?,'manual',?)", [
    ("acme_bank", "acme", "asset", "bank", "Acme bank", 1, now), ("acme_fees_in", "acme", "income", "category", "Service revenue", 0, now),
    ("acme_reimb", "acme", "income", "category", "Reimbursed expenses", 0, now), ("acme_mkt", "acme", "expense", "category", "Marketing", 0, now)])
db.commit()
db.close()
docs, who = DocumentsService(ledger), "mcp:Test agent"
line = lambda text, amount, account: {"description": text, "amount": amount, "account_id": account}
fee = lambda n, issued, due=None, who_=("Client Co"): {"kind": "invoice", "number": n, "counterparty": who_, "issued_on": issued, "due_on": due,
                                                      "lines": [line("Monthly fee", "250.00", "acme_fees_in"), line("Costs paid for the client", "38.30", "acme_reimb")]}
docs.create(["acme"], "acme", fee("T-1", d(40), d(10)), who)
paid = docs.create(["acme"], "acme", fee("T-2", d(70), None, "Other Client"), who)["document"]
docs.pay(["acme"], paid["id"], d(60), "acme_bank", who)
wrong = docs.create(["acme"], "acme", fee("T-3", d(5)), who)["document"]
docs.void(["acme"], wrong["id"], "issued twice", who)
docs.create(["acme"], "acme", {"kind": "bill", "number": "S-9", "counterparty": "Supplier", "issued_on": d(3),
                               "lines": [line("PR campaign", "1200.00", "acme_mkt")]}, who)
app = create_app(home, ledger_path=ledger, ingestion_database=home / "sync.sqlite", run_worker=False,
                 secrets=memory_secrets(), static_dir=REPO / "frontend" / "dist")
uvicorn.run(app, host="127.0.0.1", port=8775, log_level="warning")
