from pathlib import Path

from fastapi.testclient import TestClient

from musicdock.api import create_app


def test_health_and_sources():
    app = create_app()
    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        payload = health.json()
        assert payload["app_cn"] == "音乐坞"
        assert payload["sources"] >= 6
        assert payload["platform"] in {"macos", "windows", "linux", "android", "ios", "harmony", "other"}

        sources = client.get("/api/sources").json()["sources"]
        keys = {item["key"] for item in sources}
        assert {"netease", "kuwo", "audius", "wikimedia", "jamendo", "fma", "internetarchive"} <= keys


def test_settings_roundtrip(tmp_path: Path):
    app = create_app()
    with TestClient(app) as client:
        original = client.get("/api/settings").json()
        target = tmp_path / "music"
        response = client.put(
            "/api/settings",
            json={
                "save_dir": str(target),
                "concurrency": 3,
                "mirror_enabled": False,
                "filename_format": "title_artist",
            },
        )
        assert response.status_code == 200
        assert response.json()["save_dir"] == str(target)
        assert response.json()["concurrency"] == 3
        assert response.json()["mirror_enabled"] is False
        assert response.json()["filename_format"] == "title_artist"

        restored = client.put(
            "/api/settings",
            json={
                "save_dir": original["save_dir"],
                "concurrency": original["concurrency"],
                "mirror_enabled": original["mirror_enabled"],
                "filename_format": original.get("filename_format", "artist_title"),
            },
        )
        assert restored.status_code == 200
        assert restored.json()["filename_format"] == original.get("filename_format", "artist_title")


def test_rejects_relative_save_dir():
    app = create_app()
    with TestClient(app) as client:
        response = client.put("/api/settings", json={"save_dir": "relative/path"})
        assert response.status_code == 400


def test_rejects_unknown_filename_format():
    app = create_app()
    with TestClient(app) as client:
        response = client.put("/api/settings", json={"filename_format": "weird"})
        assert response.status_code == 400


def test_library_range_stream(tmp_path: Path):
    app = create_app()
    with TestClient(app) as client:
        library = app.state.library
        audio = tmp_path / "sample.mp3"
        audio.write_bytes(b"ID3" + b"\x00" * 997)
        item = library.add(
            uid="test:1",
            source="netease",
            source_id="1",
            title="测试曲目",
            artists=["测试歌手"],
            album="",
            quality="320k",
            ext="mp3",
            path=audio,
            size=1000,
            duration=3,
            cover_url="",
            provider="单元测试",
            lyrics=False,
        )
        response = client.get(
            f"/api/library/{item['id']}/stream", headers={"Range": "bytes=0-99"}
        )
        assert response.status_code == 206
        assert response.headers["content-range"] == "bytes 0-99/1000"
        assert len(response.content) == 100
        assert response.content.startswith(b"ID3")

        library.delete(item["id"])


def test_empty_download_request_is_rejected():
    app = create_app()
    with TestClient(app) as client:
        response = client.post("/api/downloads", json={"items": []})
        assert response.status_code == 400


def test_download_batch_limit_is_above_one_hundred():
    app = create_app()
    with TestClient(app) as client:
        over_old_limit = [{"uid": f"netease:{index}"} for index in range(101)]
        response = client.post("/api/downloads", json={"items": over_old_limit, "quality": "320k"})
        assert response.status_code == 404
        assert "100" not in response.json()["detail"]

        too_many = [{"uid": f"netease:{index}"} for index in range(401)]
        rejected = client.post("/api/downloads", json={"items": too_many, "quality": "320k"})
        assert rejected.status_code == 400
        assert "400" in rejected.json()["detail"]


def test_download_unknown_uid_is_rejected():
    app = create_app()
    with TestClient(app) as client:
        response = client.post(
            "/api/downloads",
            json={"items": [{"uid": "netease:0"}], "quality": "lossless"},
        )
        assert response.status_code == 404


def test_delete_library_removes_file(tmp_path: Path):
    app = create_app()
    with TestClient(app) as client:
        library = app.state.library
        audio = tmp_path / "to-delete.mp3"
        audio.write_bytes(b"ID3" + b"\x00" * 997)
        lrc = tmp_path / "to-delete.lrc"
        lrc.write_text("[00:00.00]测试", encoding="utf-8")
        cover = tmp_path / "to-delete.jpg"
        cover.write_bytes(b"\xff\xd8\xff" + b"\x00" * 64)
        item = library.add(
            uid="test:delete",
            source="ccmixter",
            source_id="2",
            title="待删除",
            artists=["测试"],
            album="",
            quality="320k",
            ext="mp3",
            path=audio,
            size=1000,
            duration=3,
            cover_url="",
            provider="单元测试",
            lyrics=False,
        )
        response = client.delete(f"/api/library/{item['id']}?delete_file=true")
        assert response.status_code == 200
        assert not audio.exists()
        # 同名的歌词与封面是归档时一起落的，删歌要一起收走
        assert not lrc.exists()
        assert not cover.exists()


def test_desktop_pages_are_not_cached():
    app = create_app()
    with TestClient(app) as client:
        page = client.get("/")
        script = client.get("/static/app.js")
        assert page.status_code == 200
        assert script.status_code == 200
        assert page.headers.get("cache-control") == "no-store"
        assert script.headers.get("cache-control") == "no-store"
        assert "全部格式" in page.text
        assert "restoreSession" in script.text
