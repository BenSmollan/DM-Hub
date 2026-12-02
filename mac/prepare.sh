#!/usr/bin/env bash
# Update from GitHub (fast-forward only) and install/rebuild whatever changed.
# Used by the DM Copilot app at start-up. Lines starting "STATUS:" are shown on the app's splash screen.
set -uo pipefail
cd "$(dirname "$0")/.."
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH"

if [ -d .git ] && [ "${DMC_NO_UPDATE:-0}" != "1" ]; then
  echo "STATUS: Checking for updates…"
  before=$(git rev-parse HEAD 2>/dev/null)
  if GIT_TERMINAL_PROMPT=0 git -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=8 fetch -q origin main 2>&1 \
     && git merge --ff-only -q origin/main 2>&1; then
    if [ "$before" != "$(git rev-parse HEAD)" ]; then
      echo "STATUS: Updated to the latest version"
      echo "UPDATED"
    fi
  else
    echo "update skipped (offline or local changes)"
  fi
fi

if [ ! -x backend/.venv/bin/python ] || [ ! -f frontend/dist/index.html ]; then
  echo "STATUS: First start: setting up (this takes a few minutes, once)…"
else
  echo "STATUS: Getting ready…"
fi
bash scripts/setup.sh 2>&1 | sed -u 's/^\x1b\[1m▸ \(.*\)\x1b\[0m$/STATUS: \1/'
rc="${PIPESTATUS[0]}"

# Rebuild the app itself when its code changed (it switches over next time it opens)
APP="${DMC_APP_PATH:-}"
if [ "$rc" = "0" ] && [ -n "$APP" ] && [ -d "$APP" ] && command -v swiftc >/dev/null 2>&1; then
  want=$(shasum mac/app/main.swift mac/build_app.sh mac/icon.png | shasum | cut -c1-16)
  have=$(cat "$APP/Contents/Resources/build-hash" 2>/dev/null || true)
  if [ "$want" != "$have" ]; then
    echo "STATUS: Updating the app…"
    tmp="$(mktemp -d)"
    if bash mac/build_app.sh --out "$tmp" && [ -d "$tmp/DM Copilot.app" ]; then
      rm -rf "$APP" && mv "$tmp/DM Copilot.app" "$APP" && echo "APP_REBUILT"
    else
      echo "app rebuild failed; keeping the current one"
    fi
    rm -rf "$tmp"
  fi
fi
exit "$rc"
