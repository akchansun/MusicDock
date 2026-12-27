from pathlib import Path

from fastapi.testclient import TestClient

from musicdock.api import create_app
from musicdock.library import Library


def test_listen_download_setting_roundtrip():
    app = create_app()
    with TestClient(app) as client:
        original = client.get("/api/settings").json()
        assert original["listen_download"] is False
        enabled = client.put("/api/settings", json={"listen_download": True})
        assert enabled.status_code == 200
        assert enabled.json()["listen_download"] is True
        restored = client.put(
            "/api/settings",
            json={"listen_download": original["listen_download"]},
        )
        assert restored.status_code == 200
        assert restored.json()["listen_download"] is False


def test_mine_playlist_crud(tmp_path: Path):
    library = Library(tmp_path / "playlists.db")
    created = library.create_playlist("夜路")
    assert created["name"] == "夜路"
    added = library.add_playlist_tracks(
        created["id"],
        [
            {
                "uid": "kuwo:1",
                "source": "kuwo",
                "source_id": "1",
                "title": "测试歌",
                "artists": ["歌手"],
            }
        ],
    )
    assert added["added"] == 1
    assert added["track_count"] == 1
    renamed = library.rename_playlist(created["id"], "夜路精选")
    assert renamed["name"] == "夜路精选"
    removed = library.remove_playlist_track(created["id"], "kuwo:1")
    assert removed["track_count"] == 0
    assert library.delete_playlist(created["id"]) is True
    assert library.get_playlist(created["id"]) is None


def test_mine_playlist_api():
    app = create_app()
    with TestClient(app) as client:
        created = client.post("/api/playlists", json={"name": "通勤"})
        assert created.status_code == 200
        playlist_id = created.json()["id"]
        added = client.post(
            f"/api/playlists/{playlist_id}/tracks",
            json={
                "tracks": [
                    {
                        "source": "netease",
                        "source_id": "3406970035",
                        "title": "恋爱的条件",
                        "artists": ["测试"],
                    }
                ]
            },
        )
        assert added.status_code == 200
        assert added.json()["track_count"] == 1
        listed = client.get("/api/playlists").json()["items"]
        assert any(item["id"] == playlist_id for item in listed)
        detail = client.get(f"/api/playlists/{playlist_id}").json()
        uid = detail["tracks"][0]["uid"]
        removed = client.delete(f"/api/playlists/{playlist_id}/tracks/{uid}")
        assert removed.status_code == 200
        assert removed.json()["track_count"] == 0
        deleted = client.delete(f"/api/playlists/{playlist_id}")
        assert deleted.status_code == 200
