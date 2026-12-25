"""A synthetic installation for the sign-in browser test (e2e/signin.spec.ts): the test ledger with one user, so the app
asks for sign-in. The user and password are test values for this installation only. No worker. Data in
<workspace>/local-data/signin-test (replaced at every start). Port 8777:

    .venv/bin/python scripts/signin_test_server.py
    FINSOFT_SIGNIN_TEST_URL=http://127.0.0.1:8777 FINSOFT_TEST_USER=tester FINSOFT_TEST_PASSWORD=test-only-password-1 \\
        npx --prefix frontend playwright test e2e/signin.spec.ts
"""
import shutil, sys
from pathlib import Path
REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "backend"), str(REPO / "tests")]
import uvicorn
from finsoft.api import create_app
from finsoft.security.secrets import memory_secrets
from finsoft.security.users import Users
from ledger_fixture import make_ledger

USER, PASSWORD = "tester", "test-only-password-1"          # test values (see the docstring)
home = REPO.parent / "local-data" / "signin-test"
shutil.rmtree(home, ignore_errors=True)
home.mkdir()
ledger = make_ledger(home / "finsoft.sqlite")
Users(ledger).add(USER, PASSWORD, role="owner", actor="test")
app = create_app(home, ledger_path=ledger, ingestion_database=home / "sync.sqlite", run_worker=False,
                 secrets=memory_secrets(), static_dir=REPO / "frontend" / "dist")
uvicorn.run(app, host="127.0.0.1", port=8777, log_level="warning")
