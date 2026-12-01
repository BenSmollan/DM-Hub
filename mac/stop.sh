#!/usr/bin/env bash
# Stops the DM Copilot server (called when you quit the app).
SUPPORT="$HOME/Library/Application Support/DM Copilot"
PIDFILE="$SUPPORT/server.pid"
if [ -f "$PIDFILE" ]; then
  pid=$(cat "$PIDFILE")
  kill "$pid" 2>/dev/null
  for _ in 1 2 3 4 5 6 7 8 9 10; do kill -0 "$pid" 2>/dev/null || break; sleep 0.5; done
  kill -9 "$pid" 2>/dev/null
  rm -f "$PIDFILE"
fi
exit 0
