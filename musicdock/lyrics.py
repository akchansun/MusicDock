"""歌词：优先用歌曲所在音源，缺失时用网易云按标题+时长兜底匹配。"""

from __future__ import annotations

import time

import httpx

from .matching import artists_same_credit, fallback_keywords, titles_same_song
from .models import LyricResult, Track
from .sources import get_source
from .sources.netease import NeteaseSource
from .textutils import normalize_for_match

_netease = NeteaseSource()


class LyricsService:
    def __init__(self) -> None:
        self._cache: dict[str, tuple[float, dict]] = {}
        self._ttl = 6 * 3600

    async def get(self, client: httpx.AsyncClient, track: Track) -> dict:
        cached = self._cache.get(track.uid)
        if cached and time.time() - cached[0] < self._ttl:
            return cached[1]

        result: LyricResult | None = None
        source = None
        try:
            source = get_source(track.source)
            result = await source.lyrics(client, track)
        except Exception:
            result = None

        matched = False
        if (not result or not result.has_content) and track.source != "netease":
            fallback = await self._match_netease(client, track)
            if fallback and fallback.has_content:
                result = fallback
                matched = True

        payload = {
            "lrc": result.lrc if result else "",
            "translated": result.translated if result else "",
            "source": (result.source if result else "") or "",
            "matched": matched,
        }
        self._cache[track.uid] = (time.time(), payload)
        return payload

    async def _match_netease(
        self, client: httpx.AsyncClient, track: Track
    ) -> LyricResult | None:
        """跨音源找歌词：歌名对得上，演唱者一致，时长接近。"""
        candidates = []
        seen: set[str] = set()
        for keyword in fallback_keywords(track):
            try:
                batch = await _netease.search(client, keyword, 4)
            except Exception:
                continue
            for candidate in batch:
                if candidate.uid in seen:
                    continue
                seen.add(candidate.uid)
                candidates.append(candidate)
        if not candidates:
            return None
        for candidate in candidates:
            if not titles_same_song(track.title, candidate.title):
                continue
            if track.artists and candidate.artists and not artists_same_credit(track, candidate):
                continue
            exact_title = normalize_for_match(track.title) == normalize_for_match(candidate.title)
            limit = 8 if exact_title else 5
            if track.duration and candidate.duration:
                if abs(track.duration - candidate.duration) > limit:
                    continue
            try:
                return await _netease.lyrics(client, candidate)
            except Exception:
                continue
        return None
