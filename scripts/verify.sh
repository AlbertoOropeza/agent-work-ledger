#!/usr/bin/env bash
# Run: bash scripts/verify.sh
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"
if [ -x .venv/bin/python ]; then PY=.venv/bin/python; fi
PYTHONPATH=src "$PY" -m unittest discover -s tests
"$PY" -m json.tool agent-manifest.json > /dev/null
"$PY" - <<'PY'
import glob, xml.etree.ElementTree as ET
for f in glob.glob("docs/diagrams/*.drawio"):
    ET.parse(f)
print("manifest + diagrams valid")
PY
echo "verify ok"
