#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${ROOT}/.venv/bin/python"
if [[ ! -x "$PY" ]]; then
  PY="$(command -v python3)"
fi
VERSION="$("$PY" -c 'import musicdock; print(musicdock.__version__)')"
HOST_ARCH="$(uname -m)"
case "$HOST_ARCH" in
  x86_64|amd64) DEB_ARCH="amd64"; PKG_ARCH="x86_64" ;;
  aarch64|arm64) DEB_ARCH="arm64"; PKG_ARCH="arm64" ;;
  *)
    echo "暂不支持这个芯片架构：$HOST_ARCH" >&2
    exit 1
    ;;
esac

APP_SRC="${1:-$ROOT/dist/MusicDock}"
WORKDIR="$ROOT/build/linux-deb-${DEB_ARCH}"
DEB="$ROOT/dist/MusicDock-${VERSION}-linux-${PKG_ARCH}.deb"
USER_DEB="$ROOT/dist/音乐坞-${VERSION}-Linux-$([[ "$PKG_ARCH" == "arm64" ]] && echo "ARM" || echo "x86_64").deb"

if [[ ! -x "$APP_SRC/MusicDock" ]]; then
  echo "找不到 Linux 桌面程序：$APP_SRC/MusicDock" >&2
  exit 1
fi

rm -rf "$WORKDIR"
mkdir -p \
  "$WORKDIR/DEBIAN" \
  "$WORKDIR/opt/musicdock" \
  "$WORKDIR/usr/bin" \
  "$WORKDIR/usr/share/applications" \
  "$WORKDIR/usr/share/icons/hicolor/256x256/apps" \
  "$ROOT/dist"

cp -a "$APP_SRC/." "$WORKDIR/opt/musicdock/"
chmod 755 "$WORKDIR/opt/musicdock/MusicDock"
install -m 755 "$ROOT/packaging/linux/musicdock" "$WORKDIR/usr/bin/musicdock"
install -m 644 "$ROOT/packaging/linux/musicdock.desktop" "$WORKDIR/usr/share/applications/musicdock.desktop"
install -m 644 "$ROOT/packaging/musicdock.png" "$WORKDIR/usr/share/icons/hicolor/256x256/apps/musicdock.png"

INSTALLED_KB="$(du -sk "$WORKDIR/opt" "$WORKDIR/usr" | awk '{sum += $1} END {print sum}')"
cat > "$WORKDIR/DEBIAN/control" <<EOF
Package: musicdock
Version: ${VERSION}
Section: sound
Priority: optional
Architecture: ${DEB_ARCH}
Installed-Size: ${INSTALLED_KB}
Depends: libgtk-3-0, libwebkit2gtk-4.1-0 | libwebkit2gtk-4.0-37, libgirepository-1.0-1, gir1.2-gtk-3.0, gir1.2-webkit2-4.1 | gir1.2-webkit2-4.0
Maintainer: MusicDock
Description: 音乐坞
 本地音乐搜索、播放与下载。适用于 Linux 和国产桌面系统。
EOF

cat > "$WORKDIR/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -q /usr/share/icons/hicolor || true
fi
exit 0
EOF
chmod 755 "$WORKDIR/DEBIAN/postinst"

rm -f "$DEB" "$USER_DEB"
dpkg-deb --build --root-owner-group "$WORKDIR" "$DEB"
cp "$DEB" "$USER_DEB"

echo
echo "完成："
ls -lh "$DEB" "$USER_DEB"
