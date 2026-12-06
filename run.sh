#!/usr/bin/env bash
set -euo pipefail
if [ ! -d ".venv" ]; then
  python3 -m venv .venv
fi
source .venv/bin/activate
pip install -r requirements.txt
alembic upgrade head
python -m app.cli doctor --offline
python -m app.cli run &
API_PID=$!
trap "kill $API_PID 2>/dev/null || true" EXIT
python -m app.cli ui
