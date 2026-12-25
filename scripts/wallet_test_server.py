"""A synthetic installation for the add-wallet browser test (e2e/add-wallet.spec.ts): the test ledger, an empty
sync store and no worker, so added wallets' syncs are queued, never run (no network). Data in
<workspace>/local-data/wallet-test (replaced at every start). Port 8773:

    .venv/bin/python scripts/wallet_test_server.py
    FINSOFT_WALLET_TEST_URL=http://127.0.0.1:8773 npx --prefix frontend playwright test e2e/add-wallet.spec.ts
"""
import shutil, sys
from pathlib import Path
REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "backend"), str(REPO / "tests")]
import uvicorn
from finsoft.api import create_app
from finsoft.security.secrets import memory_secrets
from ledger_fixture import make_ledger

home = REPO.parent / "local-data" / "wallet-test"
shutil.rmtree(home, ignore_errors=True)
home.mkdir()
ledger = make_ledger(home / "finsoft.sqlite")
app = create_app(home, ledger_path=ledger, ingestion_database=home / "sync.sqlite", run_worker=False,
                 secrets=memory_secrets(), static_dir=REPO / "frontend" / "dist")
uvicorn.run(app, host="127.0.0.1", port=8773, log_level="warning")
