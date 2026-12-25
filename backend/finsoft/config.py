"""Server configuration: the environment, overridden by command-line options. No other file is read.

| Variable | Meaning | Default |
|---|---|---|
| ``FINSOFT_DATA_DIR`` | the data directory (ledger, sync store, encrypted secrets, backups) | ``local-data`` beside the source folder |
| ``FINSOFT_LEDGER`` / ``FINSOFT_INGESTION_DATABASE`` | single files placed elsewhere | in the data directory |
| ``FINSOFT_HOST`` / ``FINSOFT_PORT`` | listen address and port | ``127.0.0.1`` / ``8770`` |
| ``FINSOFT_BASE_URL`` | the public address when behind a reverse proxy (adds its host and origin; ``https`` marks cookies Secure) | none |
| ``FINSOFT_ALLOWED_HOSTS`` | extra host names, comma-separated | none |
| ``FINSOFT_SECRETS`` | ``keychain`` (macOS) or ``file`` (encrypted file in the data directory) | ``keychain`` on macOS, else ``file`` |
| ``FINSOFT_SECRET_KEY`` / ``FINSOFT_SECRET_KEY_FILE`` | the file store's key (Fernet, base64) or a file holding it | — |
| ``FINSOFT_WORKER`` | ``embedded`` (syncs run inside the server) or ``off`` (run ``finsoft worker`` separately) | ``embedded`` |
| ``FINSOFT_INFURA_CREDITS_PER_SECOND`` | the Infura plan's credit rate (read by ``ingestion/pacing.py``) | ``450`` (free plan: 500) |
"""

import ipaddress
import os
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urlsplit

LOOPBACK_NAMES = ("localhost", "127.0.0.1", "[::1]", "::1")


def _source_default_data_dir():
    return Path(__file__).resolve().parents[3] / "local-data"


def is_loopback(host):
    if host in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


@dataclass(frozen=True)
class Config:
    data_dir: Path
    ledger_path: Path
    ingestion_path: Path
    host: str = "127.0.0.1"
    port: int = 8770
    base_url: str | None = None
    allowed_hosts: tuple = ()
    secrets: str = "keychain"
    secret_key: str | None = field(default=None, repr=False)
    worker: str = "embedded"

    @property
    def secrets_path(self):
        return self.data_dir / "secrets.enc"

    @property
    def backups_dir(self):
        return self.data_dir / "backups"

    @property
    def public_https(self):
        return bool(self.base_url) and urlsplit(self.base_url).scheme == "https"

    def hosts(self):
        """Host names the server answers to."""
        names = {"localhost", "127.0.0.1", "[::1]", "testserver", *self.allowed_hosts}
        if self.base_url:
            names.add(urlsplit(self.base_url).hostname)
        if not is_loopback(self.host) and self.host not in ("0.0.0.0", "::"):
            names.add(self.host)
        return sorted(n for n in names if n)

    def origins(self):
        """Browser origins allowed to write, besides the request's own."""
        out = {"http://127.0.0.1:5173", "http://localhost:5173"}     # the development server
        if self.base_url:
            parts = urlsplit(self.base_url)
            out.add(f"{parts.scheme}://{parts.netloc}")
        return out

    def with_overrides(self, **values):
        values = {k: v for k, v in values.items() if v is not None}
        if "data_dir" in values:
            data = Path(values["data_dir"])
            values.setdefault("ledger_path", data / "finsoft.sqlite")
            values.setdefault("ingestion_path", data / "crypto-ingestion.sqlite")
            values["data_dir"] = data
        return replace(self, **values)


def _secret_key(env):
    if env.get("FINSOFT_SECRET_KEY"):
        return env["FINSOFT_SECRET_KEY"].strip()
    if env.get("FINSOFT_SECRET_KEY_FILE"):
        return Path(env["FINSOFT_SECRET_KEY_FILE"]).read_text().strip()
    return None


def load(env=None):
    env = os.environ if env is None else env
    data = Path(env.get("FINSOFT_DATA_DIR") or _source_default_data_dir())
    secrets = env.get("FINSOFT_SECRETS") or ("keychain" if sys.platform == "darwin" else "file")
    if secrets not in ("keychain", "file"):
        raise ValueError("FINSOFT_SECRETS must be 'keychain' or 'file'")
    worker = env.get("FINSOFT_WORKER") or "embedded"
    if worker not in ("embedded", "off"):
        raise ValueError("FINSOFT_WORKER must be 'embedded' or 'off'")
    base_url = (env.get("FINSOFT_BASE_URL") or "").rstrip("/") or None
    if base_url and urlsplit(base_url).scheme not in ("http", "https"):
        raise ValueError("FINSOFT_BASE_URL must start with http:// or https://")
    return Config(
        data_dir=data,
        ledger_path=Path(env.get("FINSOFT_LEDGER") or data / "finsoft.sqlite"),
        ingestion_path=Path(env.get("FINSOFT_INGESTION_DATABASE") or data / "crypto-ingestion.sqlite"),
        host=env.get("FINSOFT_HOST") or "127.0.0.1",
        port=int(env.get("FINSOFT_PORT") or 8770),
        base_url=base_url,
        allowed_hosts=tuple(h.strip() for h in (env.get("FINSOFT_ALLOWED_HOSTS") or "").split(",") if h.strip()),
        secrets=secrets,
        secret_key=_secret_key(env),
        worker=worker,
    )
