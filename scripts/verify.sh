#!/usr/bin/env bash
set -euo pipefail

python - <<'PY'
import sys
if sys.version_info < (3, 12):
    raise SystemExit(f"MESA requires Python 3.12 or newer; detected {sys.version.split()[0]}")
PY

python -m pip install -e ".[test]" -r infra/requirements.txt
python -m pytest
python infra/app.py

echo "MESA tests and CDK synthesis completed. No AWS deployment was performed."
