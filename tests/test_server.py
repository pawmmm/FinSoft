"""Server readiness: configuration, secret stores, users and sign-in, request protection, backups, CLI."""

import json
import sqlite3
import sys

import pytest
from fastapi.testclient import TestClient

from finsoft import __main__ as cli
from finsoft import config as configuration
from finsoft.api import create_app
from finsoft.backup import backup
from finsoft.security.auth import COOKIE, Sessions
from finsoft.security.passwords import hash_password, verify_password
from finsoft.security.secrets import EncryptedFileStore, MemoryStore, SecretStoreError, memory_secrets
from finsoft.security.users import Users
from ledger_fixture import make_ledger

LOCAL, REMOTE = ("127.0.0.1", 50000), ("203.0.113.9", 50000)
PASSWORD = "synthetic-test-passphrase"        # test value only
ORIGIN = {"Origin": "http://testserver"}


# ---- configuration -----------------------------------------------------------------------------------
def test_config_from_environment(tmp_path):
    c = configuration.load({"FINSOFT_DATA_DIR": str(tmp_path), "FINSOFT_HOST": "0.0.0.0", "FINSOFT_PORT": "9000",
                            "FINSOFT_BASE_URL": "https://books.example.test/", "FINSOFT_SECRETS": "file",
                            "FINSOFT_SECRET_KEY": "KEY-zz9-SENTINEL", "FINSOFT_WORKER": "off", "FINSOFT_ALLOWED_HOSTS": "a.test, b.test"})
    assert c.ledger_path == tmp_path / "finsoft.sqlite" and c.ingestion_path == tmp_path / "crypto-ingestion.sqlite"
    assert (c.host, c.port, c.worker, c.secrets, c.public_https) == ("0.0.0.0", 9000, "off", "file", True)
    assert {"books.example.test", "a.test", "b.test", "localhost"} <= set(c.hosts()) and "0.0.0.0" not in c.hosts()
    assert "https://books.example.test" in c.origins()
    assert "KEY-zz9-SENTINEL" not in repr(c)                                   # the key never appears in logs
    other = c.with_overrides(data_dir=tmp_path / "other")
    assert other.ledger_path == tmp_path / "other/finsoft.sqlite"
    with pytest.raises(ValueError):
        configuration.load({"FINSOFT_SECRETS": "vault"})
    with pytest.raises(ValueError):
        configuration.load({"FINSOFT_BASE_URL": "ftp://x"})
    key_file = tmp_path / "key"
    key_file.write_text("from-file\n")
    assert configuration.load({"FINSOFT_SECRET_KEY_FILE": str(key_file)}).secret_key == "from-file"
    assert configuration.is_loopback("::1") and configuration.is_loopback("127.0.0.2") and not configuration.is_loopback("10.0.0.1")


# ---- secret stores -----------------------------------------------------------------------------------
def test_encrypted_file_store(tmp_path):
    key = EncryptedFileStore.new_key()
    store = EncryptedFileStore(tmp_path / "secrets.enc", key)
    assert store.get("svc", "acct") is None
    store.set("svc", "acct", "value-1234")
    store.set("svc", "other", "value-5678")
    raw = (tmp_path / "secrets.enc").read_bytes()
    assert b"value-1234" not in raw and (tmp_path / "secrets.enc").stat().st_mode & 0o077 == 0
    assert EncryptedFileStore(tmp_path / "secrets.enc", key).get("svc", "acct") == "value-1234"
    with pytest.raises(SecretStoreError, match="cannot be opened"):
        EncryptedFileStore(tmp_path / "secrets.enc", EncryptedFileStore.new_key()).get("svc", "acct")
    with pytest.raises(SecretStoreError):
        EncryptedFileStore(tmp_path / "x.enc", None)
    with pytest.raises(SecretStoreError):
        EncryptedFileStore(tmp_path / "x.enc", "not-a-key")
    with pytest.raises(ValueError):
        store.set("bad service", "acct", "v")


# ---- passwords and users -----------------------------------------------------------------------------
def test_password_hashing():
    stored = hash_password(PASSWORD)
    assert stored.startswith("scrypt$") and PASSWORD not in stored and hash_password(PASSWORD) != stored
    assert verify_password(PASSWORD, stored) and not verify_password(PASSWORD + "x", stored)
    assert not verify_password(PASSWORD, None) and not verify_password(PASSWORD, "garbage")
    with pytest.raises(ValueError):
        hash_password("short")


@pytest.fixture
def ledger(tmp_path):
    return make_ledger(tmp_path / "finsoft.sqlite")


