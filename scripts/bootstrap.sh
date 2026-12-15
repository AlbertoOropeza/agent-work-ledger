#!/usr/bin/env bash
# Idempotent bootstrap. Run: bash scripts/bootstrap.sh
set -euo pipefail
cd "$(dirname "$0")/.."
python3 - <<'PY'
import sys
assert sys.version_info >= (3, 11), f"Python >=3.11 required, got {sys.version}"
print("python", sys.version.split()[0], "ok")
PY
if [ ! -x .venv/bin/python ]; then python3 -m venv .venv; fi
.venv/bin/python -m pip install -q -e .
.venv/bin/ledger init
.venv/bin/ledger doctor
echo "Next steps:"
echo "  .venv/bin/ledger task-create \"My task\""
echo "  Copy examples/claude-code-settings.json hooks into Claude Code settings"
echo "  Read AGENTS.md"
