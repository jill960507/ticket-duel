#!/usr/bin/env bash
# Load-tests one backend: bench/run.sh <django|rust> <runs>
# Starts and stops the server itself. Deletes all orders in DATABASE_URL. The work is done in bench/run.py.
set -euo pipefail
cd "$(dirname "$0")/.."
exec python bench/run.py "$@"
