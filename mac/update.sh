#!/usr/bin/env bash
# Bring this folder up to date with GitHub (used by the app at start-up and by the installer).
# Your data/ folder and .env (API keys) are never touched: git ignores them.
# Prints "STATUS: …" lines for the app's splash screen, and "UPDATED" when new code arrived.
set -uo pipefail
cd "$(dirname "$0")/.."
[ -d .git ] || exit 0
[ "${DMC_NO_UPDATE:-0}" = "1" ] && exit 0

echo "STATUS: Checking for updates…"
if ! GIT_TERMINAL_PROMPT=0 git -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=8 fetch -q origin main 2>&1; then
  echo "update skipped: couldn't reach GitHub (offline?)"
  exit 0
fi
git merge-base --is-ancestor origin/main HEAD 2>/dev/null && exit 0   # nothing new on GitHub

merge() { git merge --ff-only -q origin/main >/dev/null 2>&1; }
if ! merge; then
  # npm rewrites its lock file during setup; that copy is never wanted, so drop it and retry
  git checkout -q -- frontend/package-lock.json 2>/dev/null || true
  if ! merge; then
    # anything else edited in this folder is set aside (recoverable with: git stash list / git stash pop)
    if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
      git stash push -q -m "set aside by DM Copilot update $(date '+%Y-%m-%d %H:%M')" && \
        echo "STATUS: Set aside local edits (git stash) to update"
    fi
    if ! merge; then
      echo "update skipped: this folder's history differs from GitHub's"
      exit 0
    fi
  fi
fi
echo "STATUS: Updated to the latest version"
echo "UPDATED"
