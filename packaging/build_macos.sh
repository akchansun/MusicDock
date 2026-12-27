#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="$ROOT/.venv/bin/python"
VERSION="$("$PY" -c 'import musicdock; print(musicdock.__version__)')"
ARCH="$(uname -m)"
APP="$ROOT/dist/MusicDock.app"
DMG="$ROOT/dist/MusicDock-${VERSION}-macOS-${ARCH}.dmg"
ZIP="$ROOT/dist/MusicDock-${VERSION}-macOS-${ARCH}.zip"

echo "==> 生成图标"
"$PY" "$ROOT/packaging/render_mac_icon.py"

echo "==> PyInstaller 打包"
cd "$ROOT"
"$PY" -m PyInstaller --noconfirm --clean \
  --distpath "$ROOT/dist" --workpath "$ROOT/build/pyinstaller" \
  "$ROOT/packaging/MusicDock-macOS-App.spec"

echo "==> ad-hoc 签名"
codesign --force --deep --sign - "$APP"
codesign --verify --deep --strict "$APP"

echo "==> 生成 DMG"
STAGE="$(mktemp -d)"
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
rm -f "$DMG"
hdiutil create -volname "MusicDock ${VERSION}" -srcfolder "$STAGE" \
  -ov -format UDZO "$DMG" >/dev/null
rm -rf "$STAGE"

echo "==> 生成 ZIP"
rm -f "$ZIP"
ditto -c -k --keepParent "$APP" "$ZIP"

echo
echo "完成："
du -sh "$APP" "$DMG" "$ZIP"
