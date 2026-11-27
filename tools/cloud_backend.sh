#!/usr/bin/env bash
# Run the back office so the phone can reach it, and print the URL to type into the app's Setup.
# In a GitHub Codespace the URL is https://<codespace>-8000.app.github.dev (port 8000 must be Public).
#   bash tools/cloud_backend.sh
set -euo pipefail
cd "$(dirname "$0")/.."
[ -x .venv/bin/python ] || { echo "Run 'bash tools/cloud_setup.sh' first."; exit 1; }
[ -f backend/.env ] || { echo "backend/.env is missing - run 'bash tools/cloud_setup.sh' first."; exit 1; }

token=$(grep -E '^FC_API_TOKEN=' backend/.env | head -1 | cut -d= -f2- || true)
if [ -z "$token" ]; then
  echo "!! FC_API_TOKEN is empty in backend/.env. With a public URL anyone could upload: set one,"
  echo "   and type the same value into the app's Setup > API token."
fi

if [ -n "${CODESPACE_NAME:-}" ]; then
  url="https://${CODESPACE_NAME}-8000.${GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN:-app.github.dev}"
  echo "Back-office URL for the app's Setup:  $url"
  echo "Job record in a browser:              $url/v1/jobs/<job id>/record?token=<your token>"
  # the port is forwarded once uvicorn listens; then try to make it public
  ( sleep 5
    if gh codespace ports visibility 8000:public -c "$CODESPACE_NAME" >/dev/null 2>&1; then
      echo ">> port 8000 is now Public"
    else
      echo ">> Make port 8000 Public by hand: PORTS tab > right-click 8000 > Port Visibility > Public"
    fi ) &
else
  echo "Not in a Codespace: the phone needs http://<this machine's LAN IP>:8000"
fi

cd backend
exec ../.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
