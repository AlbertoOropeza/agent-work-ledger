#!/usr/bin/env bash
# Run: bash scripts/e2e.sh  (no network, no real credentials)
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"
if [ -x .venv/bin/python ]; then PY=.venv/bin/python; fi
PYTHONPATH=src "$PY" -m unittest tests.test_e2e -v
