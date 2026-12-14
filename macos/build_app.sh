#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
SRC="$SCRIPT_DIR/SHiFTCodeFinder.m"
APP_DIR="${APP_DIR:-$HOME/Applications/SHiFT Code Finder.app}"
BIN_OUT="$APP_DIR/Contents/MacOS/SHiFTCodeFinder"
PLIST_OUT="$APP_DIR/Contents/Info.plist"
RESOURCES_DIR="$APP_DIR/Contents/Resources"

mkdir -p "$(dirname "$BIN_OUT")" "$RESOURCES_DIR"

cat > "$PLIST_OUT" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>CFBundleDevelopmentRegion</key>
	<string>en</string>
	<key>CFBundleDisplayName</key>
	<string>SHiFT Code Finder</string>
	<key>CFBundleExecutable</key>
	<string>SHiFTCodeFinder</string>
	<key>CFBundleIconFile</key>
	<string>AppIcon</string>
	<key>CFBundleIdentifier</key>
	<string>com.thepsychdr.shift-code-finder</string>
	<key>CFBundleInfoDictionaryVersion</key>
	<string>6.0</string>
	<key>CFBundleName</key>
	<string>SHiFT Code Finder</string>
	<key>CFBundlePackageType</key>
	<string>APPL</string>
	<key>CFBundleShortVersionString</key>
	<string>1.1.0</string>
	<key>CFBundleVersion</key>
	<string>2</string>
	<key>LSApplicationCategoryType</key>
	<string>public.app-category.games</string>
	<key>LSMinimumSystemVersion</key>
	<string>14.0</string>
	<key>NSHighResolutionCapable</key>
	<true/>
</dict>
</plist>
EOF

# Bundle the Python backend inside Contents/Resources so the .app is self-contained
cp "$REPO_ROOT/shift_codes.py" "$RESOURCES_DIR/shift_codes.py"
cp "$REPO_ROOT/shift_gui.py" "$RESOURCES_DIR/shift_gui.py"
if [[ -f "$SCRIPT_DIR/AppIcon.icns" ]]; then
  cp "$SCRIPT_DIR/AppIcon.icns" "$RESOURCES_DIR/AppIcon.icns"
fi

echo "Compiling $SRC -> $BIN_OUT (arm64, ARC, -Wall -Wextra -Werror)..."
clang \
  -fobjc-arc \
  -O2 \
  -Wall -Wextra -Werror \
  -arch arm64 \
  -mmacosx-version-min=14.0 \
  -framework Cocoa \
  -framework WebKit \
  "$SRC" \
  -o "$BIN_OUT"

IDENTITY="${CODESIGN_IDENTITY:-}"
if [[ -z "$IDENTITY" ]]; then
  IDENTITY="$(security find-identity -v -p codesigning 2>/dev/null | awk -F'"' '/Apple Development:/ {print $2; exit}')"
fi
if [[ -z "$IDENTITY" ]]; then
  IDENTITY="-"
fi

echo "Signing $APP_DIR with identity: $IDENTITY"
codesign --force --deep --sign "$IDENTITY" "$APP_DIR"
codesign --verify --deep --strict --verbose=2 "$APP_DIR"
echo "Done: $APP_DIR"
