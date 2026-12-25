"""曲库歌词：优先读同名 .lrc，接口能正确返回。"""

from pathlib import Path

from fastapi.testclient import TestClient

from musicdock.api import create_app
from musicdock.tagging import read_lyrics


def test_read_lyrics_without_tags(tmp_path: Path):
    path = tmp_path / "empty.mp3"
    path.write_bytes(b"ID3" + b"\x00" * 200)
    assert read_lyrics(path) == ""
    assert read_lyrics(tmp_path / "missing.mp3") == ""


def test_library_lyrics_reads_sibling_lrc(tmp_path: Path):
    app = create_app()
    with TestClient(app) as client:
        audio = tmp_path / "song.mp3"
        audio.write_bytes(b"ID3" + b"\x00" * 997)
        (tmp_path / "song.lrc").write_text(
            "[00:01.00]第一句\n[00:05.50]第二句\n", encoding="utf-8"
        )
        item = app.state.library.add(
            uid="test:lyrics",
            source="audius",
            source_id="lyrics-1",
            title="有歌词的歌",
            artists=["测试歌手"],
            album="",
            quality="320k",
            ext="mp3",
            path=audio,
            size=1000,
            duration=30,
            cover_url="",
            provider="单元测试",
            lyrics=True,
        )
        response = client.get(f"/api/library/{item['id']}/lyrics")
        assert response.status_code == 200
        payload = response.json()
        assert "第一句" in payload["lrc"]
        assert payload["source"] == "本地文件"
        assert payload["translated"] == ""
        assert client.get("/api/library/999999/lyrics").status_code == 404


def test_online_lyrics_response_exposes_lrc_for_player():
    app = create_app()
    with TestClient(app) as client:
        remembered = client.post(
            "/api/tracks/remember",
            json={
                "tracks": [
                    {
                        "uid": "qq:lyric-song",
                        "source": "qq",
                        "source_id": "lyric-song",
                        "title": "九百九十九朵玫瑰",
                        "artists": ["落日微醺"],
                    }
                ]
            },
        )
        assert remembered.status_code == 200

        async def fake_get(client_unused, track):
            return {
                "lrc": "[00:01.00]第一句\n[00:05.00]第二句\n",
                "translated": "",
                "source": "QQ 音乐",
                "matched": False,
            }

        app.state.lyrics.get = fake_get
        response = client.get("/api/lyrics/qq:lyric-song")
        assert response.status_code == 200
        payload = response.json()
        assert "第一句" in payload["lrc"]
        assert "第一句" in payload["lyrics"]["lrc"]
        assert payload["source"] == "QQ 音乐"
