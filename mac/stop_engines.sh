#!/usr/bin/env bash
# Stop any DM Copilot engine still running in the background (left over from an older version, the old
# browser-window launcher, or a crash), so the app always starts the current code. Only touches processes
# that are DM Copilot engines (uvicorn running app.main:app); nothing else on the port is killed.
PORT="${1:-8765}"
pids=$(lsof -ti "tcp:$PORT" -sTCP:LISTEN 2>/dev/null; pgrep -f "uvicorn app.main:app.*--port $PORT" 2>/dev/null)
for p in $(echo "$pids" | sort -u); do
  if ps -o command= -p "$p" 2>/dev/null | grep -q "app.main:app"; then
    echo "stopping leftover engine (pid $p)"
    kill "$p" 2>/dev/null
  fi
done
for _ in 1 2 3 4 5 6 7 8 9 10; do
  lsof -ti "tcp:$PORT" -sTCP:LISTEN >/dev/null 2>&1 || exit 0
  sleep 0.5
done
for p in $(lsof -ti "tcp:$PORT" -sTCP:LISTEN 2>/dev/null); do
  ps -o command= -p "$p" 2>/dev/null | grep -q "app.main:app" && kill -9 "$p" 2>/dev/null
done
exit 0
