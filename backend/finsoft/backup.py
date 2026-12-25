"""Online backups: a consistent copy of each database (SQLite backup API, integrity-checked) and the
encrypted secrets file into a new dated folder, with the SHA-256 of every file. Never overwrites."""

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


def sqlite_backup(source, destination):
    """Copy a live SQLite database (WAL included) to a new file; refuses an existing destination."""
    destination = Path(destination).resolve()
    if destination.exists():
        raise FileExistsError(f"{destination} already exists")
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle, staging = tempfile.mkstemp(prefix=".backup-", dir=destination.parent)
    os.close(handle)
    try:
        with closing(sqlite3.connect(Path(source).resolve().as_uri() + "?mode=ro", uri=True)) as reader:
            reader.execute("PRAGMA query_only=ON")
            with closing(sqlite3.connect(staging)) as writer:
                reader.backup(writer)
                if writer.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("Backup integrity check failed")
        os.chmod(staging, 0o600)
        os.link(staging, destination)
    finally:
        os.unlink(staging)


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def backup(config, destination=None, now=None):
    """Back up the installation into ``destination`` (default: ``<data dir>/backups/<UTC time>``)."""
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    target = Path(destination or config.backups_dir / stamp)
    if target.exists():
        raise FileExistsError(f"{target} already exists")
    target.mkdir(mode=0o700, parents=True)
    files = {}
    for source in (config.ledger_path, config.ingestion_path):
        if source.exists():
            sqlite_backup(source, target / source.name)
            files[source.name] = _sha(target / source.name)
    if config.secrets == "file" and config.secrets_path.exists():
        shutil.copyfile(config.secrets_path, target / config.secrets_path.name)
        os.chmod(target / config.secrets_path.name, 0o600)
        files[config.secrets_path.name] = _sha(target / config.secrets_path.name)
    manifest = {"made_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "files": files,
                "note": "Restore by stopping FinSoft and placing these files in a data directory. The secrets file "
                        "opens only with the installation's FINSOFT_SECRET_KEY; Keychain secrets are not included."}
    (target / "manifest.json").write_text(json.dumps(manifest, indent=1))
    return target, files
