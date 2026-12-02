#!/usr/bin/env bash
# Install or update everything DM Copilot needs. Safe to run any time: steps whose inputs
# haven't changed since the last run are skipped, so this is fast after the first time.
#   - Python 3.12 environment via uv (downloaded automatically; doesn't touch your system Python)
#   - Python packages (backend/pyproject.toml)
#   - UI packages and production build (frontend/)
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$(pwd)"
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
# Node installed with nvm/volta/fnm isn't on the PATH of apps started from the Dock
for d in "$HOME"/.nvm/versions/node/*/bin "$HOME/.volta/bin" "$HOME/.fnm/aliases/default/bin"; do
  [ -d "$d" ] && PATH="$d:$PATH"
done
export PATH

say() { printf '\033[1m▸ %s\033[0m\n' "$*"; }
sha() { if command -v shasum >/dev/null 2>&1; then shasum; else sha1sum; fi | cut -c1-16; }
hash_of() { cat "$@" 2>/dev/null | sha; }
STAMP="$ROOT/data/.setup"
mkdir -p "$STAMP"

# --- Python ------------------------------------------------------------------------------
if ! command -v uv >/dev/null 2>&1; then
  say "Installing uv (Python package manager, one time)"
  curl -LsSf https://astral.sh/uv/install.sh | sh >/dev/null
  export PATH="$HOME/.local/bin:$PATH"
fi
PY="$ROOT/backend/.venv/bin/python"
if [ ! -x "$PY" ] || ! "$PY" -c 'import sys; sys.exit(0 if (3, 11) <= sys.version_info[:2] <= (3, 13) else 1)' 2>/dev/null; then
  say "Creating the Python 3.12 environment (one time)"
  rm -rf "$ROOT/backend/.venv"
  uv venv -q --python 3.12 "$ROOT/backend/.venv"
  rm -f "$STAMP/python"
fi
H=$(hash_of backend/pyproject.toml)
if [ "$(cat "$STAMP/python" 2>/dev/null)" != "$H" ]; then
  say "Installing Python packages (first time takes a few minutes)"
  uv pip install -q --python "$PY" -e "backend[dev]"
  echo "$H" > "$STAMP/python"
fi

# --- UI ------------------------------------------------------------------------------------
if ! command -v npm >/dev/null 2>&1; then
  echo "Node.js is needed to build the app's screens. Install it from https://nodejs.org (LTS), then run this again." >&2
  exit 3
fi
H=$(hash_of frontend/package.json frontend/package-lock.json)
if [ "$(cat "$STAMP/node" 2>/dev/null)" != "$H" ] || [ ! -d frontend/node_modules ]; then
  say "Installing UI packages"
  # "ci" installs exactly what the lock file says and never rewrites it (so updates can't be blocked by it)
  (cd frontend && { [ -f package-lock.json ] && npm ci --silent --no-audit --no-fund || npm install --silent --no-audit --no-fund; })
  echo "$H" > "$STAMP/node"
fi
H=$(find frontend/src frontend/index.html frontend/vite.config.ts -type f -print0 | sort -z | xargs -0 cat | sha)
if [ "$(cat "$STAMP/ui" 2>/dev/null)" != "$H" ] || [ ! -f frontend/dist/index.html ]; then
  say "Building the app's screens"
  (cd frontend && npx --no-install vite build --logLevel error)
  echo "$H" > "$STAMP/ui"
fi

[ -f .env ] || { cp .env.example .env; say "Created .env: add your API keys there (optional)"; }
say "Ready"
