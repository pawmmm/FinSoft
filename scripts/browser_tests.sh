#!/bin/sh
# The whole browser suite against fresh synthetic installations (no network, nothing of the workspace's own data):
#   bank 8772 (banks.spec), wallet 8773 (add-wallet.spec), documents 8775 (documents.spec),
#   feed 8776 (questions.spec, and the books and wallet-sync specs), sign-in 8777 (signin.spec, a test user),
#   set-up 8778 and 8779 (setup.spec: two installations with no books yet).
# The others start from a new ledger; each is stopped afterwards. Extra arguments go to Playwright (e.g. a spec file).
#
#   ./scripts/browser_tests.sh
set -eu
cd "$(dirname "$0")/.."
export PYTHONPATH=backend:tests
pids=""
trap 'kill $pids 2>/dev/null || true' EXIT INT TERM
for s in bank wallet documents feed signin; do
  .venv/bin/python "scripts/${s}_test_server.py" &
  pids="$pids $!"
done
for port in 8778 8779; do
  .venv/bin/python scripts/setup_test_server.py "$port" &
  pids="$pids $!"
done
for port in 8772 8773 8775 8776 8777 8778 8779; do
  i=0
  until curl -s -o /dev/null "http://127.0.0.1:$port/"; do
    i=$((i + 1)); [ "$i" -gt 60 ] && { echo "the test installation on $port did not start" >&2; exit 1; }
    sleep 0.5
  done
done
FINSOFT_TEST_URL=http://127.0.0.1:8776 \
FINSOFT_BANK_TEST_URL=http://127.0.0.1:8772 \
FINSOFT_WALLET_TEST_URL=http://127.0.0.1:8773 \
FINSOFT_DOCUMENTS_TEST_URL=http://127.0.0.1:8775 \
FINSOFT_FEED_TEST_URL=http://127.0.0.1:8776 \
FINSOFT_SIGNIN_TEST_URL=http://127.0.0.1:8777 \
FINSOFT_SETUP_TEST_URL=http://127.0.0.1:8778 \
FINSOFT_SETUP_SHORT_TEST_URL=http://127.0.0.1:8779 \
FINSOFT_TEST_USER=tester FINSOFT_TEST_PASSWORD=test-only-password-1 \
  npx --prefix frontend playwright test --config frontend/playwright.config.ts "$@"
