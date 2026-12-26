#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="$ROOT/.venv/bin/python"
VERSION="$("$PY" -c 'import musicdock; print(musicdock.__version__)')"
ARCH="${1:-$(uname -m)}"
APP_SRC="${2:-$ROOT/dist/MusicDock.app}"
WORKDIR="$ROOT/build/macos-pkg-${ARCH}"
PAYLOAD="$WORKDIR/payload"
SCRIPTS="$WORKDIR/scripts"
COMPONENT="$WORKDIR/音乐坞-component.pkg"
DIST_XML="$WORKDIR/Distribution.xml"
PKG="$ROOT/dist/MusicDock-${VERSION}-macOS-${ARCH}.pkg"
ZIP="$ROOT/dist/MusicDock-${VERSION}-macOS-${ARCH}.zip"
USER_PKG="$ROOT/dist/音乐坞-${VERSION}-$([[ "$ARCH" == "arm64" ]] && echo "M芯片" || echo "Intel").pkg"

if [[ ! -d "$APP_SRC" ]]; then
  echo "找不到应用程序：$APP_SRC" >&2
  exit 1
fi

BIN="$APP_SRC/Contents/MacOS/MusicDock"
FILE_ARCH="$(file -b "$BIN")"
if [[ "$ARCH" == "arm64" && "$FILE_ARCH" != *"arm64"* ]]; then
  echo "这个应用程序不是 M 芯片版本：$FILE_ARCH" >&2
  exit 1
fi
if [[ "$ARCH" == "x86_64" && "$FILE_ARCH" != *"x86_64"* ]]; then
  echo "这个应用程序不是 Intel 版本：$FILE_ARCH" >&2
  exit 1
fi

rm -rf "$WORKDIR"
mkdir -p "$PAYLOAD" "$SCRIPTS" "$ROOT/dist"

echo "==> 准备安装内容"
ditto "$APP_SRC" "$PAYLOAD/音乐坞.app"
find "$PAYLOAD/音乐坞.app" \( -name '._*' -o -name '.DS_Store' \) -delete
xattr -cr "$PAYLOAD/音乐坞.app" >/dev/null 2>&1 || true
codesign --force --deep --sign - "$PAYLOAD/音乐坞.app"
codesign --verify --deep --strict "$PAYLOAD/音乐坞.app"

cp "$ROOT/packaging/macos-installer/preinstall" "$SCRIPTS/preinstall"
cp "$ROOT/packaging/macos-installer/postinstall" "$SCRIPTS/postinstall"
sed -i '' "s/__MUSICDOCK_ARCH__/${ARCH}/" "$SCRIPTS/preinstall"
chmod 755 "$SCRIPTS/preinstall" "$SCRIPTS/postinstall"

echo "==> 生成组件包"
COMPONENT_PLIST="$WORKDIR/component.plist"
pkgbuild --analyze --root "$PAYLOAD" "$COMPONENT_PLIST"
"$PY" - "$COMPONENT_PLIST" <<'PY'
import plistlib
import sys
from pathlib import Path

path = Path(sys.argv[1])
items = plistlib.loads(path.read_bytes())
for item in items:
    # 禁止系统把新程序挪到旧的 MusicDock 位置，否则会装不到“应用程序”。
    item["BundleIsRelocatable"] = False
    item["BundleIsVersionChecked"] = False
    item["BundleOverwriteAction"] = "upgrade"
path.write_bytes(plistlib.dumps(items))
PY
pkgbuild \
  --root "$PAYLOAD" \
  --install-location /Applications \
  --scripts "$SCRIPTS" \
  --identifier com.ruic.musicdock \
  --version "$VERSION" \
  --ownership recommended \
  --component-plist "$COMPONENT_PLIST" \
  "$COMPONENT"

cat > "$DIST_XML" <<EOF
<?xml version="1.0" encoding="utf-8"?>
<installer-gui-script minSpecVersion="2">
  <title>音乐坞 ${VERSION}</title>
  <welcome file="welcome.html" mime-type="text/html"/>
  <conclusion file="conclusion.html" mime-type="text/html"/>
  <options customize="never" require-scripts="false" hostArchitectures="${ARCH}"/>
  <domains enable_anywhere="false" enable_currentUserHome="false" enable_localSystem="true"/>
  <choices-outline>
    <line choice="default"/>
  </choices-outline>
  <choice id="default" title="音乐坞">
    <pkg-ref id="com.ruic.musicdock"/>
  </choice>
  <pkg-ref id="com.ruic.musicdock" version="${VERSION}" auth="root">音乐坞-component.pkg</pkg-ref>
</installer-gui-script>
EOF

cp "$ROOT/packaging/macos-installer/welcome.html" "$WORKDIR/welcome.html"
cp "$ROOT/packaging/macos-installer/conclusion.html" "$WORKDIR/conclusion.html"

echo "==> 生成安装包"
rm -f "$PKG" "$USER_PKG"
productbuild \
  --distribution "$DIST_XML" \
  --package-path "$WORKDIR" \
  --resources "$WORKDIR" \
  "$PKG"
cp "$PKG" "$USER_PKG"

echo "==> 生成自动更新用压缩包"
STAGE="$(mktemp -d)"
ditto "$PAYLOAD/音乐坞.app" "$STAGE/音乐坞.app"
rm -f "$ZIP"
COPYFILE_DISABLE=1 ditto -c -k --norsrc --noextattr --keepParent "$STAGE/音乐坞.app" "$ZIP"
rm -rf "$STAGE"

echo
echo "完成："
ls -lh "$PKG" "$USER_PKG" "$ZIP"
