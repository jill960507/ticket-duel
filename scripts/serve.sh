#!/usr/bin/env bash
# Starts one backend in the foreground: scripts/serve.sh <django|rust>
# Reads PORT, DATABASE_URL, REDIS_URL and TEST_MODE. See docs/AGENT_PLAYBOOK.md, section 5.
set -euo pipefail
cd "$(dirname "$0")/.."

case "${1:-}" in
  # exec: signals sent to this script reach the server.
  django) exec python -m gunicorn -c django/gunicorn.conf.py ;;
  # Compiles first when needed; then cargo replaces itself with the server, so signals reach it too.
  rust) exec cargo run --release --locked --manifest-path rust/Cargo.toml ;;
  *) echo "usage: scripts/serve.sh <django|rust>" >&2; exit 2 ;;
esac
