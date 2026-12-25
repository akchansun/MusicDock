"""酷我付费曲试听改用其他音源的公开同名歌曲，找不到就保持失败。"""

import pytest

from musicdock.models import AudioTarget, Track
from musicdock.preview import clear_preview_cache, resolve_for_preview
from musicdock.sources.base import SourceError


def _song(source: str, source_id: str) -> Track:
    return Track(
        source=source,
        source_id=source_id,
        title="没那么简单",
        artists=["黄小琥"],
        duration=309,
    )


@pytest.mark.asyncio
async def test_paid_kuwo_preview_uses_matching_public_source(monkeypatch):
    clear_preview_cache()
    target = AudioTarget(url="https://example.com/song.mp3", ext="mp3", quality="320k", provider="网易云")

    class Kuwo:
        async def resolve(self, client, track, prefer_lossless=False):
            raise SourceError("这首在酷我是付费内容，没有可公开播放的音频")

    class Netease:
        key = "netease"

        async def search(self, client, keyword, limit):
            return [_song("netease", "186001")]

        async def resolve(self, client, track, prefer_lossless=False):
            return target

    class Later:
        def __init__(self, key):
            self.key = key

        async def search(self, client, keyword, limit):
            return []

        async def resolve(self, client, track, prefer_lossless=False):
            raise AssertionError("网易云已经能公开播放，不应再解析其他音源")

    sources = {
        "kuwo": Kuwo(),
        "netease": Netease(),
        "qq": Later("qq"),
        "kugou": Later("kugou"),
    }
    monkeypatch.setattr("musicdock.preview.get_source", lambda key: sources[key])
    found, switched = await resolve_for_preview(None, _song("kuwo", "626047"))
    assert found.url == target.url
    assert switched == "netease"


@pytest.mark.asyncio
async def test_preview_matches_public_copy_without_version_suffix(monkeypatch):
    clear_preview_cache()
    target = AudioTarget(url="https://example.com/style.mp3", ext="mp3", quality="320k")
    original = Track(
        source="qq",
        source_id="pay",
        title="独家记忆 (R&B氛围版)",
        artists=["卷笔刀的卷 / 卷笔刀小卷"],
        duration=240,
    )
    alt = Track(
        source="netease",
        source_id="free",
        title="独家记忆",
        artists=["卷笔刀的卷、卷笔刀小卷"],
        duration=241,
    )

    class QQ:
        async def resolve(self, client, track, prefer_lossless=False):
            raise SourceError("QQ 音乐：需要会员或该曲目未开放公开播放")

    class Netease:
        key = "netease"

        async def search(self, client, keyword, limit):
            return [alt]

        async def resolve(self, client, track, prefer_lossless=False):
            return target

    class Later:
        def __init__(self, key):
            self.key = key

        async def search(self, client, keyword, limit):
            return []

        async def resolve(self, client, track, prefer_lossless=False):
            raise AssertionError("网易云已经能公开播放，不应再解析其他音源")

    monkeypatch.setattr(
        "musicdock.preview.get_source",
        lambda key: {
            "qq": QQ(),
            "netease": Netease(),
            "kugou": Later("kugou"),
            "kuwo": Later("kuwo"),
        }[key],
    )
    found, switched = await resolve_for_preview(None, original)
    assert found.url == target.url
    assert switched == "netease"


