#!/bin/sh
set -eu
FINSOFT_REPO=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$FINSOFT_REPO"
.venv/bin/python -m pytest -q
npm --prefix frontend run build
printf '\nFor browser checks, run from repo/: ./scripts/browser_tests.sh\n'
