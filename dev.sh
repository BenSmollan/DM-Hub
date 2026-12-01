#!/usr/bin/env bash
# Developer start: backend (hot reload, :8000) + UI dev server (:5173). Ctrl+C stops both.
# Most people should use the Mac app instead: double-click "Install DM Copilot.command" once.
set -euo pipefail
cd "$(dirname "$0")"
bash scripts/setup.sh
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
trap 'kill 0' EXIT INT TERM
(cd backend && .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port "${DMC_PORT:-8000}" --reload --reload-dir app) &
(cd frontend && npm run dev -- --host 127.0.0.1) &
sleep 3
echo
echo "  DM Copilot (dev) →  http://localhost:5173"
echo
wait
