#!/usr/bin/env bash
# One-time setup in a GitHub Codespace (or any Linux/macOS machine): Python env + backend tests.
#   bash tools/cloud_setup.sh
set -euo pipefail
cd "$(dirname "$0")/.."

PY=${PYTHON:-python3}
"$PY" -c 'import sys; assert sys.version_info >= (3, 11), sys.version' \
  || { echo "need Python 3.11 or newer (found: $("$PY" --version 2>&1))"; exit 1; }

[ -d .venv ] || "$PY" -m venv .venv
.venv/bin/python -m pip install -q --upgrade pip
.venv/bin/python -m pip install -q -r backend/requirements.txt

chmod +x android/gradlew tools/*.sh   # git keeps the executable bit, GitHub Actions needs it

if [ ! -f backend/.env ]; then
  cp backend/.env.example backend/.env
  echo "Created backend/.env - open it and fill in FC_API_KEY, FC_MODEL, the prices and FC_API_TOKEN."
fi

(cd backend && ../.venv/bin/python -m pytest -q)

echo
echo "Setup done. Next:"
echo "  1. edit backend/.env"
echo "  2. .venv/bin/python tools/smoke_provider.py      # proves the Gemini key and model work"
echo "  3. bash tools/cloud_backend.sh                   # runs the back office for the phone"
