#!/usr/bin/env bash
# Builds "DM Copilot.app" in /Applications (or ~/Applications) and installs everything it needs.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$(pwd)"
NAME="DM Copilot"

echo "Installing DM Copilot from $ROOT"
echo
bash scripts/setup.sh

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
