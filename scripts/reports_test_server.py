"""A synthetic installation for looking at the reports in a browser: the test ledger plus a company year (sales, cost
of goods sold, expenses with sub-accounts, other income and expenses, a crypto sale, equipment with depreciation) and
personal sales (short-term, inside the IRA, a gain without lots) — tests/test_books.py company_activity and
personal_sales. No users, no worker. Data in <workspace>/local-data/reports-test (replaced at every start). Port 8774:

    .venv/bin/python scripts/reports_test_server.py
"""
import shutil, sys
from pathlib import Path
REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "backend"), str(REPO / "tests")]
import uvicorn
from finsoft.api import create_app
from finsoft.security.secrets import memory_secrets
from ledger_fixture import make_ledger
from test_books import company_activity, personal_sales

home = REPO.parent / "local-data" / "reports-test"
shutil.rmtree(home, ignore_errors=True)
home.mkdir()
ledger = make_ledger(home / "finsoft.sqlite")
company_activity(ledger)
personal_sales(ledger)
app = create_app(home, ledger_path=ledger, ingestion_database=home / "sync.sqlite", run_worker=False,
                 secrets=memory_secrets(), static_dir=REPO / "frontend" / "dist")
uvicorn.run(app, host="127.0.0.1", port=8774, log_level="warning")
