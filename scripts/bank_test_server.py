"""A synthetic installation for the bank browser test (e2e/banks.spec.ts): the test ledger and a fake Plaid,
no network. Data in <workspace>/local-data/bank-test (replaced at every start). Port 8772:

    .venv/bin/python scripts/bank_test_server.py
    FINSOFT_BANK_TEST_URL=http://127.0.0.1:8772 npx --prefix frontend playwright test e2e/banks.spec.ts
"""
import shutil, sys
from datetime import date, timedelta
from pathlib import Path
REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "backend"), str(REPO / "tests")]
import uvicorn
from finsoft.api import create_app
from finsoft.security.secrets import memory_secrets
from ledger_fixture import make_ledger
from test_plaid import FakePlaid, account, holding, inv, loan_data, security, tx
from test_suggestions import FakeOpenAI

today = date.today()
d = lambda n: (today - timedelta(days=n)).isoformat()
home = REPO.parent / "local-data" / "bank-test"
shutil.rmtree(home, ignore_errors=True)
home.mkdir()
ledger = make_ledger(home / "finsoft.sqlite")


class Plaid(FakePlaid):
    """Two institutions: the bank (Link returns public-sandbox-…) and a lender (public-loan-…), whose figures
    show the mortgage payment from the second read on (the first is at connecting)."""

    def __call__(self, url, body):
        if url.endswith("/link/token/create") and body.get("products") == ["liabilities"]:
            return 200, {"link_token": "link-sandbox-loan"}
        if url.endswith("/link/token/create") and body.get("products") == ["investments"]:
            return 200, {"link_token": "link-sandbox-inv"}
        if url.endswith("/item/public_token/exchange"):
            token = body["public_token"]
            self.item = ("item-loan", "access-sandbox-loan") if token.startswith("public-loan") else (
                ("item-inv", "access-sandbox-inv") if token.startswith("public-inv") else ("item-1", "access-sandbox-secret"))
        if url.endswith("/liabilities/get"):
            reads = getattr(self, "reads", 0)
            self.reads = reads + 1
            self.loan_accounts, self.liabilities = loan_data(d(30), 800, 1400, 199000) if reads == 0 else loan_data(d(4), 1210, 2090, 198590)
        return super().__call__(url, body)


plaid = Plaid()
# Plaid collected the bank's data two days ago and has not managed to since (a sync brings in only what Plaid has)
plaid.item_status = {"transactions": {"last_successful_update": f"{d(2)}T15:00:11.286Z", "last_failed_update": f"{d(1)}T09:30:00Z"}}
plaid.securities =[security("s-acme", "ACME", "Acme Corp"), security("s-newco", "NEWCO", "New Co"), security("s-xgld", "XGLD", "Gold Trust"),
                    security("s-gdx", "GDX", "Gold Miners"), security("s-cash", None, "Cash sweep", cash=True)]
plaid.inv_accounts = [account("p-brk", "Individual Brokerage", "investment", "brokerage", 470.8, "1111"),
                      account("p-roth", "Roth IRA", "investment", "roth", 106, "2222")]
plaid.inv_holdings = [holding("p-brk", "s-acme", 13, 12, 156, 135), holding("p-brk", "s-xgld", 3, 60, 180, 150),
                      holding("p-brk", "s-gdx", 1, 30, 30, 30), holding("p-brk", "s-newco", 2, 26, 52, 50),
                      holding("p-brk", "s-cash", 52.8, 1, 52.8), holding("p-roth", "s-gdx", 3, 32, 96, 90), holding("p-roth", "s-cash", 10, 1, 10)]
plaid.pages = [{"added": [
    tx("t1", "p-chk", d(3), 45.10, "MARKET 0042", "Market"),
    tx("t2", "p-chk", d(2), 33.30, "STRANGE SHOP 9", "Strange Shop", "GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_OTHER", entity="m-strange"),
    tx("t3", "p-visa", d(2), 18.75, "COFFEE PLACE", "Coffee Place", "FOOD_AND_DRINK", "FOOD_AND_DRINK_COFFEE"),
    tx("t4", "p-chk", d(1), 200, "Transfer to savings", category="TRANSFER_OUT", detailed="TRANSFER_OUT_SAVINGS"),
    tx("t5", "p-sav", d(1), -200, "Transfer from checking", category="TRANSFER_IN", detailed="TRANSFER_IN_SAVINGS"),
    tx("t6", "p-biz", d(1), 999, "BUSINESS VENDOR"),
    tx("t7", "p-chk", d(5), 1500, "HOME LENDER PMT", category="LOAN_PAYMENTS", detailed="LOAN_PAYMENTS_MORTGAGE_PAYMENT"),
], "next_cursor": "c1"}]
plaid.inv_txs = [inv("i-buy", "p-brk", d(5), "buy", "buy", "s-acme", 5, 35, "BOUGHT ACME"),
                 inv("i-sell", "p-brk", d(4), "sell", "sell", "s-acme", -2, -30, "SOLD ACME"),
                 inv("i-div", "p-brk", d(3), "cash", "dividend", "s-acme", 0, -3.2, "DIVIDEND ACME"),
                 inv("i-sweep", "p-brk", d(3), "buy", "buy", "s-cash", 3.2, 3.2, "SWEEP"),
                 inv("i-newco", "p-brk", d(2), "buy", "buy", "s-newco", 2, 50, "BOUGHT NEWCO")]
# AI suggestions answer from a fake OpenAI: nothing leaves this computer, whatever key is entered
openai = FakeOpenAI(lambda t, r: {"new_payee_name": (t["plaid_merchant"] or t["wording"].title())[:40], "confidence": 0.6,
                                  "category_id": next((c["id"] for c in r["categories"] if c["type"] == "expense"), None),
                                  "reason": "a synthetic suggestion from the test server"})
app = create_app(home, ledger_path=ledger, ingestion_database=home / "sync.sqlite", run_worker=False,
                 secrets=memory_secrets(), plaid_transport=plaid, openai_transport=openai, static_dir=REPO / "frontend" / "dist")
uvicorn.run(app, host="127.0.0.1", port=8772, log_level="warning")
