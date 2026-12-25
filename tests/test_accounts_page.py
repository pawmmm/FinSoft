"""The Accounts page: every account of a book with its marks; making one inactive leaves it out of the account tree
(side menu, home page) while its balance stays in the books; renaming and retirement marks over HTTP."""

from fastapi.testclient import TestClient

from finsoft.api import create_app
from finsoft.security.secrets import memory_secrets
from ledger_fixture import make_ledger


def tree_ids(client):
    tree = client.get("/api/v1/books/personal/accounts").json()
    return {a["id"] for g in tree["groups"] for s in g["subgroups"] for a in s["accounts"]}, tree["net_worth"]


def test_accounts_page(tmp_path):
    ledger = make_ledger(tmp_path / "finsoft.sqlite")
    app = create_app(tmp_path, ledger_path=ledger, ingestion_database=tmp_path / "sync.sqlite", run_worker=False, secrets=memory_secrets())
    client = TestClient(app, client=("127.0.0.1", 50000))
    headers = {"X-Finsoft-Token": client.get("/api/v1/session").json()["token"], "Origin": "http://testserver"}
    listed = {a["id"]: a for a in client.get("/api/v1/books/personal/account-list").json()["accounts"]}
    assert listed["old"]["active"] is False and listed["chk"]["active"] is True and listed["ira"]["retirement"] is True
    shown, worth = tree_ids(client)
    assert "chk" in shown and "old" not in shown
    assert client.put("/api/v1/ledger/accounts/chk/active", json={"active": False}, headers=headers).json() == {"id": "chk", "active": False}
    shown2, worth2 = tree_ids(client)
    assert "chk" not in shown2 and worth2 == worth                      # out of the lists, still in net worth
    assert client.get("/api/v1/books/personal/account-list").json()["accounts"][-1]["active"] is False   # inactive ones last
    assert client.put("/api/v1/ledger/accounts/chk/active", json={"active": True}, headers=headers).status_code == 200
    assert "chk" in tree_ids(client)[0]
    assert client.put("/api/v1/ledger/accounts/groceries/active", json={"active": False}, headers=headers).status_code == 422
