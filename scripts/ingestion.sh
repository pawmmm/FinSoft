#!/bin/sh
set -eu
FINSOFT_REPO=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$FINSOFT_REPO"
if [ ! -x .venv/bin/python ]; then
  printf 'Run scripts/setup.sh first.\n' >&2
  exit 1
fi
export PYTHONPATH="$FINSOFT_REPO/backend"
exec .venv/bin/python -m finsoft.ingestion "$@"
