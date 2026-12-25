"""聚合搜索：多音源并发、逐源流式返回、结果缓存。"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx

from .config import SEARCH_LIMIT, SEARCH_TIMEOUT
from .models import Track
from .sources import BY_KEY, DEFAULT_KEYS
from .sources.base import MusicSource, SourceError
from .matching import duration_rank_bonus, rank_penalty
from .textutils import normalize_for_match


class SearchService:
    """进程内保存最近的搜索结果。

    下载接口只需要 uid，客户端不必把各站内部参数（hash、vkey 之类）回传，
    服务端自己从缓存里取完整 Track。
    """

    def __init__(self, cache_path: Path | None = None, ttl: int = 14 * 24 * 3600) -> None:
        self._tracks: dict[str, tuple[float, Track]] = {}
        self._ttl = max(3600, int(ttl))
        self._cache_path = Path(cache_path) if cache_path else None
        self._load()

    def remember(self, tracks: list[Track]) -> None:
        now = time.time()
        for track in tracks:
            if not track.source or not track.source_id:
                continue
            previous = self._tracks.get(track.uid)
            # 前端回传的是公开字段，不能把酷我 rid、QQ mid 这类内部参数冲掉。
            if previous and previous[1].extra and not track.extra:
                track.extra = dict(previous[1].extra)
            self._tracks[track.uid] = (now, track)
        if len(self._tracks) > 20000:
            cutoff = now - self._ttl
            self._tracks = {
                uid: item for uid, item in self._tracks.items() if item[0] >= cutoff
            }
            if len(self._tracks) > 20000:
                newest = sorted(self._tracks.items(), key=lambda item: item[1][0], reverse=True)
                self._tracks = dict(newest[:20000])
        self._save()

    def get(self, uid: str) -> Track | None:
        item = self._tracks.get(uid)
        if not item:
            return None
        created, track = item
        if time.time() - created > self._ttl:
            self._tracks.pop(uid, None)
            self._save()
            return None
        # 用过的歌单隔夜还在，盒盖睡眠后也能继续试听和下载。
        self._tracks[uid] = (time.time(), track)
        return track

    def _load(self) -> None:
        path = self._cache_path
        if path is None or not path.is_file():
            return
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        rows = payload.get("tracks") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            return
        now = time.time()
        for row in rows:
            if not isinstance(row, dict):
                continue
            try:
                created = float(row.get("saved_at") or 0)
                track = Track.from_dict(row)
            except (TypeError, ValueError):
                continue
            if not track.source or not track.source_id or now - created > self._ttl:
                continue
            self._tracks[track.uid] = (created, track)

    def _save(self) -> None:
        path = self._cache_path
        if path is None:
            return
        rows = []
        for created, track in self._tracks.values():
            row = track.to_dict()
            row["saved_at"] = created
            if track.extra:
                row["extra"] = track.extra
            rows.append(row)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".json.tmp")
            temporary.write_text(json.dumps({"tracks": rows}, ensure_ascii=False), encoding="utf-8")
            temporary.replace(path)
        except OSError:
            return

    async def _run(
        self,
        client: httpx.AsyncClient,
        source: MusicSource,
        keyword: str,
        limit: int,
    ) -> tuple[str, list[Track], int, str | None]:
        started = time.perf_counter()
        try:
            tracks = await asyncio.wait_for(
                source.search(client, keyword, limit), timeout=SEARCH_TIMEOUT
            )
            elapsed = int((time.perf_counter() - started) * 1000)
            seen: set[str] = set()
            unique: list[Track] = []
            for track in tracks:
                if track.uid in seen:
                    continue
                seen.add(track.uid)
                unique.append(track)
            unique = _rerank(unique, keyword)[:limit]
            self.remember(unique)
            return source.key, unique, elapsed, None
        except asyncio.TimeoutError:
            return source.key, [], int(SEARCH_TIMEOUT * 1000), "搜索超时"
        except SourceError as exc:
            return source.key, [], 0, str(exc)
        except Exception as exc:  # 单个源挂掉不影响整体
            return source.key, [], 0, f"音源异常：{type(exc).__name__}"

    async def search_all(
        self,
        client: httpx.AsyncClient,
        keyword: str,
        source_keys: list[str] | None = None,
        limit: int = SEARCH_LIMIT,
    ) -> dict[str, Any]:
        keys = _clean_keys(source_keys)
        limit = max(1, min(int(limit or SEARCH_LIMIT), 30))
        outcomes = await asyncio.gather(
            *(self._run(client, BY_KEY[key], keyword, limit) for key in keys)
        )
        results: dict[str, Any] = {}
        for key, tracks, elapsed, error in outcomes:
            results[key] = {
                "source": key,
                "tracks": [t.to_dict() for t in tracks],
                "count": len(tracks),
                "ms": elapsed,
                "error": error,
            }
        total = sum(item["count"] for item in results.values())
        return {"keyword": keyword, "results": results, "total": total}

    async def stream(
        self,
        client: httpx.AsyncClient,
        keyword: str,
        source_keys: list[str] | None = None,
        limit: int = SEARCH_LIMIT,
    ) -> AsyncIterator[dict[str, Any]]:
        """逐个音源推送结果，前端可以先看到快的源。"""
        keys = _clean_keys(source_keys)
        limit = max(1, min(int(limit or SEARCH_LIMIT), 30))
        yield {
            "type": "start",
            "keyword": keyword,
            "sources": [BY_KEY[key].info() for key in keys],
        }
        tasks = [
            asyncio.create_task(self._run(client, BY_KEY[key], keyword, limit))
            for key in keys
        ]
        total = 0
        for future in asyncio.as_completed(tasks):
            key, tracks, elapsed, error = await future
            total += len(tracks)
            yield {
                "type": "result",
                "source": key,
                "tracks": [t.to_dict() for t in tracks],
                "count": len(tracks),
                "ms": elapsed,
                "error": error,
            }
        yield {"type": "done", "total": total}


def _clean_keys(source_keys: list[str] | None) -> list[str]:
    if not source_keys:
        return DEFAULT_KEYS
    keys = [key for key in source_keys if key in BY_KEY]
    return keys or DEFAULT_KEYS


def _rerank(tracks: list[Track], keyword: str) -> list[Track]:
    """把原唱/完整时长排到翻唱、DJ、伴奏和过短片段前面。"""
    target = normalize_for_match(keyword)
    tokens = [normalize_for_match(part) for part in keyword.split() if normalize_for_match(part)]
    title_token = tokens[0] if tokens else target

    def score(track: Track) -> tuple[int, int, int, int, int, int, int, int]:
        title = normalize_for_match(track.title)
        artists = normalize_for_match(track.artist_text)
        haystack = title + artists
        matched = sum(1 for token in tokens if token and token in haystack)
        title_hits = sum(1 for token in tokens if token and token in title)
        artist_hits = sum(1 for token in tokens if token and token in artists)
        # 标题等于整句关键词，或等于关键词里的歌名部分
        exact = 2 if title == target else (1 if title_token and title == title_token else 0)
        all_tokens = 1 if tokens and matched == len(tokens) else 0
        penalty = rank_penalty(track)
        duration_bonus = duration_rank_bonus(track)
        return (
            exact,
            -penalty,
            duration_bonus,
            all_tokens,
            title_hits,
            artist_hits,
            matched,
            1 if track.lossless else 0,
        )

    # sorted 是稳定的，分数相同的曲目保持音源原本的相关性顺序
    return sorted(tracks, key=score, reverse=True)
