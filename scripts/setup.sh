#!/bin/sh
# Installs FinSoft's dependencies and builds the web app; run it again after an update. Creates the data directory
# (FINSOFT_DATA_DIR, else local-data beside this source folder) and never changes what is in it.
# FINSOFT_PYTHON names the Python to use when python3 is older than 3.11.
set -eu
FINSOFT_REPO=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
FINSOFT_DATA=${FINSOFT_DATA_DIR:-$(dirname "$FINSOFT_REPO")/local-data}
PYTHON=${FINSOFT_PYTHON:-python3}
"$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null || {
  printf 'FinSoft needs Python 3.11 or later (found: %s). Install it, or name it with FINSOFT_PYTHON.\n' "$("$PYTHON" --version 2>&1 || true)" >&2
  exit 1
}
command -v npm >/dev/null 2>&1 && node -e 'const [a,b]=process.versions.node.split(".").map(Number);process.exit(a>22||(a===22&&b>=12)?0:1)' || {
  printf 'FinSoft needs Node 22.12 or later with npm (found: %s).\n' "$(node --version 2>&1 || true)" >&2
  exit 1
}
mkdir -p "$FINSOFT_DATA"
cd "$FINSOFT_REPO"
[ -x .venv/bin/python ] || "$PYTHON" -m venv .venv
.venv/bin/python -m pip install --disable-pip-version-check --no-cache-dir --quiet -r requirements.lock
npm --prefix frontend ci --no-audit --no-fund
npm --prefix frontend run build
printf '\nInstalled. Start FinSoft with  %s/scripts/start.sh  and open http://127.0.0.1:%s\n' "$FINSOFT_REPO" "${FINSOFT_PORT:-8770}"
if [ ! -e "$FINSOFT_DATA/finsoft.sqlite" ]; then
  printf 'There are no books yet: the page asks a few questions and creates them (docs/setup.md).\n'
fi
