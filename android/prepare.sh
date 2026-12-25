#!/bin/zsh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APP="$ROOT/android/app/src/main"
rm -rf "$APP/python/musicdock" "$APP/assets/web"
mkdir -p "$APP/python" "$APP/assets"
cp -R "$ROOT/musicdock" "$APP/python/musicdock"
cp -R "$ROOT/web" "$APP/assets/web"
find "$APP/python/musicdock" -name '__pycache__' -type d -prune -exec rm -rf {} +
echo "已准备安卓界面和后端"
