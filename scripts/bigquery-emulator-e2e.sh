#!/usr/bin/env bash
# Optional emulator integration test. Skips cleanly when unavailable.
# Usage: bash scripts/bigquery-emulator-e2e.sh [--require]
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"
if [ -x .venv/bin/python ]; then PY=.venv/bin/python; fi
exec "$PY" scripts/bigquery_emulator_e2e.py "$@"
