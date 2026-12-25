"""A synthetic installation with no ledger yet, for the first-time set-up browser test (e2e/setup.spec.ts). No worker, so
added wallets' syncs are queued, never run (no network), and keys stay in memory. Data in
<workspace>/local-data/setup-test-<port> (replaced at every start). Port 8778, or the one given:

    .venv/bin/python scripts/setup_test_server.py
    FINSOFT_SETUP_TEST_URL=http://127.0.0.1:8778 npx --prefix frontend playwright test e2e/setup.spec.ts
"""
import shutil, sys
from pathlib import Path
REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "backend")]
import uvicorn
from finsoft.api import create_app
from finsoft.security.secrets import memory_secrets

port = int(sys.argv[1]) if len(sys.argv) > 1 else 8778
home = REPO.parent / "local-data" / f"setup-test-{port}"
shutil.rmtree(home, ignore_errors=True)
home.mkdir(parents=True)
app = create_app(home, ledger_path=home / "finsoft.sqlite", ingestion_database=home / "sync.sqlite", run_worker=False,
                 secrets=memory_secrets(), static_dir=REPO / "frontend" / "dist")
uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
