"""酷狗公开播放：限流后暂停，避免连续请求。"""

from __future__ import annotations

import httpx
import pytest

from musicdock.models import Track
from musicdock.sources.base import SourceError
from musicdock.sources.kugou import (
    COOLDOWN_MESSAGE,
    RATE_LIMIT_MESSAGE,
    KugouSource,
    normalize_cover_url,
    play_cooling_down,
    reset_play_gate,
)


def test_cover_url_replaces_size_placeholder():
    raw = "http://imge.kugou.com/stdmusic/{size}/20250221/20250221180749429614.jpg"
    assert normalize_cover_url(raw) == (
        "https://imge.kugou.com/stdmusic/240/20250221/20250221180749429614.jpg"
    )
    assert normalize_cover_url("") == ""
    assert normalize_cover_url("not-a-url") == ""


def _track() -> Track:
    return Track(source="kugou", source_id="ABC", title="晴天", artists=["周杰伦"], duration=269)


@pytest.fixture(autouse=True)
def _reset_gate():
    reset_play_gate()
    yield
    reset_play_gate()


@pytest.mark.asyncio
async def test_rate_limit_starts_cooldown_and_skips_next_request(monkeypatch):
    calls = {"count": 0}

    async def fake_fetch(client, method, url, **kwargs):
        calls["count"] += 1
        return httpx.Response(
            200,
            text='{"errcode":1002,"status":0,"error":"您操作太频繁了，请稍后再试"}',
            request=httpx.Request(method, url),
        )

    monkeypatch.setattr("musicdock.sources.kugou.fetch", fake_fetch)
    monkeypatch.setattr("musicdock.sources.kugou._MIN_PLAY_INTERVAL", 0)
    source = KugouSource()

    with pytest.raises(SourceError, match="操作太频繁"):
        await source.resolve(None, _track())
    assert calls["count"] == 1
    assert play_cooling_down()

    with pytest.raises(SourceError, match="暂时限制"):
        await source.resolve(None, _track())
    assert calls["count"] == 1
    assert RATE_LIMIT_MESSAGE.startswith("酷狗音乐")
    assert "稍后再试" in COOLDOWN_MESSAGE


@pytest.mark.asyncio
async def test_search_returns_usable_cover(monkeypatch):
    async def fake_fetch(client, method, url, **kwargs):
        payload = {
            "data": {
                "lists": [
                    {
                        "FileHash": "ABC",
                        "SongName": "爱在西元前",
                        "SingerName": "周杰伦",
                        "AlbumName": "范特西",
                        "Duration": 234,
                        "Image": "http://imge.kugou.com/stdmusic/{size}/20250221/20250221180749429614.jpg",
                    }
                ]
            }
        }
        return httpx.Response(200, text=__import__("json").dumps(payload), request=httpx.Request(method, url))

    monkeypatch.setattr("musicdock.sources.kugou.fetch", fake_fetch)
    tracks = await KugouSource().search(None, "爱在西元前", 1)
    assert tracks[0].cover_url == "https://imge.kugou.com/stdmusic/240/20250221/20250221180749429614.jpg"


@pytest.mark.asyncio
async def test_public_url_still_resolves(monkeypatch):
    async def fake_fetch(client, method, url, **kwargs):
        return httpx.Response(
            200,
            text='{"url":"https://example.com/song.mp3","extName":"mp3","bitRate":128,"fileSize":1234}',
            request=httpx.Request(method, url),
        )

    monkeypatch.setattr("musicdock.sources.kugou.fetch", fake_fetch)
    monkeypatch.setattr("musicdock.sources.kugou._MIN_PLAY_INTERVAL", 0)
    target = await KugouSource().resolve(None, _track())
    assert target.url.endswith("song.mp3")
    assert target.quality == "128k"
    assert not play_cooling_down()
