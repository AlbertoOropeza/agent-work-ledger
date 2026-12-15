#!/usr/bin/env bash
# Optional MiniLake integration test. Skips cleanly when MiniLake or the
# Databricks CLI is unavailable. See docs/emulator-testing.md.
# Usage: bash scripts/minilake-e2e.sh [--require]
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"
if [ -x .venv/bin/python ]; then PY=.venv/bin/python; fi
exec "$PY" scripts/minilake_e2e.py "$@"
