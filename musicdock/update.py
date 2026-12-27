"""从官网检查新版本，官网不可用时再查 Gitee，并下载安装包。"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import shutil
import signal
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from . import __version__
from .config import HOME_DIR


def update_dir() -> Path:
    return HOME_DIR / "updates"

GITEE_OWNER = "akcg"
GITEE_REPO = "MusicDock"
CONTENTS_URL = (
    f"https://gitee.com/api/v5/repos/{GITEE_OWNER}/{GITEE_REPO}/contents/version.json?ref=main"
)
LATEST_RELEASE_URL = f"https://gitee.com/api/v5/repos/{GITEE_OWNER}/{GITEE_REPO}/releases/latest"
SITE_VERSION_URL = "https://www.ak129.cn/musicdock/version.json"
OFFICIAL_SITE = "https://www.ak129.cn/musicdock/"
ALLOWED_HOSTS = {"gitee.com", "foruda.gitee.com", "www.ak129.cn", "ak129.cn"}
USER_AGENT = "MusicDock-Update"


class UpdateError(RuntimeError):
    pass


def parse_version(value: str) -> tuple[int, ...]:
    parts: list[int] = []
    for chunk in str(value or "").strip().lstrip("vV").split("."):
        digits = "".join(ch for ch in chunk if ch.isdigit())
        parts.append(int(digits or 0))
    return tuple(parts or (0,))


def is_newer(remote: str, local: str = __version__) -> bool:
    left = parse_version(remote)
    right = parse_version(local)
    length = max(len(left), len(right))
    left += (0,) * (length - len(left))
    right += (0,) * (length - len(right))
    return left > right


def current_platform() -> str:
    if os.getenv("MUSICDOCK_ANDROID") == "1" or "android" in sys.platform:
        return "android"
    if os.getenv("MUSICDOCK_IOS") == "1" or sys.platform == "ios":
        return "ios"
    if os.getenv("MUSICDOCK_HARMONY") == "1":
        return "harmony"
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform.startswith("linux"):
        return "linux"
    return "other"


def current_macos_arch() -> str:
    machine = platform.machine().lower()
    if machine in {"arm64", "aarch64"}:
        return "arm64"
    return "x86_64"


def current_linux_arch() -> str:
    machine = platform.machine().lower()
    if machine in {"arm64", "aarch64"}:
        return "arm64"
    if machine in {"x86_64", "amd64"}:
        return "x86_64"
    return machine


def _client() -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(30.0, connect=8.0),
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )


def _allowed_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme == "https" and parsed.hostname in ALLOWED_HOSTS


def _decode_contents(payload: dict[str, Any]) -> dict[str, Any]:
    raw = payload.get("content") or ""
    if payload.get("encoding") == "base64":
        text = base64.b64decode(raw).decode("utf-8")
    else:
        text = str(raw)
    data = json.loads(text)
    if not isinstance(data, dict):
        raise UpdateError("版本说明格式不对")
    return data


def _manifest_from_release(payload: dict[str, Any]) -> dict[str, Any]:
    tag = str(payload.get("tag_name") or "").lstrip("vV")
    assets = payload.get("assets") or []
    macos_url = ""
    macos_arm64_url = ""
    macos_x86_64_url = ""
    linux_arm64_url = ""
    linux_x86_64_url = ""
    android_url = ""
    for item in assets:
        name = str(item.get("name") or "")
        url = str(item.get("browser_download_url") or "")
        lower = name.lower()
        if lower.endswith(".zip") and "macos" in lower and "arm64" in lower:
            macos_arm64_url = url
        elif lower.endswith(".zip") and "macos" in lower and ("x86_64" in lower or "intel" in lower):
            macos_x86_64_url = url
        elif lower.endswith(".zip") and "macos" in lower:
            macos_url = url
        elif lower.endswith(".deb") and ("arm64" in lower or "aarch64" in lower):
            linux_arm64_url = url
        elif lower.endswith(".deb") and ("x86_64" in lower or "amd64" in lower or "intel" in lower):
            linux_x86_64_url = url
        elif lower.endswith(".apk"):
            android_url = url
    if not macos_url:
        macos_url = macos_arm64_url or macos_x86_64_url
    return {
        "version": tag,
        "notes": str(payload.get("body") or ""),
        "macos_url": macos_url,
        "macos_arm64_url": macos_arm64_url,
        "macos_x86_64_url": macos_x86_64_url,
        "linux_arm64_url": linux_arm64_url,
        "linux_x86_64_url": linux_x86_64_url,
        "android_url": android_url,
        "macos_sha256": "",
        "macos_arm64_sha256": "",
        "macos_x86_64_sha256": "",
        "linux_arm64_sha256": "",
        "linux_x86_64_sha256": "",
        "android_sha256": "",
    }


def fetch_manifest() -> dict[str, Any]:
    with _client() as client:
        try:
            response = client.get(SITE_VERSION_URL)
            if response.status_code == 200:
                data = response.json()
                if isinstance(data, dict) and str(data.get("version") or "").strip():
                    return data
        except (httpx.HTTPError, json.JSONDecodeError, ValueError):
            pass
        try:
            response = client.get(CONTENTS_URL)
            if response.status_code == 200:
                return _decode_contents(response.json())
        except (httpx.HTTPError, json.JSONDecodeError, UpdateError, ValueError):
            pass
        try:
            response = client.get(LATEST_RELEASE_URL)
            if response.status_code == 200:
                return _manifest_from_release(response.json())
        except (httpx.HTTPError, json.JSONDecodeError, ValueError):
            pass
    raise UpdateError("暂时查不到新版本，请检查网络后重试。")


def package_for(manifest: dict[str, Any], platform: str | None = None) -> dict[str, str]:
    kind = platform or current_platform()
    if kind == "android":
        return {
            "url": str(manifest.get("android_url") or ""),
            "sha256": str(manifest.get("android_sha256") or ""),
            "name": "音乐坞.apk",
        }
    if kind == "macos":
        arch = current_macos_arch()
        url = str(manifest.get(f"macos_{arch}_url") or "")
        sha256 = str(manifest.get(f"macos_{arch}_sha256") or "")
        if not url and arch == "x86_64":
            url = str(manifest.get("macos_url") or "")
            sha256 = str(manifest.get("macos_sha256") or "")
        return {
            "url": url,
            "sha256": sha256,
            "name": f"音乐坞-macOS-{arch}.zip",
        }
    if kind == "linux":
        arch = current_linux_arch()
        return {
            "url": str(manifest.get(f"linux_{arch}_url") or ""),
            "sha256": str(manifest.get(f"linux_{arch}_sha256") or ""),
            "name": f"音乐坞-Linux-{arch}.deb",
        }
    if kind == "windows":
        return {
            "url": str(manifest.get("windows_url") or ""),
            "sha256": str(manifest.get("windows_sha256") or ""),
            "name": "音乐坞-Windows.exe",
        }
    return {"url": "", "sha256": "", "name": ""}


def check_update() -> dict[str, Any]:
    manifest = fetch_manifest()
    remote = str(manifest.get("version") or "").strip()
    if not remote:
        raise UpdateError("还没有可用的版本号")
    package = package_for(manifest)
    newer = is_newer(remote)
    return {
        "current": __version__,
        "latest": remote,
        "newer": newer,
        "notes": str(manifest.get("notes") or ""),
        "platform": current_platform(),
        "url": package["url"],
        "can_install": bool(package["url"]) and current_platform() in {"macos", "linux", "android", "windows"},
    }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_package(url: str, dest: Path, expected_sha256: str = "") -> Path:
    if not _allowed_url(url):
        raise UpdateError("更新地址不是音乐坞的发布地址")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    try:
        with _client() as client:
            with client.stream("GET", url, headers={"Accept": "*/*"}) as response:
                if response.status_code >= 400:
                    raise UpdateError(f"下载失败（{response.status_code}）")
                final_host = urlparse(str(response.url)).hostname
                if final_host not in ALLOWED_HOSTS:
                    raise UpdateError("下载被转到了未知地址，已停止")
                with tmp.open("wb") as handle:
                    for chunk in response.iter_bytes(1024 * 64):
                        handle.write(chunk)
        if tmp.stat().st_size < 1024:
            raise UpdateError("下载到的安装包不完整")
        if expected_sha256 and _sha256(tmp).lower() != expected_sha256.lower():
            raise UpdateError("安装包校验失败，已停止更新")
        tmp.replace(dest)
        return dest
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def macos_app_bundle() -> Path | None:
    exe = Path(sys.executable).resolve()
    if exe.parent.name == "MacOS" and exe.parent.parent.name == "Contents":
        bundle = exe.parent.parent.parent
        if bundle.suffix == ".app":
            return bundle
    return None


def _find_app(root: Path) -> Path:
    if root.suffix == ".app" and root.is_dir():
        return root
    matches = sorted(root.rglob("*.app"))
    for item in matches:
        if item.is_dir() and (item / "Contents" / "MacOS").is_dir():
            return item
    raise UpdateError("安装包里没有找到音乐坞程序")


def _write_macos_helper(pid: int, source: Path, dest: Path) -> Path:
    folder = update_dir()
    folder.mkdir(parents=True, exist_ok=True)
    helper = folder / "apply-macos-update.sh"
    helper.write_text(
        "#!/bin/zsh\n"
        "set -euo pipefail\n"
        f"PID={pid}\n"
        f"SRC={shlex_quote(str(source))}\n"
        f"DEST={shlex_quote(str(dest))}\n"
        "for i in {1..40}; do\n"
        "  if ! kill -0 \"$PID\" 2>/dev/null; then break; fi\n"
        "  sleep 0.25\n"
        "done\n"
        "if kill -0 \"$PID\" 2>/dev/null; then kill \"$PID\" 2>/dev/null || true; sleep 0.6; fi\n"
        "if kill -0 \"$PID\" 2>/dev/null; then kill -9 \"$PID\" 2>/dev/null || true; sleep 0.4; fi\n"
        "BAK=\"${DEST}.bak-update\"\n"
        "rm -rf \"$BAK\"\n"
        "if [[ -d \"$DEST\" ]]; then mv \"$DEST\" \"$BAK\"; fi\n"
        "if ! ditto \"$SRC\" \"$DEST\"; then\n"
        "  rm -rf \"$DEST\"\n"
        "  if [[ -d \"$BAK\" ]]; then mv \"$BAK\" \"$DEST\"; fi\n"
        "  exit 1\n"
        "fi\n"
        "find \"$DEST\" \\( -name '._*' -o -name '.DS_Store' \\) -delete >/dev/null 2>&1 || true\n"
        "xattr -dr com.apple.quarantine \"$DEST\" >/dev/null 2>&1 || true\n"
        "codesign --force --deep --sign - \"$DEST\" >/dev/null 2>&1 || true\n"
        "rm -rf \"$BAK\"\n"
        "open \"$DEST\"\n",
        encoding="utf-8",
    )
    helper.chmod(0o755)
    return helper


def _quit_soon() -> None:
    def _quit() -> None:
        time.sleep(1.2)
        try:
            os.kill(os.getpid(), signal.SIGTERM)
        except OSError:
            os._exit(0)

    threading.Thread(target=_quit, name="MusicDock-UpdateQuit", daemon=True).start()


def apply_macos_update(zip_path: Path) -> dict[str, Any]:
    bundle = macos_app_bundle()
    if bundle is None:
        raise UpdateError("当前不是已安装的 Mac 程序，没法自动替换。请下载安装包后手动打开。")
    if not os.access(bundle.parent, os.W_OK):
        raise UpdateError("程序所在文件夹不能写入，没法自动替换。")
    stage = update_dir() / "macos-stage"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    try:
        subprocess.run(
            ["ditto", "-x", "-k", str(zip_path), str(stage)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.CalledProcessError):
        try:
            with zipfile.ZipFile(zip_path) as archive:
                archive.extractall(stage)
        except zipfile.BadZipFile as exc:
            raise UpdateError("Mac 安装包损坏，没法更新") from exc
    for leftover in stage.rglob("._*"):
        leftover.unlink(missing_ok=True)
    new_app = _find_app(stage)
    helper = _write_macos_helper(os.getpid(), new_app, bundle)
    subprocess.Popen(
        ["/bin/zsh", str(helper)],
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    _quit_soon()
    return {"ok": True, "action": "relaunch", "message": "更新已准备好，音乐坞即将重新打开。"}


def apply_linux_update(deb_path: Path) -> dict[str, Any]:
    installed = Path("/opt/musicdock/MusicDock")
    if not installed.exists():
        raise UpdateError("当前不是已安装的 Linux 程序，没法自动替换。请下载安装包后手动打开。")
    helper = update_dir() / "linux-install.sh"
    helper.write_text(
        "#!/bin/sh\n"
        "set -eu\n"
        f"kill {os.getpid()} >/dev/null 2>&1 || true\n"
        "sleep 1\n"
        "pkexec dpkg -i "
        + shlex_quote(str(deb_path))
        + "\n"
        "nohup /usr/bin/musicdock >/dev/null 2>&1 &\n",
        encoding="utf-8",
    )
    helper.chmod(0o755)
    subprocess.Popen(
        ["/bin/sh", str(helper)],
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    _quit_soon()
    return {"ok": True, "action": "relaunch", "message": "更新已准备好。安装时请输入密码，音乐坞随后会重新打开。"}


def shlex_quote(value: str) -> str:
    return "'" + value.replace("'", "'\"'\"'") + "'"


def apply_windows_update(installer: Path) -> dict[str, Any]:
    if not installer.exists():
        raise UpdateError("Windows 安装包不存在，没法更新")
    subprocess.Popen(
        [str(installer), "/VERYSILENT", "/NORESTART", "/CLOSEAPPLICATIONS"],
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    _quit_soon()
    return {"ok": True, "action": "relaunch", "message": "更新已准备好，音乐坞即将重新打开。"}


def apply_update() -> dict[str, Any]:
    info = check_update()
    if not info["newer"]:
        return {**info, "ok": True, "action": "none", "message": "已经是最新版本。"}
    manifest = fetch_manifest()
    package = package_for(manifest)
    if not package["url"]:
        raise UpdateError("新版本还没有对应的安装包")
    platform = current_platform()
    if platform == "macos":
        zip_path = download_package(package["url"], update_dir() / package["name"], package["sha256"])
        result = apply_macos_update(zip_path)
        return {**info, **result}
    if platform == "linux":
        deb_path = download_package(package["url"], update_dir() / package["name"], package["sha256"])
        result = apply_linux_update(deb_path)
        return {**info, **result}
    if platform == "android":
        apk_path = download_package(package["url"], update_dir() / package["name"], package["sha256"])
        return {
            **info,
            "ok": True,
            "action": "install",
            "path": str(apk_path),
            "message": "新版本已下载，请在系统提示里确认安装。",
        }
    if platform == "windows":
        installer = download_package(package["url"], update_dir() / package["name"], package["sha256"])
        result = apply_windows_update(installer)
        return {**info, **result}
    raise UpdateError("这个系统暂时不能自动更新，请到官网下载安装包。")