def test_users_are_ledger_data_with_audit(ledger):
    users = Users(ledger)
    assert users.count() == 0
    uid = users.add("owner", PASSWORD)
    with pytest.raises(ValueError, match="taken"):
        users.add("OWNER", PASSWORD)
    with pytest.raises(ValueError):
        users.add("no spaces", PASSWORD)
    assert users.authenticate("owner", PASSWORD)["id"] == uid
    assert users.authenticate("owner", "wrong-password-xx") is None and users.authenticate("ghost", PASSWORD) is None
    users.set_password("owner", PASSWORD + "2")
    assert users.get(uid)["session_version"] == 2 and users.authenticate("owner", PASSWORD) is None
    users.set_disabled("owner", True)
    assert users.count() == 0 and users.get(uid) is None
    db = sqlite3.connect(ledger)
    actions = [r[0] for r in db.execute("SELECT action FROM audit_log WHERE action LIKE 'user%' ORDER BY id")]
    assert actions == ["user_add", "user_password", "user_disable"]
    assert PASSWORD.encode() not in ledger.read_bytes()


def test_session_cookies():
    sessions = Sessions(MemoryStore())
    cookie = sessions.issue({"id": "u_1", "session_version": 3}, now=1000)
    assert sessions.read(cookie, now=1001) == ("u_1", 3)
    assert sessions.read(cookie, now=1000 + 13 * 3600) is None               # expired
    assert sessions.read(cookie[:-2] + "xx", now=1001) is None               # forged
    assert sessions.read("v1.u_2.3." + cookie.split(".", 4)[3] + "." + cookie.split(".")[-1], now=1001) is None
    assert Sessions(MemoryStore()).read(cookie, now=1001) is None            # another installation's key
    assert sessions.csrf(cookie) != sessions.csrf(sessions.issue({"id": "u_1", "session_version": 4}, now=1000))


# ---- the app ----------------------------------------------------------------------------------------
def app_for(tmp_path, ledger, **kw):
    return create_app(tmp_path, ledger_path=ledger, ingestion_database=tmp_path / "i.sqlite", run_worker=False,
                      secrets=memory_secrets(), **kw)


def test_without_users_only_this_computer_is_served(tmp_path, ledger):
    app = app_for(tmp_path, ledger)
    local, remote = TestClient(app, client=LOCAL), TestClient(app, client=REMOTE)
    session = local.get("/api/v1/session").json()
    assert session["auth"] == "none" and session["token"]
    assert local.get("/api/v1/books").status_code == 200
    assert remote.get("/api/v1/books").status_code == 403
    assert remote.get("/api/v1/health").status_code == 403
    url, body = "/api/v1/ledger/accounts/chk/name", {"name": "Checking"}
    assert local.post(url, json=body).status_code == 403                                     # no token
    assert local.post(url, json=body, headers={"X-Finsoft-Token": session["token"]}).status_code == 403   # no origin
    assert local.post(url, json=body, headers={"X-Finsoft-Token": session["token"], **ORIGIN}).status_code == 200
    assert local.post("/api/v1/session", json={"name": "x", "password": "y"}, headers=ORIGIN).status_code == 409
    assert local.get("/api/v1/health").json()["ledger_schema_version"] == 27


def test_with_users_sign_in_is_required(tmp_path, ledger):
    Users(ledger).add("owner", PASSWORD)
    app = app_for(tmp_path, ledger)
    client = TestClient(app, client=REMOTE)
    assert client.get("/api/v1/health").status_code == 200
    assert client.get("/api/v1/books").status_code == 401
    assert client.get("/api/v1/session").json() == {"auth": "password", "user": None, "token": None}
    assert client.get("/b/personal").status_code in (200, 503)                 # the web app itself is not data
    assert client.post("/api/v1/session", json={"name": "owner", "password": PASSWORD}).status_code == 403   # no origin
    assert client.post("/api/v1/session", json={"name": "owner", "password": "wrong-password-x"}, headers=ORIGIN).status_code == 401
    signed = client.post("/api/v1/session", json={"name": "owner", "password": PASSWORD}, headers=ORIGIN)
    assert signed.status_code == 200 and signed.json()["user"]["name"] == "owner"
    cookie = signed.headers["set-cookie"]
    assert "httponly" in cookie.lower() and "samesite=strict" in cookie.lower() and PASSWORD not in cookie
    token = signed.json()["token"]
    assert client.get("/api/v1/books").status_code == 200
    assert client.get("/api/v1/session").json()["token"] == token
    url, body = "/api/v1/ledger/accounts/chk/name", {"name": "Everyday"}
    assert client.post(url, json=body, headers=ORIGIN).status_code == 403                    # no CSRF token
    assert client.post(url, json=body, headers={"X-Finsoft-Token": "x" * 43, **ORIGIN}).status_code == 403
    assert client.post(url, json=body, headers={"X-Finsoft-Token": token, "Origin": "https://evil.test"}).status_code == 403
    assert client.post(url, json=body, headers={"X-Finsoft-Token": token, **ORIGIN}).status_code == 200
    actor = sqlite3.connect(ledger).execute("SELECT actor FROM audit_log WHERE action = 'rename' ORDER BY id DESC").fetchone()[0]
    assert actor == "owner"
    # a password change ends the session
    Users(ledger).set_password("owner", PASSWORD + "-new")
    assert client.get("/api/v1/books").status_code == 401
    # sign-out clears the cookie
    client.post("/api/v1/session", json={"name": "owner", "password": PASSWORD + "-new"}, headers=ORIGIN)
    assert client.get("/api/v1/books").status_code == 200
    client.delete("/api/v1/session")
    assert client.get("/api/v1/books").status_code == 401
    assert COOKIE not in client.cookies


