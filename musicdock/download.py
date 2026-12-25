"""下载队列：解析直链 → 流式下载 → 打标/歌词 → 写入曲库。

同一个进程里最多跑 N 个任务（默认 2），所有进度通过内存事件推给前端 SSE。
下载先写 `.part`，完整校验后才改名，避免半截文件混进曲库。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from .config import DOWNLOAD_CHUNK, MUSIC_DIR, ensure_dirs
from .cover import resolve_cover, save_cover
from .http import FetchError, make_client, sniff_ext
from .library import Library
from .lyrics import LyricsService
from .matching import conservative_match, fallback_keywords, match_score
from .models import AudioTarget, Track
from .platform_utils import remove_file, replace_file
from .quality import (
    normalize_download_pref,
    prefer_lossless_for,
    quality_label,
    quality_matches_tier,
    strict_download_tier,
    tier_miss_message,
)
from .search import SearchService
from .sources import get_source
from .sources.base import SourceError
from .sources.kugou import is_rate_limit_error
from .tagging import embed_metadata, read_duration, save_lrc
from .textutils import FILENAME_FORMAT_ARTIST_TITLE, track_filename

class DownloadCancelled(Exception):
    """用户在下载过程中取消任务。"""


def _invoke_resolve(source, client, track, *, prefer_lossless: bool, target_quality: str):
    """只给声明了 target_quality 的音源传格式，避免旧签名被意外关键字打断。"""
    kwargs = {"prefer_lossless": prefer_lossless}
    try:
        params = inspect.signature(source.resolve).parameters
    except (TypeError, ValueError):
        params = {}
    param = params.get("target_quality")
    if param is not None and param.kind in (
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.KEYWORD_ONLY,
    ):
        kwargs["target_quality"] = target_quality
    return source.resolve(client, track, **kwargs)


def _accept_target(target: AudioTarget, tier: str) -> bool:
    return quality_matches_tier(target.quality, lossless=target.is_lossless, tier=tier)


_ACTIVE_STATES = {"queued", "resolving", "downloading", "tagging"}
_STATUS_TEXT = {
    "queued": "排队中",
    "resolving": "解析地址",
    "downloading": "下载中",
    "tagging": "写入标签",
    "done": "已完成",
    "failed": "失败",
    "canceled": "已取消",
}

# 公开地址下载：卡住时有限次续传/重试，不引入登录或会员解析
_DOWNLOAD_MAX_ATTEMPTS = 3
_DOWNLOAD_CONNECT_TIMEOUT = 15.0
_DOWNLOAD_READ_TIMEOUT = 30.0
_FALLBACK_SEARCH_LIMIT = 6
_FALLBACK_RESOLVE_LIMIT = 4
# 歌单兜底只查能对上流行歌曲的公开曲库。创意共享站点对中文歌单几乎对不上，
# 逐个搜索会把整个下载队列卡住。
_DOWNLOAD_FALLBACK_KEYS = ("netease", "qq", "kugou", "kuwo")


def _suspicious_payload(content_type: str, head: bytes) -> bool:
    """判断拿到的是不是错误页。

    Jamendo 这类站点会用 text/html 声明真正的音频文件，所以先看文件头：
    只要能认出音频容器就放行，认不出才结合 Content-Type 判错。
    """
    if sniff_ext(head):
        return False
    if content_type.startswith(("text/html", "application/json")):
        return True
    return head.lstrip().startswith((b"<", b"{", b"["))


# 与洛雪「下载目录存在同名文件时跳过」一致：文件还在且不是空壳就不再下。
SAME_NAME_MESSAGE = "存在同名文件，跳过下载"


def same_name_file(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 100
    except OSError:
        return False


def _discard(path: Path) -> None:
    """丢弃半截文件；Windows 上偶尔还被占用，删不掉就留着，不影响主流程。"""
    try:
        remove_file(path)
    except OSError:
        pass

@dataclass
class DownloadJob:
    track: Track
    quality_pref: str = "lossless"
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    status: str = "queued"
    bytes_done: int = 0
    bytes_total: int = 0
    speed: float = 0.0
    quality: str = ""
    ext: str = ""
    path: str = ""
    provider: str = ""
    note: str = ""
    error: str = ""
    created_at: float = field(default_factory=time.time)
    started_at: float = 0.0
    finished_at: float = 0.0
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event, repr=False)

    @property
    def active(self) -> bool:
        return self.status in _ACTIVE_STATES

    def to_dict(self) -> dict[str, Any]:
        percent = (
            round(self.bytes_done / self.bytes_total * 100, 1)
            if self.bytes_total
            else 0
        )
        return {
            "id": self.id,
            "track": self.track.to_dict(),
            "quality_pref": self.quality_pref,
            "status": self.status,
            "status_text": _STATUS_TEXT.get(self.status, self.status),
            "percent": min(100.0, percent),
            "bytes_done": self.bytes_done,
            "bytes_total": self.bytes_total,
            "speed": round(self.speed, 1),
            "quality": self.quality,
            "quality_label": quality_label(self.quality) if self.quality else "",
            "ext": self.ext,
            "path": self.path,
            "provider": self.provider,
            "note": self.note,
            "error": self.error,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
        }


class DownloadManager:
    def __init__(
        self,
        library: Library,
        search: SearchService,
        lyrics: LyricsService,
        concurrency: int = 2,
    ) -> None:
        self.library = library
        self.search = search
        self.lyrics = lyrics
        self.concurrency = max(1, min(concurrency, 4))
        self.jobs: dict[str, DownloadJob] = {}
        self.queue: asyncio.Queue[DownloadJob] = asyncio.Queue()
        self.subscribers: set[asyncio.Queue[dict]] = set()
        self._workers: list[asyncio.Task] = []
        self._client: httpx.AsyncClient | None = None
        self.resumed = 0

    async def start(self) -> None:
        # 盒盖睡眠后，复用的长连接经常已经断开。下载客户端每次重新建连。
        self._client = make_client(keepalive=0)
        self._restore()
        for index in range(self.concurrency):
            self._workers.append(asyncio.create_task(self._worker(index)))

    async def stop(self) -> None:
        self._persist()
        for worker in self._workers:
            worker.cancel()
        self._workers.clear()
        if self._client:
            await self._client.aclose()
            self._client = None

    # ---------- 对外接口 ----------

    def enqueue(self, tracks: Iterable[Track], quality_pref: str = "lossless") -> dict[str, Any]:
        """加入队列。同一首歌只保留一个进行中的任务，曲库里文件还在的不再下。"""
        quality_pref = normalize_download_pref(quality_pref)
        incoming = list(tracks)
        saved: set[str] = set()
        finder = getattr(self.library, "present_uids", None)
        if callable(finder):
            saved = set(finder(track.uid for track in incoming))
        created: list[DownloadJob] = []
        skipped_saved = 0
        skipped_queued = 0
        skipped_duplicate = 0
        seen: set[str] = set()
        for track in incoming:
            if track.uid in seen:
                skipped_duplicate += 1
                continue
            seen.add(track.uid)
            if track.uid in saved:
                skipped_saved += 1
                continue
            existing = next(
                (job for job in self.jobs.values() if job.track.uid == track.uid and job.active),
                None,
            )
            if existing:
                skipped_queued += 1
                continue
            job = DownloadJob(track=track, quality_pref=quality_pref)
            self.jobs[job.id] = job
            self.queue.put_nowait(job)
            created.append(job)
            self._emit({"type": "job", "job": job.to_dict()})
        self._persist()
        return {
            "jobs": [job.to_dict() for job in created],
            "count": len(created),
            "skipped_saved": skipped_saved,
            "skipped_queued": skipped_queued,
            "skipped_duplicate": skipped_duplicate,
        }

    def retry(self, job_id: str) -> dict[str, Any] | None:
        """失败或取消的任务可以再下一遍。下载时仍只找公开地址。"""
        job = self.jobs.get(job_id)
        if job is None or job.active or job.status not in {"failed", "canceled"}:
            return None
        report = self.enqueue([job.track], job.quality_pref)
        if report.get("count") or report.get("skipped_saved") or report.get("skipped_queued"):
            self.dismiss(job_id)
        return report

    def retry_failed(self) -> dict[str, Any]:
        """把最近失败的歌重新加入队列。同名跳过的不再自动重下。"""
        created: list[dict[str, Any]] = []
        skipped_saved = 0
        skipped_queued = 0
        skipped_duplicate = 0
        seen: set[str] = set()
        failed = sorted(
            (
                job
                for job in self.jobs.values()
                if job.status == "failed" and job.error != SAME_NAME_MESSAGE
            ),
            key=lambda job: job.finished_at or job.created_at,
            reverse=True,
        )
        for job in failed:
            if job.track.uid in seen:
                skipped_duplicate += 1
                self.dismiss(job.id)
                continue
            seen.add(job.track.uid)
            report = self.enqueue([job.track], job.quality_pref)
            created.extend(report.get("jobs") or [])
            skipped_saved += int(report.get("skipped_saved") or 0)
            skipped_queued += int(report.get("skipped_queued") or 0)
            skipped_duplicate += int(report.get("skipped_duplicate") or 0)
            if report.get("count") or report.get("skipped_saved") or report.get("skipped_queued"):
                self.dismiss(job.id)
        return {
            "jobs": created,
            "count": len(created),
            "skipped_saved": skipped_saved,
            "skipped_queued": skipped_queued,
            "skipped_duplicate": skipped_duplicate,
        }

    def dismiss(self, job_id: str) -> bool:
        """从队列记录里去掉已结束的任务。不会删除已经下载的文件。"""
        job = self.jobs.get(job_id)
        if job is None or job.active:
            return False
        self.jobs.pop(job_id, None)
        self._emit({"type": "job_removed", "id": job_id})
        self._persist()
        return True

    def clear_failed(self) -> dict[str, Any]:
        """清掉失败和取消的队列记录。已完成的记录和本地文件都保留。"""
        removed = [
            job.id
            for job in list(self.jobs.values())
            if not job.active and job.status in {"failed", "canceled"}
        ]
        for job_id in removed:
            self.jobs.pop(job_id, None)
            self._emit({"type": "job_removed", "id": job_id})
        if removed:
            self._persist()
        return {"removed": removed, "count": len(removed)}

    def cancel(self, job_id: str) -> bool:
        job = self.jobs.get(job_id)
        if not job or not job.active:
            return False
        job.cancel_event.set()
        if job.status == "queued":
            job.status = "canceled"
            job.finished_at = time.time()
            self._emit({"type": "job", "job": job.to_dict()})
            self._persist()
        return True

    def snapshot(self) -> dict[str, Any]:
        jobs = sorted(self.jobs.values(), key=lambda job: job.created_at, reverse=True)
        active = [job.to_dict() for job in jobs if job.active]
        recent = [job.to_dict() for job in jobs if not job.active][:30]
        payload: dict[str, Any] = {"active": active, "recent": recent, "concurrency": self.concurrency}
        if self.resumed:
            payload["resumed"] = self.resumed
        return payload

    def subscribe(self) -> asyncio.Queue[dict]:
        # 一次加入几百首时，进度事件不能把订阅挤掉，否则界面会永远停在「排队中」。
        queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=4000)
        self.subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict]) -> None:
        self.subscribers.discard(queue)

    def _emit(self, event: dict) -> None:
        for queue in list(self.subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
                try:
                    queue.put_nowait(event)
                except asyncio.QueueFull:
                    pass

    # ---------- 队列执行 ----------

    async def _worker(self, index: int) -> None:
        while True:
            job = await self.queue.get()
            try:
                if job.cancel_event.is_set():
                    job.status = "canceled"
                    job.finished_at = time.time()
                    self._emit({"type": "job", "job": job.to_dict()})
                    continue
                await self._process(job)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # 兜底，保证 worker 不退出
                self._fail(job, f"内部错误：{type(exc).__name__}")
            finally:
                self.queue.task_done()

    async def _process(self, job: DownloadJob) -> None:
        assert self._client is not None
        job.status = "resolving"
        job.started_at = time.time()
        self._emit({"type": "job", "job": job.to_dict()})

        prefer_lossless = prefer_lossless_for(job.quality_pref)
        tier = strict_download_tier(job.quality_pref)
        try:
            target = await self._resolve_target(job, prefer_lossless=prefer_lossless, tier=tier)
        except DownloadCancelled:
            self._cancel(job)
            return
        except asyncio.TimeoutError:
            self._fail(job, "解析下载地址超时，请稍后重试")
            return
        except Exception as exc:
            self._fail(job, str(exc) or "没有取到可下载地址")
            return

        if job.cancel_event.is_set():
            self._cancel(job)
            return
        if job.quality_pref == "lossless" and not target.is_lossless:
            lossless_note = f"该曲目无损不可用，已取最高音质 {quality_label(target.quality)}"
            job.note = f"{job.note}；{lossless_note}" if job.note else lossless_note

        job.quality = target.quality
        job.ext = target.ext
        job.provider = target.provider
        job.bytes_total = target.size
        job.status = "downloading"
        self._emit({"type": "job", "job": job.to_dict()})

        save_dir = Path(self.library.settings().get("save_dir") or MUSIC_DIR).expanduser()
        save_dir.mkdir(parents=True, exist_ok=True)
        name_format = self.library.settings().get("filename_format") or FILENAME_FORMAT_ARTIST_TITLE
        filename = track_filename(job.track.artists, job.track.title, target.ext, name_format)
        final_path = save_dir / filename
        if same_name_file(final_path):
            self._fail(job, SAME_NAME_MESSAGE)
            return
        if final_path.exists():
            _discard(final_path)
        # 保留真实扩展名，mutagen 靠后缀选择解析器
        part_path = final_path.with_name(f"{final_path.stem}.part{final_path.suffix}")

        try:
            size = await self._stream_to_file(job, target, part_path)
        except DownloadCancelled:
            _discard(part_path)
            self._cancel(job)
            return
        except Exception as exc:
            _discard(part_path)
            if job.cancel_event.is_set():
                self._cancel(job)
            else:
                self._fail(job, str(exc) or "下载失败")
            return

        if target.ext != job.ext:
            # 服务器实际返回的容器与 URL 后缀不一致时，以真实格式为准
            job.ext = target.ext
            final_path = save_dir / track_filename(
                job.track.artists, job.track.title, target.ext, name_format
            )
            if same_name_file(final_path):
                _discard(part_path)
                self._fail(job, SAME_NAME_MESSAGE)
                return

        if job.cancel_event.is_set():
            _discard(part_path)
            self._cancel(job)
            return
        if same_name_file(final_path):
            _discard(part_path)
            self._fail(job, SAME_NAME_MESSAGE)
            return

        # 有些站点会返回 10~30 秒试听片段，不能当完整歌曲收进曲库
        actual_duration = read_duration(part_path)
        if job.track.duration >= 30 and actual_duration:
            short_limit = min(job.track.duration * 0.6, job.track.duration - 15)
            if actual_duration < short_limit:
                _discard(part_path)
                self._fail(
                    job,
                    f"只拿到 {actual_duration:.0f} 秒试听片段（完整 {job.track.duration} 秒），已丢弃",
                )
                return
            if actual_duration and size * 8 / actual_duration < 48_000:
                _discard(part_path)
                self._fail(job, "音频码率异常，疑似试听片段或错误文件，已丢弃")
                return

        job.status = "tagging"
        job.bytes_done = size
        job.bytes_total = size
        self._emit({"type": "job", "job": job.to_dict()})

        cover, _ = await resolve_cover(self._client, job.track)
        lyric_payload = {"lrc": "", "translated": False}
        try:
            lyric_payload = await asyncio.wait_for(
                self.lyrics.get(self._client, job.track), timeout=15
            )
        except Exception:
            pass
        lrc = str(lyric_payload.get("lrc") or "")
        embed_metadata(part_path, job.track, lrc, cover)
        replace_file(part_path, final_path)
        save_lrc(final_path, lrc)
        save_cover(final_path, cover)
        size = final_path.stat().st_size

        item = self.library.add(
            uid=job.track.uid,
            source=job.track.source,
            source_id=job.track.source_id,
            title=job.track.title,
            artists=job.track.artists,
            album=job.track.album,
            quality=job.quality,
            ext=target.ext,
            path=final_path,
            size=size,
            duration=job.track.duration,
            cover_url=job.track.cover_url,
            provider=target.provider,
            lyrics=bool(lrc.strip()),
        )
        job.path = str(final_path)
        job.status = "done"
        job.finished_at = time.time()
        job.speed = 0.0
        self._emit({"type": "job", "job": job.to_dict()})
        self._emit({"type": "library", "item": item})
        self._persist()

    async def _resolve_target(
        self, job: DownloadJob, *, prefer_lossless: bool, tier: str = ""
    ) -> AudioTarget:
        """先解析原选音源；公开地址拿不到时，再按标题/歌手/时长去其他公开源兜底。"""
        assert self._client is not None
        source = get_source(job.track.source)
        primary_error: Exception | None = None
        try:
            target = await asyncio.wait_for(
                _invoke_resolve(
                    source,
                    self._client,
                    job.track,
                    prefer_lossless=prefer_lossless,
                    target_quality=tier,
                ),
                timeout=18,
            )
            if _accept_target(target, tier):
                return target
            primary_error = SourceError(tier_miss_message(tier))
        except asyncio.TimeoutError as exc:
            primary_error = exc
        except Exception as exc:
            primary_error = exc

        if job.cancel_event.is_set():
            raise DownloadCancelled

        fallback = await self._resolve_cross_source(
            job, prefer_lossless=prefer_lossless, primary_error=primary_error, tier=tier
        )
        if fallback is not None:
            return fallback

        if primary_error is not None:
            if isinstance(primary_error, asyncio.TimeoutError):
                message = "解析下载地址超时"
            else:
                message = str(primary_error) or "没有取到可下载地址"
            if job.note and (
                "找到相近曲目但均无公开地址" in job.note or is_rate_limit_error(job.note)
            ):
                raise SourceError(f"{message}；{job.note}")
            raise SourceError(
                f"{message}；已尝试其他公开音源，未找到标题/歌手/时长接近且可公开下载的匹配曲目"
            )
        raise SourceError("没有取到可下载地址")

    async def _resolve_cross_source(
        self,
        job: DownloadJob,
        *,
        prefer_lossless: bool,
        primary_error: Exception | None,
        tier: str = "",
    ) -> AudioTarget | None:
        """跨音源公开兜底：只使用公开搜索与公开直链，不做会员解析。"""
        assert self._client is not None
        original = job.track
        keywords = fallback_keywords(original)
        keys = [key for key in _DOWNLOAD_FALLBACK_KEYS if key != original.source]
        if not keys or not keywords:
            return None

        job.note = "原选音源无公开地址，正在其他公开音源中匹配…"
        self._emit({"type": "job", "job": job.to_dict()})

        async def search_one(key: str) -> list[Track]:
            try:
                source = get_source(key)
            except Exception:
                return []
            found: list[Track] = []
            seen: set[str] = set()
            for keyword in keywords:
                try:
                    batch = await asyncio.wait_for(
                        source.search(self._client, keyword, _FALLBACK_SEARCH_LIMIT),
                        timeout=8,
                    )
                except Exception:
                    continue
                for track in batch:
                    if track.uid in seen:
                        continue
                    seen.add(track.uid)
                    found.append(track)
            return [track for track in found if conservative_match(original, track)]

        grouped = await asyncio.gather(*(search_one(key) for key in keys))
        candidates: list[Track] = []
        seen: set[str] = set()
        for found in grouped:
            for track in found:
                if track.uid in seen:
                    continue
                seen.add(track.uid)
                candidates.append(track)

        if not candidates:
            return None

        candidates.sort(key=lambda track: match_score(original, track), reverse=True)
        self.search.remember(candidates)

        last_resolve_error = ""
        rate_limited_sources: set[str] = set()
        attempts = 0
        # 兜底要尽快拿到能下的公开文件。只有用户指定「只要无损」时才继续找无损。
        fallback_lossless = prefer_lossless and tier == "flac"
        for candidate in candidates:
            if attempts >= _FALLBACK_RESOLVE_LIMIT:
                break
            if job.cancel_event.is_set():
                raise DownloadCancelled
            if candidate.source in rate_limited_sources:
                continue
            attempts += 1
            source = get_source(candidate.source)
            try:
                target = await asyncio.wait_for(
                    _invoke_resolve(
                        source,
                        self._client,
                        candidate,
                        prefer_lossless=fallback_lossless,
                        target_quality=tier,
                    ),
                    timeout=10,
                )
            except Exception as exc:
                last_resolve_error = str(exc) or type(exc).__name__
                if is_rate_limit_error(last_resolve_error):
                    rate_limited_sources.add(candidate.source)
                continue
            if not _accept_target(target, tier):
                last_resolve_error = tier_miss_message(tier)
                continue

            reason = str(primary_error) if primary_error else "没有公开地址"
            job.note = (
                f"原选音源「{original.source}」不可用（{reason}）；"
                f"已改用公开音源「{candidate.source}」的匹配曲目"
                f"（标题/歌手/时长接近，非原选条目）"
            )
            # 曲库与标签按实际下载到的公开条目记录，避免把会员源 uid 写成已下载
            job.track = candidate
            self._emit({"type": "job", "job": job.to_dict()})
            return target

        if last_resolve_error:
            if is_rate_limit_error(last_resolve_error):
                job.note = f"原选音源不可用；{last_resolve_error}"
            else:
                job.note = (
                    f"原选音源不可用；公开音源找到相近曲目但均无公开地址"
                    f"（{last_resolve_error}）"
                )
            self._emit({"type": "job", "job": job.to_dict()})
        return None

    async def _stream_to_file(
        self, job: DownloadJob, target: AudioTarget, part_path: Path
    ) -> int:
        """流式下载；读超时或断线时优先 HTTP Range 续传，否则有限次整段重试。"""
        assert self._client is not None
        expected = int(target.size or 0)
        last_error: Exception | None = None

        for attempt in range(_DOWNLOAD_MAX_ATTEMPTS):
            if job.cancel_event.is_set():
                raise DownloadCancelled
            existing = part_path.stat().st_size if part_path.exists() else 0
            # 非续传轮次从零开始，避免半截坏数据一直拼下去
            resume_from = existing if existing > 0 and attempt > 0 else 0
            if resume_from == 0 and part_path.exists():
                _discard(part_path)
                existing = 0

            try:
                written = await self._stream_once(
                    job, target, part_path, resume_from=resume_from
                )
            except DownloadCancelled:
                raise
            except Exception as exc:
                last_error = exc
                if attempt >= _DOWNLOAD_MAX_ATTEMPTS - 1:
                    break
                job.note = (
                    f"下载中断，正在重试（{attempt + 2}/{_DOWNLOAD_MAX_ATTEMPTS}）…"
                    if not (job.note and "改用公开音源" in job.note)
                    else job.note
                )
                # 保留已有 .part，下一轮尝试 Range 续传
                self._emit({"type": "job", "job": job.to_dict()})
                await asyncio.sleep(0.6 * (attempt + 1))
                continue

            if written < 32 * 1024:
                last_error = FetchError("文件太小，可能只拿到了试听片段或错误页")
                _discard(part_path)
                if attempt >= _DOWNLOAD_MAX_ATTEMPTS - 1:
                    break
                continue

            if expected and written + 64 * 1024 < expected and written < expected * 0.95:
                # 明显小于宣称体积，当作卡住/截断，下一轮续传
                last_error = FetchError(
                    f"下载不完整（{written}/{expected} 字节），准备续传"
                )
                if attempt >= _DOWNLOAD_MAX_ATTEMPTS - 1:
                    break
                self._emit({"type": "job", "job": job.to_dict()})
                await asyncio.sleep(0.6 * (attempt + 1))
                continue

            return written

        if last_error is not None:
            raise last_error
        raise FetchError("下载失败")

    async def _stream_once(
        self,
        job: DownloadJob,
        target: AudioTarget,
        part_path: Path,
        *,
        resume_from: int,
    ) -> int:
        assert self._client is not None
        headers = {
            **(target.headers or {}),
            "Accept": "*/*",
        }
        if resume_from > 0:
            headers["Range"] = f"bytes={resume_from}-"

        request = self._client.build_request(
            "GET",
            target.url,
            headers=headers,
            timeout=httpx.Timeout(
                _DOWNLOAD_READ_TIMEOUT,
                connect=_DOWNLOAD_CONNECT_TIMEOUT,
                read=_DOWNLOAD_READ_TIMEOUT,
            ),
        )
        response = await self._client.send(request, stream=True)
        try:
            status = response.status_code
            if status >= 400:
                raise FetchError(f"音频地址返回 HTTP {status}")

            # 服务器忽略 Range 时会回 200；这时整段重写，不能接着半截文件拼
            if resume_from > 0 and status == 200:
                _discard(part_path)
                resume_from = 0
            elif resume_from > 0 and status not in {206, 200}:
                raise FetchError(f"续传失败：HTTP {status}")

            content_type = response.headers.get("Content-Type", "").lower()
            content_length = int(response.headers.get("Content-Length") or 0)
            if status == 206:
                content_range = response.headers.get("Content-Range", "")
                # bytes start-end/total
                total = 0
                if "/" in content_range:
                    tail = content_range.rsplit("/", 1)[-1]
                    if tail.isdigit():
                        total = int(tail)
                job.bytes_total = total or (resume_from + content_length) or target.size
            else:
                job.bytes_total = content_length or target.size

            written = resume_from
            job.bytes_done = written
            head = b""
            last_emit = 0.0
            speed_window: list[tuple[float, int]] = [(time.monotonic(), written)]
            mode = "ab" if resume_from > 0 else "wb"
            with part_path.open(mode) as handle:
                async for chunk in response.aiter_bytes(DOWNLOAD_CHUNK):
                    if job.cancel_event.is_set():
                        raise DownloadCancelled
                    if not chunk:
                        continue
                    if resume_from == 0 and len(head) < 64:
                        head += chunk[: 64 - len(head)]
                        if len(head) >= 16:
                            detected = sniff_ext(head)
                            if detected and target.ext == "mp3":
                                target.ext = detected
                            if not detected and _suspicious_payload(content_type, head):
                                raise FetchError("下载到的内容不是音频（解析地址已失效）")
                    handle.write(chunk)
                    written += len(chunk)
                    job.bytes_done = written
                    now = time.monotonic()
                    speed_window.append((now, written))
                    speed_window = [item for item in speed_window if now - item[0] <= 2.0]
                    if len(speed_window) >= 2:
                        elapsed = speed_window[-1][0] - speed_window[0][0]
                        if elapsed > 0.2:
                            job.speed = (speed_window[-1][1] - speed_window[0][1]) / elapsed
                    if now - last_emit >= 0.35:
                        last_emit = now
                        self._emit({"type": "job", "job": job.to_dict()})
            return written
        finally:
            await response.aclose()

    def _fail(self, job: DownloadJob, message: str) -> None:
        job.status = "failed"
        job.error = message
        job.finished_at = time.time()
        job.speed = 0.0
        self._emit({"type": "job", "job": job.to_dict()})
        self._persist()

    def _cancel(self, job: DownloadJob) -> None:
        job.status = "canceled"
        job.finished_at = time.time()
        job.speed = 0.0
        self._emit({"type": "job", "job": job.to_dict()})
        self._persist()

    def _queue_path(self) -> Path | None:
        library_path = getattr(self.library, "path", None)
        if not library_path:
            return None
        return Path(library_path).with_name("download_queue.json")

    def _record(self, job: DownloadJob) -> dict[str, Any]:
        payload = job.to_dict()
        if job.track.extra:
            payload["track"]["extra"] = job.track.extra
        return payload

    def _persist(self) -> None:
        """把没下完的任务写到磁盘。退出或进程被关掉后，下次启动还能接着下。"""
        path = self._queue_path()
        if path is None:
            return
        jobs = sorted(self.jobs.values(), key=lambda job: job.created_at)
        payload = {
            "active": [self._record(job) for job in jobs if job.active],
            "recent": [self._record(job) for job in jobs if not job.active][-30:],
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".json.tmp")
            temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            temporary.replace(path)
        except OSError:
            return

    def _restore(self) -> None:
        path = self._queue_path()
        if path is None or not path.is_file():
            return
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(payload, dict):
            return
        active = payload.get("active") if isinstance(payload.get("active"), list) else []
        recent = payload.get("recent") if isinstance(payload.get("recent"), list) else []
        restored: list[DownloadJob] = []
        for record in recent:
            job = self._job_from_record(record)
            if job is None or job.id in self.jobs:
                continue
            if job.active:
                job.status = "failed"
                job.error = job.error or "上次未完成"
            self.jobs[job.id] = job
        uids = []
        pending: list[DownloadJob] = []
        for record in active:
            job = self._job_from_record(record)
            if job is None or job.id in self.jobs:
                continue
            pending.append(job)
            uids.append(job.track.uid)
        saved: set[str] = set()
        finder = getattr(self.library, "present_uids", None)
        if callable(finder) and uids:
            saved = set(finder(uids))
        for job in pending:
            if job.track.uid in saved:
                continue
            job.status = "queued"
            job.bytes_done = 0
            job.bytes_total = 0
            job.speed = 0.0
            job.error = ""
            job.finished_at = 0.0
            job.note = "继续上次未完成的下载"
            job.cancel_event = asyncio.Event()
            self.jobs[job.id] = job
            self.queue.put_nowait(job)
            restored.append(job)
        self.resumed = len(restored)
        remember = getattr(self.search, "remember", None)
        if restored and callable(remember):
            remember([job.track for job in restored])
        if pending:
            self._persist()

    def _job_from_record(self, record: Any) -> DownloadJob | None:
        if not isinstance(record, dict):
            return None
        track_payload = record.get("track")
        if not isinstance(track_payload, dict):
            return None
        if not track_payload.get("source") or not track_payload.get("source_id"):
            return None
        try:
            track = Track.from_dict(track_payload)
        except (TypeError, ValueError):
            return None
        job_id = str(record.get("id") or "").strip() or uuid.uuid4().hex[:12]
        try:
            created_at = float(record.get("created_at") or time.time())
        except (TypeError, ValueError):
            created_at = time.time()
        status = str(record.get("status") or "queued")
        if status not in _STATUS_TEXT:
            status = "queued"
        try:
            finished_at = float(record.get("finished_at") or 0)
        except (TypeError, ValueError):
            finished_at = 0.0
        return DownloadJob(
            track=track,
            quality_pref=normalize_download_pref(str(record.get("quality_pref") or "lossless")),
            id=job_id,
            status=status,
            quality=str(record.get("quality") or ""),
            ext=str(record.get("ext") or ""),
            path=str(record.get("path") or ""),
            provider=str(record.get("provider") or ""),
            note=str(record.get("note") or ""),
            error=str(record.get("error") or ""),
            created_at=created_at,
            finished_at=finished_at,
        )
