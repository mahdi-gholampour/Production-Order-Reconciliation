#!/usr/bin/env bash
set -euo pipefail

export TZ=UTC PYTHONUTF8=1
python3.12 -m venv .venv
if [ -f requirements-dev.lock ]; then
  .venv/bin/python -m pip install -r requirements-dev.lock
else
  .venv/bin/python -m pip install \
    Flask==3.1.3 jsonschema==4.26.0 pytest==9.2.0 playwright==1.65.3
fi

if [ -n "${RECONCILIATION_BROWSER_EXECUTABLE:-}" ]; then
  "$RECONCILIATION_BROWSER_EXECUTABLE" --version
elif chromium --version >/dev/null 2>&1; then
  chromium --version
else
  .venv/bin/python -m playwright install chromium
fi
