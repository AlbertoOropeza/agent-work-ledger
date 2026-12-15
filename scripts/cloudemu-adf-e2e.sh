#!/usr/bin/env bash
# Optional emulator integration test. Skips cleanly when unavailable.
# Usage: bash scripts/cloudemu-adf-e2e.sh [--require]
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"
if [ -x .venv/bin/python ]; then PY=.venv/bin/python; fi
exec "$PY" scripts/cloudemu_adf_e2e.py "$@"
