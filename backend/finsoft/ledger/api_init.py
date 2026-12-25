"""Opening the ledger for administration commands."""

from pathlib import Path

from . import store


def require_ledger(path):
    """Refuse to run against a missing ledger; apply pending migrations to an existing one."""
    if not Path(path).exists():
        raise SystemExit(f"No ledger at {path}. Create one with: python -m finsoft ledger init")
    db = store.connect(path)
    try:
        store.migrate(db)
    finally:
        db.close()
