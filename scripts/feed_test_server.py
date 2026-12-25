"""A synthetic installation for the questions and lots browser test (e2e/questions.spec.ts): the test ledger with a
household wallet and a company wallet (tests/test_feeds.py), a synthetic sync store, and one feed run — a transfer to
the company posted by rule, a 0.1 ETH payment to an unknown address and a received unknown token asked about. No users,
no worker. Data in <workspace>/local-data/feed-test (replaced at every start). Port 8776:

    .venv/bin/python scripts/feed_test_server.py
    FINSOFT_FEED_TEST_URL=http://127.0.0.1:8776 npx --prefix frontend playwright test e2e/questions.spec.ts
"""
import json, shutil, sys
from pathlib import Path
REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "backend"), str(REPO / "tests")]
import uvicorn
from finsoft.api import create_app
from finsoft.feeds.engine import FeedEngine
from finsoft.ledger import store
from finsoft.security.secrets import memory_secrets
from ledger_fixture import make_ledger
from test_feeds import A1, A2, TOKEN, X, Y, Sync, evm_records, token_log

home = REPO.parent / "local-data" / "feed-test"
shutil.rmtree(home, ignore_errors=True)
home.mkdir()
ledger = make_ledger(home / "finsoft.sqlite")
db = store.connect(ledger)
db.execute("DELETE FROM account_addresses")
db.executemany("INSERT INTO account_addresses VALUES (?,?,?,NULL)", [("w1", "ethereum", A1), ("dw", "ethereum", A2)])
db.executemany("INSERT INTO lots (id, account_id, asset_id, acquired_on, quantity, cost, original_quantity, original_cost, origin, created_at) "
               "VALUES (?,?,?,?,?,?,?,?,'opening','2026-01-01')", [
                   ("e1", "w1", "ETH", "2021-01-01", "2", "1000", "2", "1000"),
                   ("e2", "w1", "ETH", "2026-01-01", "1", "3000", "1", "3000")])
db.execute("INSERT INTO settings VALUES ('feed', ?)", (json.dumps({"start": "2026-03-31T00:00:00Z", "accounts": {}}),))
db.commit()
db.close()
sync = Sync(home / "sync.sqlite")
sync.source("s-w1", A1)
sync.source("s-dw", A2)
sync.add("s-w1", "0xt1", evm_records("0xt1", "2026-04-01T10:00:00", A1, A2, wei=5 * 10 ** 17))     # to the company: by rule
sync.add("s-dw", "0xt1", evm_records("0xt1", "2026-04-01T10:00:00", A1, A2, wei=5 * 10 ** 17))
sync.add("s-w1", "0xt2", evm_records("0xt2", "2026-04-01T11:00:00", A1, X, wei=10 ** 17))           # 0.1 ETH to an unknown address
sync.add("s-w1", "0xt3", evm_records("0xt3", "2026-04-01T12:00:00", Y, TOKEN, logs=[token_log(TOKEN, Y, A1, 100_000_000)]))
FeedEngine(ledger, home / "sync.sqlite").run()
app = create_app(home, ledger_path=ledger, ingestion_database=home / "sync.sqlite", run_worker=False,
                 secrets=memory_secrets(), static_dir=REPO / "frontend" / "dist")
uvicorn.run(app, host="127.0.0.1", port=8776, log_level="warning")
