#!/usr/bin/env bash
# Builds "DM Copilot.app" in /Applications (or ~/Applications) and installs everything it needs.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$(pwd)"
NAME="DM Copilot"

echo "Installing DM Copilot from $ROOT"
echo
osascript -e 'quit app "DM Copilot"' >/dev/null 2>&1 || true
bash mac/stop_engines.sh
bash mac/update.sh | sed 's/^STATUS: /▸ /'
bash scripts/setup.sh

echo
if bash mac/build_app.sh; then
  osascript -e 'quit app "DM Copilot"' >/dev/null 2>&1 || true
  echo
  echo "Open DM Copilot from Applications. To keep it in the Dock: right-click its Dock icon → Options → Keep in Dock."
  echo "The first time you start listening, macOS asks to let DM Copilot use the microphone: choose Allow."
  open -R "/Applications/DM Copilot.app" 2>/dev/null || open -R "$HOME/Applications/DM Copilot.app" 2>/dev/null || true
  exit 0
fi
echo
echo "Couldn't build the native app (see above). Installing the simpler launcher instead (opens in a browser window)."
echo "To get the native app later: run  xcode-select --install  then double-click Install DM Copilot again."

DEST="/Applications"
[ -w "$DEST" ] || DEST="$HOME/Applications"
mkdir -p "$DEST"
APP="$DEST/$NAME.app"
TMP="$(mktemp -d)"

# A small AppleScript "stay-open" app: starts the server, reopens the window from the Dock,
# and stops the server when you quit it.
cat > "$TMP/app.applescript" <<APPLESCRIPT
property launcher : "$ROOT/mac/launch.sh"
property stopper : "$ROOT/mac/stop.sh"

on run
	do shell script "/bin/bash " & quoted form of launcher & " >/dev/null 2>&1 &"
end run

on reopen
	do shell script "/bin/bash " & quoted form of launcher & " --open-only >/dev/null 2>&1 &"
end reopen

on quit
	try
		do shell script "/bin/bash " & quoted form of stopper
	end try
	continue quit
end quit
APPLESCRIPT

rm -rf "$APP"
osacompile -s -o "$APP" "$TMP/app.applescript"

# Icon
ICONSET="$TMP/icon.iconset"
mkdir -p "$ICONSET"
for s in 16 32 64 128 256 512; do
  sips -z $s $s mac/icon.png --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  d=$((s * 2)); sips -z $d $d mac/icon.png --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/applet.icns"

# Name it properly in the Dock and menu bar
PLIST="$APP/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleName $NAME" "$PLIST" 2>/dev/null || /usr/libexec/PlistBuddy -c "Add :CFBundleName string $NAME" "$PLIST"
/usr/libexec/PlistBuddy -c "Add :CFBundleDisplayName string $NAME" "$PLIST" 2>/dev/null || true
/usr/libexec/PlistBuddy -c "Set :CFBundleIdentifier com.dmcopilot.app" "$PLIST" 2>/dev/null || /usr/libexec/PlistBuddy -c "Add :CFBundleIdentifier string com.dmcopilot.app" "$PLIST"
touch "$APP"
rm -rf "$TMP"

echo
echo "Installed: $APP"
echo "Open it now from Applications. To keep it in the Dock: right-click its Dock icon → Options → Keep in Dock."
open -R "$APP" 2>/dev/null || true
