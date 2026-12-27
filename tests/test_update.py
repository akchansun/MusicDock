import base64
import json
from pathlib import Path

from fastapi.testclient import TestClient

from musicdock.api import create_app
from musicdock.update import is_newer, parse_version, package_for


def test_version_compare():
    assert parse_version("v1.2.4") == (1, 2, 4)
    assert is_newer("1.2.4", "1.2.3")
    assert is_newer("1.2.10", "1.2.9")
    assert not is_newer("1.2.3", "1.2.3")
    assert not is_newer("1.2.3", "1.2.4")


def test_package_for_platforms(monkeypatch):
    manifest = {
        "macos_url": "https://gitee.com/akcg/MusicDock/releases/download/v1.2.4/mac.zip",
        "macos_arm64_url": "https://gitee.com/akcg/MusicDock/releases/download/v1.2.5/MusicDock-1.2.5-macOS-arm64.zip",
        "macos_x86_64_url": "https://gitee.com/akcg/MusicDock/releases/download/v1.2.5/MusicDock-1.2.5-macOS-x86_64.zip",
        "android_url": "https://gitee.com/akcg/MusicDock/releases/download/v1.2.4/app.apk",
        "windows_url": "https://www.ak129.cn/musicdock/download/MusicDock-1.2.6-Windows.exe",
        "linux_arm64_url": "https://gitee.com/akcg/MusicDock/releases/download/v1.2.5/MusicDock-1.2.5-linux-arm64.deb",
        "linux_x86_64_url": "https://gitee.com/akcg/MusicDock/releases/download/v1.2.5/MusicDock-1.2.5-linux-x86_64.deb",
        "macos_sha256": "abc",
        "macos_arm64_sha256": "arm",
        "macos_x86_64_sha256": "intel",
        "linux_arm64_sha256": "linuxarm",
        "linux_x86_64_sha256": "linux64",
        "android_sha256": "def",
        "windows_sha256": "win",
    }
    monkeypatch.setattr("musicdock.update.current_macos_arch", lambda: "arm64")
    mac = package_for(manifest, "macos")
    phone = package_for(manifest, "android")
    assert mac["url"].endswith("arm64.zip")
    assert mac["sha256"] == "arm"
    assert phone["url"].endswith("app.apk")
    monkeypatch.setattr("musicdock.update.current_macos_arch", lambda: "x86_64")
    intel = package_for(manifest, "macos")
    assert intel["url"].endswith("x86_64.zip")
    assert intel["sha256"] == "intel"
    monkeypatch.setattr("musicdock.update.current_linux_arch", lambda: "arm64")
    linux_arm = package_for(manifest, "linux")
    assert linux_arm["url"].endswith("linux-arm64.deb")
    assert linux_arm["sha256"] == "linuxarm"
    monkeypatch.setattr("musicdock.update.current_linux_arch", lambda: "x86_64")
    linux_intel = package_for(manifest, "linux")
    assert linux_intel["url"].endswith("linux-x86_64.deb")
    assert linux_intel["sha256"] == "linux64"
    windows = package_for(manifest, "windows")
    assert windows["url"].endswith("MusicDock-1.2.6-Windows.exe")
    assert windows["sha256"] == "win"


def test_update_check_reports_newer(monkeypatch):
    monkeypatch.setattr(
        "musicdock.api.check_update",
        lambda: {
            "current": "1.2.3",
            "latest": "1.2.4",
            "newer": True,
            "notes": "自动更新",
            "platform": "macos",
            "url": "https://gitee.com/akcg/MusicDock/releases/download/v1.2.4/mac.zip",
            "can_install": True,
        },
    )
    app = create_app()
    with TestClient(app) as client:
        payload = client.get("/api/update").json()
    assert payload["newer"] is True
    assert payload["latest"] == "1.2.4"


def test_decode_gitee_contents():
    from musicdock.update import _decode_contents

    body = {"version": "1.2.4", "notes": "ok"}
    encoded = base64.b64encode(json.dumps(body).encode("utf-8")).decode("ascii")
    assert _decode_contents({"encoding": "base64", "content": encoded})["version"] == "1.2.4"


def test_allows_official_site_download():
    from musicdock.update import _allowed_url

    assert _allowed_url("https://www.ak129.cn/musicdock/download/MusicDock-1.2.5.apk")
    assert _allowed_url("https://gitee.com/akcg/MusicDock/releases/download/v1.2.5/MusicDock-1.2.5.apk")
    assert not _allowed_url("https://example.com/app.zip")


def test_macos_helper_keeps_chinese_app_path(tmp_path: Path, monkeypatch):
    from musicdock.update import _write_macos_helper

    monkeypatch.setattr("musicdock.update.update_dir", lambda: tmp_path)
    source = tmp_path / "macos-stage" / "音乐坞.app"
    dest = Path("/Applications/音乐坞.app")
    helper = _write_macos_helper(123, source, dest)
    text = helper.read_text(encoding="utf-8")
    assert "音乐坞.app" in text
    assert "\\u97f3" not in text
    assert str(source) in text
    assert str(dest) in text


def test_rejects_foreign_download(tmp_path: Path):
    from musicdock.update import UpdateError, download_package

    try:
        download_package("https://example.com/app.zip", tmp_path / "app.zip")
    except UpdateError as exc:
        assert "发布地址" in str(exc)
    else:
        raise AssertionError("should reject foreign url")
