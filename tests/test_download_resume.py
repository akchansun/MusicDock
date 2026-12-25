"""下载卡住时的 Range 续传与有限次重试。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from musicdock.download import DownloadCancelled, DownloadJob, DownloadManager
from musicdock.models import AudioTarget, Track


class _FakeByteStream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes]):
        self._chunks = chunks

    async def __aiter__(self):
        for chunk in self._chunks:
            yield chunk


def _response(status: int, content: bytes, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(
        status,
        headers=headers or {"Content-Type": "audio/mpeg", "Content-Length": str(len(content))},
        stream=_FakeByteStream([content[i : i + 8] for i in range(0, len(content), 8)] or [b""]),
        request=httpx.Request("GET", "https://example.com/a.mp3"),
    )


@pytest.mark.asyncio
async def test_stream_resumes_with_range_after_read_timeout(tmp_path: Path):
    part = tmp_path / "song.part.mp3"
    # 足够大，避免「文件太小」校验
    first = b"ID3" + (b"a" * 40_000)
    second = b"b" * 40_000
    full = first + second

    calls: list[dict] = []

    async def fake_send(request, stream=True):
        calls.append({"url": str(request.url), "headers": dict(request.headers)})
        range_header = request.headers.get("range") or request.headers.get("Range")
        if not range_header:
            # 第一轮中途读超时：先写出一部分到文件由 _stream_once 完成前抛错
            # 这里模拟：第一次成功写完 first，但随后在外层我们改为：第一次直接抛 ReadTimeout
            # 更贴近真实：第一次返回 first，第二次带 Range 返回 second。
            if len(calls) == 1:
                return _response(
                    200,
                    first,
                    {
                        "Content-Type": "audio/mpeg",
                        "Content-Length": str(len(full)),
                        "Accept-Ranges": "bytes",
                    },
                )
        # 续传
        start = int(range_header.split("=")[1].split("-")[0])
        assert start == len(first)
        return _response(
            206,
            second,
            {
                "Content-Type": "audio/mpeg",
                "Content-Length": str(len(second)),
                "Content-Range": f"bytes {start}-{start + len(second) - 1}/{len(full)}",
            },
        )

    # 自定义：第一轮写完 first 后抛超时，保留 .part
    manager = DownloadManager(
        library=SimpleNamespace(),
        search=SimpleNamespace(),
        lyrics=SimpleNamespace(),
    )
    client = SimpleNamespace(
        build_request=lambda method, url, headers=None, timeout=None: httpx.Request(
            method, url, headers=headers
        ),
        send=AsyncMock(side_effect=fake_send),
    )
    manager._client = client

    job = DownloadJob(
        track=Track(source="ccmixter", source_id="1", title="Demo", artists=["A"], duration=200)
    )
    target = AudioTarget(
        url="https://example.com/a.mp3",
        ext="mp3",
        quality="128",
        size=len(full),
        provider="ccmixter",
    )

    real_once = manager._stream_once
    state = {"n": 0}

    async def flaky_once(job, target, part_path, *, resume_from):
        state["n"] += 1
        if state["n"] == 1:
            written = await real_once(job, target, part_path, resume_from=0)
            assert written == len(first)
            raise httpx.ReadTimeout("stalled")
        return await real_once(job, target, part_path, resume_from=resume_from)

    manager._stream_once = flaky_once  # type: ignore[method-assign]

    written = await manager._stream_to_file(job, target, part)
    assert written == len(full)
    assert part.read_bytes() == full
    assert any("bytes=" in (c["headers"].get("range") or c["headers"].get("Range") or "") for c in calls)


@pytest.mark.asyncio
async def test_stream_cancels_promptly(tmp_path: Path):
    manager = DownloadManager(
        library=SimpleNamespace(),
        search=SimpleNamespace(),
        lyrics=SimpleNamespace(),
    )
    manager._client = SimpleNamespace(
        build_request=lambda *a, **k: httpx.Request("GET", "https://example.com/a.mp3"),
        send=AsyncMock(
            return_value=_response(200, b"ID3" + b"x" * 1000, {"Content-Type": "audio/mpeg"})
        ),
    )
    job = DownloadJob(
        track=Track(source="ccmixter", source_id="1", title="Demo", artists=["A"], duration=200)
    )
    job.cancel_event.set()
    target = AudioTarget(url="https://example.com/a.mp3", ext="mp3", quality="128", size=0)
    with pytest.raises(DownloadCancelled):
        await manager._stream_to_file(job, target, tmp_path / "x.part.mp3")
