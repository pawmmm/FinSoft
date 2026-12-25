#!/bin/sh
# Starts FinSoft: the API, the web app and the background syncs (--no-sync leaves those out).
set -eu
FINSOFT_REPO=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$FINSOFT_REPO"
if [ ! -x .venv/bin/python ] || [ ! -f frontend/dist/index.html ]; then
  printf 'Run scripts/setup.sh first.\n' >&2
  exit 1
fi
exec ./scripts/finsoft "$@"
