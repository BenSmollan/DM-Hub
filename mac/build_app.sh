#!/usr/bin/env bash
# Compile the native DM Copilot app (Swift) and assemble "DM Copilot.app".
#   bash mac/build_app.sh                 → installs into /Applications (or ~/Applications)
#   bash mac/build_app.sh --out DIR       → builds into DIR only (used by the GitHub check)
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$(pwd)"
NAME="DM Copilot"
OUT=""
[ "${1:-}" = "--out" ] && OUT="${2:?--out needs a folder}"

if ! command -v swiftc >/dev/null 2>&1; then
  echo "The Swift compiler isn't installed. Run:  xcode-select --install   then try again." >&2
  exit 4
fi

BUILD="$(mktemp -d)"
APP="$BUILD/$NAME.app"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

echo "▸ Compiling the app"
swiftc -O -swift-version 5 -target "$(uname -m)-apple-macos12.0" \
  -framework Cocoa -framework WebKit \
  mac/app/main.swift -o "$APP/Contents/MacOS/$NAME"

echo "▸ Icon"
ICONSET="$BUILD/AppIcon.iconset"
mkdir -p "$ICONSET"
for s in 16 32 64 128 256 512; do
  sips -z $s $s mac/icon.png --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  d=$((s * 2)); sips -z $d $d mac/icon.png --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/AppIcon.icns"

VERSION="$(git describe --always --dirty 2>/dev/null || echo dev)"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>$NAME</string>
  <key>CFBundleDisplayName</key><string>$NAME</string>
  <key>CFBundleExecutable</key><string>$NAME</string>
  <key>CFBundleIdentifier</key><string>com.dmcopilot.app</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>LSMinimumSystemVersion</key><string>12.0</string>
  <key>LSApplicationCategoryType</key><string>public.app-category.utilities</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSSupportsAutomaticGraphicsSwitching</key><true/>
  <key>NSMicrophoneUsageDescription</key><string>DM Copilot listens to your table to keep the transcript and track the game. Audio stays on this Mac unless you choose a cloud speech provider.</string>
  <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
  <key>NSHumanReadableCopyright</key><string>DM Copilot. SRD content CC-BY-4.0 Wizards of the Coast.</string>
  <key>DMCRepoPath</key><string>$ROOT</string>
</dict>
</plist>
PLIST

# record what was built, so the app can rebuild itself when this code changes (before signing: it's sealed)
shasum mac/app/main.swift mac/build_app.sh mac/icon.png | shasum | cut -c1-16 > "$APP/Contents/Resources/build-hash"

echo "▸ Signing (ad hoc, for this Mac)"
codesign --force --deep --sign - "$APP" >/dev/null
codesign --verify "$APP"

if [ -n "$OUT" ]; then
  mkdir -p "$OUT"; rm -rf "$OUT/$NAME.app"; mv "$APP" "$OUT/"
  echo "Built: $OUT/$NAME.app"
else
  DEST="/Applications"; [ -w "$DEST" ] || DEST="$HOME/Applications"; mkdir -p "$DEST"
  rm -rf "$DEST/$NAME.app"
  mv "$APP" "$DEST/"
  touch "$DEST/$NAME.app"
  echo "Installed: $DEST/$NAME.app"
fi
rm -rf "$BUILD"
