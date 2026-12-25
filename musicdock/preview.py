"""试听解析：原音源没有公开音频时，改用其他音源里标题、歌手、时长都接近的公开歌曲。

不播放广告替换音频，也不做会员解析。
"""

from __future__ import annotations

import asyncio
import time

import httpx

from .matching import conservative_match, fallback_keywords, match_score
from .models import AudioTarget, Track
from .sources import get_source
from .sources.base import SourceError
from .sources.kugou import is_rate_limit_error

_FALLBACK_KEYS = ("netease", "qq", "kugou", "kuwo")
_TTL = 600
_ok: dict[str, tuple[float, AudioTarget, str]] = {}
_bad: dict[str, tuple[float, str]] = {}


def clear_preview_cache() -> None:
    _ok.clear()
    _bad.clear()


async def resolve_for_preview(client: httpx.AsyncClient, track: Track) -> tuple[AudioTarget, str]:
    """返回可播放目标和改用来源。改用来源为空表示仍是原曲所在音源。"""
    cached = _ok.get(track.uid)
    if cached and time.time() - cached[0] < _TTL:
        return cached[1], cached[2]
    failed = _bad.get(track.uid)
    if failed and time.time() - failed[0] < _TTL:
        raise SourceError(failed[1])

    primary_error = ""
    try:
        target = await asyncio.wait_for(
            get_source(track.source).resolve(client, track, prefer_lossless=False),
            timeout=12,
        )
    except Exception as exc:
        primary_error = str(exc) or "没有可公开播放的音频"
        target = None
    if target and target.url.startswith("http"):
        _ok[track.uid] = (time.time(), target, "")
        return target, ""

    fallback = await _fallback_public(client, track)
    if fallback is not None:
        _ok[track.uid] = (time.time(), fallback[0], fallback[1])
        return fallback
    message = primary_error or "没有可公开播放的音频"
    _bad[track.uid] = (time.time(), message)
    raise SourceError(message)


async def _fallback_public(
    client: httpx.AsyncClient, track: Track
) -> tuple[AudioTarget, str] | None:
    keywords = fallback_keywords(track)
    if not keywords:
        return None

    async def collect(key: str) -> list[tuple[object, Track]]:
        if key == track.source:
            return []
        try:
            source = get_source(key)
        except Exception:
            return []
        found: list[Track] = []
        seen: set[str] = set()
        for keyword in keywords:
            try:
                batch = await asyncio.wait_for(source.search(client, keyword, 8), timeout=8)
            except Exception:
                continue
            for item in batch:
                if item.uid in seen:
                    continue
                seen.add(item.uid)
                found.append(item)
        matches = [item for item in found if conservative_match(track, item)]
        matches.sort(key=lambda item: match_score(track, item), reverse=True)
        return [(source, item) for item in matches[:4]]

    groups = await asyncio.gather(*(collect(key) for key in _FALLBACK_KEYS))
    tried = 0
    rate_limited_sources: set[str] = set()
    for group in groups:
        for source, candidate in group:
            if tried >= 8:
                return None
            source_key = getattr(source, "key", "") or candidate.source
            if source_key in rate_limited_sources:
                continue
            tried += 1
            try:
                target = await asyncio.wait_for(
                    source.resolve(client, candidate, prefer_lossless=False),
                    timeout=8,
                )
            except Exception as exc:
                if is_rate_limit_error(str(exc)):
                    rate_limited_sources.add(source_key)
                continue
            if target and target.url.startswith("http"):
                return target, source.key
    return None
