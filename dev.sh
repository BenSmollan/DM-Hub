#!/usr/bin/env bash
# One-command dev start: backend (FastAPI, :8000) + frontend (Vite, :5173). Ctrl+C stops both.
set -euo pipefail
cd "$(dirname "$0")"

[ -f .env ] || { cp .env.example .env; echo "Created .env from .env.example; add your API keys there."; }

if [ ! -x backend/.venv/bin/python ]; then
  echo "Setting up Python environment…"
  python3 -m venv backend/.venv
  backend/.venv/bin/pip install -q --upgrade pip
  backend/.venv/bin/pip install -q -e "backend[dev]"
fi
if [ ! -d frontend/node_modules ]; then
  echo "Installing frontend packages…"
  (cd frontend && npm install --silent)
fi

trap 'kill 0' EXIT INT TERM
(cd backend && .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port "${DMC_PORT:-8000}" --reload --reload-dir app) &
(cd frontend && npm run dev -- --host 127.0.0.1) &
sleep 2
echo
echo "  DM Copilot →  http://localhost:5173"
echo
wait
