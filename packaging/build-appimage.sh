#!/usr/bin/env bash
# Wrap the PyInstaller one-folder build (dist/SwiftFit) in an AppImage.
# Usage: packaging/build-appimage.sh VERSION
set -euo pipefail
VERSION="${1:-1.0.0}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APPDIR="$ROOT/build/SwiftFit.AppDir"
rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/bin"
cp -a "$ROOT/dist/SwiftFit/." "$APPDIR/usr/bin/"
cp "$ROOT/packaging/swiftfit.desktop" "$APPDIR/swiftfit.desktop"
cp "$ROOT/packaging/swiftfit.png" "$APPDIR/swiftfit.png"
cat > "$APPDIR/AppRun" <<'RUN'
#!/bin/sh
HERE="$(dirname "$(readlink -f "$0")")"
exec "$HERE/usr/bin/SwiftFit" "$@"
RUN
chmod +x "$APPDIR/AppRun"
TOOL="$ROOT/build/appimagetool"
if [ ! -x "$TOOL" ]; then
  curl -fsSL -o "$TOOL" "https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage"
  chmod +x "$TOOL"
fi
ARCH=x86_64 "$TOOL" --appimage-extract-and-run "$APPDIR" "$ROOT/dist/SwiftFit-$VERSION-x86_64.AppImage"
