"""跨音源公开下载兜底。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from musicdock.download import DownloadJob, DownloadManager
from musicdock.models import AudioTarget, Track
from musicdock.sources.base import SourceError


class _FakeSource:
    def __init__(self, key: str, tracks=None, target=None, resolve_error: Exception | None = None):
        self.key = key
        self._tracks = tracks or []
        self._target = target
        self._resolve_error = resolve_error
        self.search = AsyncMock(side_effect=self._search)
        self.resolve = AsyncMock(side_effect=self._resolve)

    async def _search(self, client, keyword, limit):
        return list(self._tracks)[:limit]

    async def _resolve(self, client, track, prefer_lossless=True):
        if self._resolve_error is not None:
            raise self._resolve_error
        if self._target is None:
            raise SourceError(f"{self.key}: 无公开地址")
        return self._target


@pytest.mark.asyncio
async def test_resolve_falls_back_to_other_public_source(monkeypatch, tmp_path: Path):
    original = Track(
        source="qq",
        source_id="pay",
        title="晴天",
        artists=["周杰伦"],
        duration=269,
    )
    alt = Track(
        source="kuwo",
        source_id="free",
        title="晴天",
        artists=["周杰伦"],
        duration=270,
    )
    target = AudioTarget(
        url="https://example.com/qingtian.mp3",
        ext="mp3",
        quality="320",
        size=1024,
        provider="kuwo",
    )
    qq = _FakeSource("qq", resolve_error=SourceError("QQ 音乐：需要会员或该曲目未开放公开播放"))
    kuwo = _FakeSource("kuwo", tracks=[alt], target=target)
    netease = _FakeSource("netease", tracks=[])

    monkeypatch.setattr(
        "musicdock.download.get_source",
        lambda key: {"qq": qq, "kuwo": kuwo, "netease": netease}[key],
    )
    monkeypatch.setattr("musicdock.download._DOWNLOAD_FALLBACK_KEYS", ("netease", "kuwo"))

    manager = DownloadManager(
        library=SimpleNamespace(),
        search=SimpleNamespace(remember=lambda tracks: None),
        lyrics=SimpleNamespace(),
    )
    manager._client = object()
    job = DownloadJob(track=original)

    resolved = await manager._resolve_target(job, prefer_lossless=True)
    assert resolved.url.endswith("qingtian.mp3")
    assert job.track.source == "kuwo"
    assert "改用公开音源「kuwo」" in job.note
    assert "非原选条目" in job.note
    qq.resolve.assert_awaited()
    kuwo.resolve.assert_awaited()


@pytest.mark.asyncio
async def test_resolve_matches_public_copy_without_version_suffix(monkeypatch):
    original = Track(
        source="qq",
        source_id="pay",
        title="月亮惹的祸（微醺r&b）",
        artists=["阿曲."],
        duration=260,
    )
    alt = Track(
        source="kugou",
        source_id="free",
        title="月亮惹的祸",
        artists=["阿曲"],
        duration=260,
    )
    target = AudioTarget(
        url="https://example.com/yueliang.mp3",
        ext="mp3",
        quality="320",
        size=1024,
        provider="kugou",
    )
    qq = _FakeSource("qq", resolve_error=SourceError("QQ 音乐：需要会员或该曲目未开放公开播放"))
    kugou = _FakeSource("kugou", tracks=[alt], target=target)

    monkeypatch.setattr(
        "musicdock.download.get_source",
        lambda key: {"qq": qq, "kugou": kugou}[key],
    )
    monkeypatch.setattr("musicdock.download._DOWNLOAD_FALLBACK_KEYS", ("kugou",))

    manager = DownloadManager(
        library=SimpleNamespace(),
        search=SimpleNamespace(remember=lambda tracks: None),
        lyrics=SimpleNamespace(),
    )
    manager._client = object()
    job = DownloadJob(track=original)

    resolved = await manager._resolve_target(job, prefer_lossless=True)
    assert resolved.url.endswith("yueliang.mp3")
    assert job.track.source == "kugou"
    searched = [call.args[1] for call in kugou.search.await_args_list]
    assert any("月亮惹的祸（微醺r&b）" in item for item in searched)
    assert any(item.startswith("月亮惹的祸 ") for item in searched)


@pytest.mark.asyncio
async def test_resolve_reports_matched_copy_without_public_url(monkeypatch):
    original = Track(
        source="qq",
        source_id="pay",
        title="月亮惹的祸（微醺r&b）",
        artists=["阿曲."],
        duration=260,
    )
    alt = Track(
        source="kugou",
        source_id="locked",
        title="月亮惹的祸",
        artists=["阿曲"],
        duration=260,
    )
    qq = _FakeSource("qq", resolve_error=SourceError("QQ 音乐：需要会员或该曲目未开放公开播放"))
    kugou = _FakeSource("kugou", tracks=[alt], resolve_error=SourceError("酷狗音乐：您操作太频繁了，请稍后再试"))

    monkeypatch.setattr(
        "musicdock.download.get_source",
        lambda key: {"qq": qq, "kugou": kugou}[key],
    )
    monkeypatch.setattr("musicdock.download._DOWNLOAD_FALLBACK_KEYS", ("kugou",))

    manager = DownloadManager(
        library=SimpleNamespace(),
        search=SimpleNamespace(remember=lambda tracks: None),
        lyrics=SimpleNamespace(),
    )
    manager._client = object()
    job = DownloadJob(track=original)

    with pytest.raises(SourceError) as excinfo:
        await manager._resolve_target(job, prefer_lossless=True)
    assert "操作太频繁" in str(excinfo.value)
    assert "均无公开地址" not in str(excinfo.value)
    assert job.track.source == "qq"


@pytest.mark.asyncio
async def test_resolve_skips_rate_limited_source_and_tries_another(monkeypatch):
    original = Track(
        source="qq",
        source_id="pay",
        title="晴天",
        artists=["周杰伦"],
        duration=269,
    )
    kugou_hit = Track(
        source="kugou",
        source_id="kg1",
        title="晴天",
        artists=["周杰伦"],
        duration=269,
    )
    kuwo_hit = Track(
        source="kuwo",
        source_id="kw1",
        title="晴天",
        artists=["周杰伦"],
        duration=270,
    )
    target = AudioTarget(
        url="https://example.com/qingtian.mp3",
        ext="mp3",
        quality="320",
        size=1024,
        provider="kuwo",
    )
    qq = _FakeSource("qq", resolve_error=SourceError("QQ 音乐：需要会员或该曲目未开放公开播放"))
    kugou = _FakeSource(
        "kugou",
        tracks=[kugou_hit],
        resolve_error=SourceError("酷狗音乐：您操作太频繁了，请稍后再试"),
    )
    kuwo = _FakeSource("kuwo", tracks=[kuwo_hit], target=target)

    monkeypatch.setattr(
        "musicdock.download.get_source",
        lambda key: {"qq": qq, "kugou": kugou, "kuwo": kuwo}[key],
    )
    monkeypatch.setattr("musicdock.download._DOWNLOAD_FALLBACK_KEYS", ("kugou", "kuwo"))
    monkeypatch.setattr("musicdock.download.match_score", lambda original, track: 10 if track.source == "kugou" else 1)

    manager = DownloadManager(
        library=SimpleNamespace(),
        search=SimpleNamespace(remember=lambda tracks: None),
        lyrics=SimpleNamespace(),
    )
    manager._client = object()
    job = DownloadJob(track=original)

    resolved = await manager._resolve_target(job, prefer_lossless=True)
    assert resolved.url.endswith("qingtian.mp3")
    assert job.track.source == "kuwo"
    assert kugou.resolve.await_count == 1
    kuwo.resolve.assert_awaited()


@pytest.mark.asyncio
async def test_resolve_fails_clearly_when_no_public_match(monkeypatch):
    original = Track(
        source="qq",
        source_id="pay",
        title="晴天",
        artists=["周杰伦"],
        duration=269,
    )
    cover = Track(
        source="kuwo",
        source_id="cover",
        title="晴天 翻唱",
        artists=["周杰伦"],
        duration=269,
    )
    qq = _FakeSource("qq", resolve_error=SourceError("需要会员"))
    kuwo = _FakeSource("kuwo", tracks=[cover], target=AudioTarget(url="https://x/a.mp3"))

    monkeypatch.setattr(
        "musicdock.download.get_source",
        lambda key: {"qq": qq, "kuwo": kuwo}[key],
    )
    monkeypatch.setattr("musicdock.download._DOWNLOAD_FALLBACK_KEYS", ("kuwo",))

    manager = DownloadManager(
        library=SimpleNamespace(),
        search=SimpleNamespace(remember=lambda tracks: None),
        lyrics=SimpleNamespace(),
    )
    manager._client = object()
    job = DownloadJob(track=original)

    with pytest.raises(SourceError) as excinfo:
        await manager._resolve_target(job, prefer_lossless=True)
    assert "已尝试其他公开音源" in str(excinfo.value)
    assert job.track.source == "qq"


def test_progress_events_keep_the_subscriber_when_the_queue_is_full():
    manager = DownloadManager(
        library=SimpleNamespace(),
        search=SimpleNamespace(),
        lyrics=SimpleNamespace(),
    )
    queue: asyncio.Queue = asyncio.Queue(maxsize=1)
    manager.subscribers.add(queue)
    manager._emit({"type": "job", "n": 1})
    manager._emit({"type": "job", "n": 2})
    assert queue in manager.subscribers
    assert queue.get_nowait()["n"] == 2