def test_failed_sign_ins_are_throttled(tmp_path, ledger):
    Users(ledger).add("owner", PASSWORD)
    client = TestClient(app_for(tmp_path, ledger), client=REMOTE)
    for _ in range(5):
        assert client.post("/api/v1/session", json={"name": "owner", "password": "wrong-password-x"}, headers=ORIGIN).status_code == 401
    assert client.post("/api/v1/session", json={"name": "owner", "password": PASSWORD}, headers=ORIGIN).status_code == 429


def test_hosts_follow_configuration(tmp_path, ledger):
    config = configuration.load({"FINSOFT_BASE_URL": "https://books.example.test"})
    app = app_for(tmp_path, ledger, config=config)
    assert TestClient(app, base_url="https://books.example.test", client=LOCAL).get("/api/v1/health").status_code == 200
    assert TestClient(app, base_url="https://elsewhere.test", client=LOCAL).get("/api/v1/health").status_code == 400
    assert "max-age" in TestClient(app, base_url="https://books.example.test", client=LOCAL).get("/api/v1/health").headers["strict-transport-security"]


def test_startup_applies_ledger_migrations(tmp_path, ledger):
    db = sqlite3.connect(ledger)
    db.execute("DROP TABLE users")
    db.execute("DELETE FROM schema_migrations WHERE version = 2")
    db.commit()
    db.close()
    app_for(tmp_path, ledger)
    assert sqlite3.connect(ledger).execute("SELECT max(version) FROM schema_migrations").fetchone()[0] == 27


# ---- backups and commands ----------------------------------------------------------------------------
def test_backup_copies_live_databases_and_never_overwrites(tmp_path, ledger):
    key = EncryptedFileStore.new_key()
    config = configuration.load({"FINSOFT_DATA_DIR": str(tmp_path), "FINSOFT_SECRETS": "file", "FINSOFT_SECRET_KEY": key})
    EncryptedFileStore(config.secrets_path, key).set("svc", "acct", "value")
    live = sqlite3.connect(ledger)
    live.execute("PRAGMA journal_mode=WAL")
    live.execute("INSERT INTO settings VALUES ('wal-only', '1')")
    live.commit()                                   # still in the WAL, not checkpointed
    target, files = backup(config)
    assert set(files) == {"finsoft.sqlite", "secrets.enc"}
    copy = sqlite3.connect(target / "finsoft.sqlite")
    assert copy.execute("SELECT value FROM settings WHERE name = 'wal-only'").fetchone()[0] == "1"
    manifest = json.loads((target / "manifest.json").read_text())
    assert manifest["files"] == files and (target / "finsoft.sqlite").stat().st_mode & 0o077 == 0
    with pytest.raises(FileExistsError):
        backup(config, target)


def test_cli_users_and_ledger(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FINSOFT_DATA_DIR", str(tmp_path))
    cli.main(["ledger", "init"])
    with pytest.raises(SystemExit, match="already exists"):
        cli.main(["ledger", "init"])
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    answers = iter([PASSWORD, PASSWORD])
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: next(answers))
    cli.main(["user", "add", "owner"])
    assert Users(tmp_path / "finsoft.sqlite").authenticate("owner", PASSWORD)
    answers = iter([PASSWORD + "1", PASSWORD + "2"])
    with pytest.raises(SystemExit, match="differ"):
        cli.main(["user", "passwd", "owner"])
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    with pytest.raises(SystemExit, match="interactive"):
        cli.main(["user", "add", "other"])
    cli.main(["user", "list"])
    out = capsys.readouterr().out
    assert "owner\towner\tactive" in out and PASSWORD not in out


def test_cli_serve_refuses_open_network_without_users(tmp_path, monkeypatch):
    monkeypatch.setenv("FINSOFT_DATA_DIR", str(tmp_path))
    make_ledger(tmp_path / "finsoft.sqlite")
    with pytest.raises(SystemExit, match="create a user"):
        cli.main(["serve", "--host", "0.0.0.0"])


def test_cli_secret_key(capsys):
    cli.main(["secret-key"])
    key = capsys.readouterr().out.strip()
    EncryptedFileStore("/nonexistent/secrets.enc", key)          # a valid key


def test_worker_refuses_a_second_worker(tmp_path, monkeypatch):
    from finsoft.ingestion.repository import IngestionRepository
    from finsoft.ingestion.service import IngestionService
    monkeypatch.setenv("FINSOFT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("FINSOFT_SECRETS", "file")
    monkeypatch.setenv("FINSOFT_SECRET_KEY", EncryptedFileStore.new_key())
    first = IngestionService(IngestionRepository(tmp_path / "crypto-ingestion.sqlite"), MemoryStore())
    first.start()
    try:
        with pytest.raises(SystemExit, match="already running"):
            cli.main(["worker"])
    finally:
        first.stop()
