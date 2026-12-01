#!/usr/bin/env bash
# Started by DM Copilot.app. Updates (if online), makes sure everything is installed, starts the
# server in the background if it isn't running, and opens the app window.
#   --open-only   just open the window (Dock icon clicked again)
set -uo pipefail
cd "$(dirname "$0")/.."
ROOT="$(pwd)"
PORT="${DMC_APP_PORT:-8765}"
URL="http://127.0.0.1:$PORT"
SUPPORT="$HOME/Library/Application Support/DM Copilot"
LOG="$HOME/Library/Logs/DM Copilot.log"
PIDFILE="$SUPPORT/server.pid"
mkdir -p "$SUPPORT" "$(dirname "$LOG")"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH"

notify() { command -v osascript >/dev/null && osascript -e "display notification \"$1\" with title \"DM Copilot\"" >/dev/null 2>&1 || true; }
fail() {
  echo "$(date) ERROR: $1" >> "$LOG"
  command -v osascript >/dev/null && osascript -e "display alert \"DM Copilot couldn't start\" message \"$1

Details are in ~/Library/Logs/DM Copilot.log\" as critical" >/dev/null 2>&1
  exit 1
}
running() { curl -fsS -m 2 "$URL/api/status" >/dev/null 2>&1; }

open_window() {
  # Chrome or Edge in app mode gives a clean window with its own Dock icon; otherwise the default browser.
  for b in "Google Chrome" "Microsoft Edge" "Brave Browser" "Chromium"; do
    if [ -d "/Applications/$b.app" ] || [ -d "$HOME/Applications/$b.app" ]; then
      open -na "$b" --args --app="$URL" --user-data-dir="$SUPPORT/window-profile" \
        --no-first-run --no-default-browser-check >/dev/null 2>&1 && return
    fi
  done
  if command -v open >/dev/null; then open "$URL"; elif command -v xdg-open >/dev/null; then xdg-open "$URL"; fi
}

if [ "${1:-}" = "--open-only" ] && running; then open_window; exit 0; fi
if running; then open_window; exit 0; fi

echo "=== $(date) starting" >> "$LOG"

# --- update from GitHub (fast-forward only; never touches your data or .env) -------------------
if [ -d .git ] && [ "${DMC_NO_UPDATE:-0}" != "1" ]; then
  before=$(git rev-parse HEAD 2>/dev/null)
  if GIT_TERMINAL_PROMPT=0 git -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=8 fetch -q origin main >> "$LOG" 2>&1 \
     && git merge --ff-only -q origin/main >> "$LOG" 2>&1; then
    [ "$before" != "$(git rev-parse HEAD)" ] && notify "Updated to the latest version"
  else
    echo "update skipped (offline or local changes)" >> "$LOG"
  fi
fi

# --- install / rebuild what changed (quick when nothing did) ---------------------------------
if [ ! -x backend/.venv/bin/python ] || [ ! -f frontend/dist/index.html ]; then
  notify "First start: setting up (a few minutes)…"
fi
bash scripts/setup.sh >> "$LOG" 2>&1 || fail "Setup failed. If it mentions Node.js, install it from nodejs.org and try again."

# --- start the server ----------------------------------------------------------------------
cd backend
DMC_PORT="$PORT" nohup .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT" \
  >> "$LOG" 2>&1 < /dev/null &
echo $! > "$PIDFILE"
cd "$ROOT"
for _ in $(seq 1 90); do
  running && break
  kill -0 "$(cat "$PIDFILE")" 2>/dev/null || fail "The server stopped while starting."
  sleep 1
done
running || fail "The server didn't answer within 90 seconds."
open_window
