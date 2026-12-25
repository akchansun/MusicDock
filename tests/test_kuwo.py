"""酷我试听：网页播放地址，以及丢掉广告替换音频。"""

import httpx
import pytest

from musicdock.models import Track
from musicdock.sources.base import SourceError
from musicdock.sources.kuwo import (
    _COOKIE_NAME,
    KuwoSource,
    kuwo_mobi_is_ad,
    kuwo_secret,
    kuwo_size_is_ad,
)


def test_secret_matches_website_algorithm():
    secret = kuwo_secret(
        "HbDfnknjsnb3TG6zwee25WmfPKjPnXcc",
        _COOKIE_NAME,
        salt=12345678,
    )
    assert secret == "6b32cfc47f4c0641ad4bc2a21ffd87577faa94e502adf16159cb11c9e8de06ef00bc614e"


def test_mobi_ad_signals_are_rejected():
    assert kuwo_mobi_is_ad(
        {"url": "http://cdn/ad.mp3", "type": 1, "rid": "260839262", "bitrate": 1, "duration": 11},
        "626047",
    )
    assert kuwo_mobi_is_ad(
        {"url": "http://cdn/re/resource/clip.aac", "type": 0, "rid": "4666741", "bitrate": 24, "duration": 16},
        "4666741",
    )
    assert not kuwo_mobi_is_ad(
        {
            "url": "http://cdn/rc/resource/song.mp3",
            "type": 0,
            "rid": "6716077",
            "bitrate": 128,
            "duration": 226,
        },
        "6716077",
    )


def test_tiny_file_is_ad_when_song_is_long():
    assert kuwo_size_is_ad(181521, 226)
    assert not kuwo_size_is_ad(9_056_356, 226)
    assert not kuwo_size_is_ad(180_000, 0)


def _json(url: str, payload: dict, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=payload, request=httpx.Request("GET", url))


@pytest.mark.asyncio
async def test_preview_prefers_website_audio_over_mobi_ad(monkeypatch):
    calls: list[str] = []

    async def fake_fetch(client, method, url, **kwargs):
        calls.append(f"{method} {url}")
        if url == "https://www.kuwo.cn/":
            return httpx.Response(
                200,
                headers={"set-cookie": f"{_COOKIE_NAME}=HbDfnknjsnb3TG6zwee25WmfPKjPnXcc; Path=/"},
                request=httpx.Request("GET", url),
            )
        if "playUrl" in url:
            return _json(url, {"code": 200, "success": True, "data": {"url": "https://cdn.example/M800song.mp3"}})
        if method == "HEAD":
            return httpx.Response(200, headers={"content-length": "8000000"}, request=httpx.Request("HEAD", url))
        if url.endswith("mobi.s"):
            return _json(
                url,
                {"data": {"url": "http://cdn.example/ad.mp3", "type": 1, "rid": "260839262", "bitrate": 1, "duration": 11}},
            )
        raise AssertionError(url)

    monkeypatch.setattr("musicdock.sources.kuwo.fetch", fake_fetch)
    source = KuwoSource()
    target = await source.resolve(
        None,
        Track(source="kuwo", source_id="6716077", title="我们不该这样的", artists=["张惠妹"], duration=226),
        prefer_lossless=False,
    )
    assert target.url.endswith("M800song.mp3")
    assert target.quality == "320k"
    assert not any(item.endswith("mobi.s") for item in calls)


@pytest.mark.asyncio
async def test_paid_song_does_not_fall_back_to_ad(monkeypatch):
    async def fake_fetch(client, method, url, **kwargs):
        if url == "https://www.kuwo.cn/":
            return httpx.Response(
                200,
                headers={"set-cookie": f"{_COOKIE_NAME}=HbDfnknjsnb3TG6zwee25WmfPKjPnXcc; Path=/"},
                request=httpx.Request("GET", url),
            )
        if "playUrl" in url:
            return _json(url, {"code": -1, "success": False, "msg": "该歌曲为付费内容，请下载酷我音乐客户端后付费收听"})
        raise AssertionError(url)

    monkeypatch.setattr("musicdock.sources.kuwo.fetch", fake_fetch)
    source = KuwoSource()
    with pytest.raises(SourceError, match="付费"):
        await source.resolve(
            None,
            Track(source="kuwo", source_id="626047", title="没那么简单", artists=["黄小琥"], duration=309),
            prefer_lossless=False,
        )