@pytest.mark.asyncio
async def test_preview_skips_member_copy_and_uses_next_public_match(monkeypatch):
    clear_preview_cache()
    public = AudioTarget(url="https://example.com/public.mp3", ext="mp3", quality="320k")

    class Kuwo:
        async def resolve(self, client, track, prefer_lossless=False):
            raise SourceError("这首在酷我是付费内容，没有可公开播放的音频")

    class Netease:
        key = "netease"

        async def search(self, client, keyword, limit):
            return [_song("netease", "vip"), _song("netease", "free")]

        async def resolve(self, client, track, prefer_lossless=False):
            if track.source_id == "vip":
                raise SourceError("这首在网易云暂时没有可公开访问的音频（可能需要会员）")
            return public

    class Later:
        def __init__(self, key):
            self.key = key

        async def search(self, client, keyword, limit):
            return []

        async def resolve(self, client, track, prefer_lossless=False):
            raise AssertionError("已经找到公开音频")

    monkeypatch.setattr(
        "musicdock.preview.get_source",
        lambda key: {
            "kuwo": Kuwo(),
            "netease": Netease(),
            "qq": Later("qq"),
            "kugou": Later("kugou"),
        }[key],
    )
    found, switched = await resolve_for_preview(None, _song("kuwo", "626047"))
    assert found.url == public.url
    assert switched == "netease"


@pytest.mark.asyncio
async def test_preview_uses_kugou_when_other_public_sources_are_paid(monkeypatch):
    clear_preview_cache()
    public = AudioTarget(url="https://example.com/kugou.mp3", ext="mp3", quality="128k")

    class Kuwo:
        async def resolve(self, client, track, prefer_lossless=False):
            raise SourceError("这首在酷我是付费内容，没有可公开播放的音频")

    class Paid:
        def __init__(self, key):
            self.key = key

        async def search(self, client, keyword, limit):
            return [_song(self.key, "vip")]

        async def resolve(self, client, track, prefer_lossless=False):
            raise SourceError("需要会员")

    class Kugou:
        key = "kugou"

        async def search(self, client, keyword, limit):
            return [_song("kugou", "paid"), _song("kugou", "free")]

        async def resolve(self, client, track, prefer_lossless=False):
            if track.source_id == "paid":
                raise SourceError("酷狗音乐：需要付费")
            return public

    monkeypatch.setattr(
        "musicdock.preview.get_source",
        lambda key: {
            "kuwo": Kuwo(),
            "netease": Paid("netease"),
            "qq": Paid("qq"),
            "kugou": Kugou(),
        }[key],
    )
    found, switched = await resolve_for_preview(None, _song("kuwo", "626047"))
    assert found.url == public.url
    assert switched == "kugou"


@pytest.mark.asyncio
async def test_paid_kuwo_preview_stays_failed_without_public_match(monkeypatch):
    clear_preview_cache()

    class Empty:
        key = "empty"

        async def resolve(self, client, track, prefer_lossless=False):
            raise SourceError("这首在酷我是付费内容，没有可公开播放的音频")

        async def search(self, client, keyword, limit):
            return []

    monkeypatch.setattr("musicdock.preview.get_source", lambda key: Empty())
    with pytest.raises(SourceError, match="付费"):
        await resolve_for_preview(None, _song("kuwo", "626047"))


@pytest.mark.asyncio
async def test_preview_falls_back_to_kuwo_when_other_sources_are_paid(monkeypatch):
    clear_preview_cache()
    public = AudioTarget(url="https://example.com/kuwo.mp3", ext="mp3", quality="320k", provider="酷我")

    class Paid:
        def __init__(self, key):
            self.key = key

        async def resolve(self, client, track, prefer_lossless=False):
            raise SourceError("需要会员")

        async def search(self, client, keyword, limit):
            return [_song(self.key, "vip")]

    class Kuwo:
        key = "kuwo"

        async def search(self, client, keyword, limit):
            return [_song("kuwo", "paid"), _song("kuwo", "free")]

        async def resolve(self, client, track, prefer_lossless=False):
            if track.source_id == "paid":
                raise SourceError("这首在酷我是付费内容，没有可公开播放的音频")
            return public

    monkeypatch.setattr(
        "musicdock.preview.get_source",
        lambda key: {
            "netease": Paid("netease"),
            "qq": Paid("qq"),
            "kugou": Paid("kugou"),
            "kuwo": Kuwo(),
        }[key],
    )
    found, switched = await resolve_for_preview(None, _song("netease", "186016"))
    assert found.url == public.url
    assert switched == "kuwo"
