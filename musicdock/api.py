"""FastAPI 应用：搜索、歌词、下载队列、曲库与设置。"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.responses import Response as StarletteResponse
from starlette.types import Scope
from pydantic import BaseModel, Field

from . import __version__
from .account_sync import (
    TOKEN_RE,
    clear_account,
    cms_account_request,
    load_account,
    save_account,
)
from .config import APP_CN, APP_NAME, HOME_DIR, MUSIC_DIR, PUBLIC, ensure_dirs
from .cover import cover_extension, cover_mime, fetch_image
from .download import DownloadManager
from .http import make_client
from .library import Library, normalize_playlist_track
from .lyrics import LyricsService
from .models import Track
from .platform_utils import open_folder, open_official_site, remove_file, reveal_path
from .update import current_platform
from .preview import resolve_for_preview
from .playlist import (
    fetch_playlist,
    fetch_playlist_by_id,
    list_browse_catalog,
    list_netease_plaza,
    search_playlists,
)
from .search import SearchService
from .session_store import SessionStore, empty_session
from .tagging import read_cover, read_lyrics
from .update import UpdateError, apply_update, check_update
from .textutils import FILENAME_FORMATS, FILENAME_FORMAT_ARTIST_TITLE, sanitize_filename
import httpx

from .sources import BY_KEY, get_source, source_infos
from .sources import mirrors
from .sources.base import SourceError

def _resolve_web_dir() -> Path:
    """PyInstaller 打包后静态文件在 _MEIPASS/web，源码运行时在项目根目录。

    安卓版会先把界面文件解到应用目录，再通过 MUSICDOCK_WEB_DIR 告诉后端。
    """
    override = os.getenv("MUSICDOCK_WEB_DIR")
    if override:
        return Path(override).expanduser().resolve()
    base = getattr(sys, "_MEIPASS", None)
    if base:
        bundled = Path(base) / "web"
        if bundled.is_dir():
            return bundled
    return Path(__file__).resolve().parent.parent / "web"


WEB_DIR = _resolve_web_dir()
_NO_STORE = {"Cache-Control": "no-store"}


class NoStoreStaticFiles(StaticFiles):
    """桌面窗口会把旧版页面缓存在本机。界面文件每次都重新读取，避免退出后再打开还是旧界面。"""

    async def get_response(self, path: str, scope: Scope) -> StarletteResponse:
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-store"
        return response
_AUDIO_TYPES = {
    "mp3": "audio/mpeg",
    "flac": "audio/flac",
    "m4a": "audio/mp4",
    "ogg": "audio/ogg",
    "wav": "audio/wav",
    "aiff": "audio/aiff",
}


class SessionUpdate(BaseModel):
    search_history: list[str] | None = None
    keyword: str | None = None
    results: list[dict[str, Any]] | None = None
    browse: dict[str, Any] | None = None
    play_queue: list[dict[str, Any]] | None = None
    play_index: int | None = None
    playing: dict[str, Any] | None = None
    play_position: float | None = None
    play_memory: dict[str, Any] | None = None


class HistoryRequest(BaseModel):
    keyword: str = ""


class RememberRequest(BaseModel):
    tracks: list[dict[str, Any]] = Field(default_factory=list)


class DownloadRequest(BaseModel):
    items: list[dict[str, Any]] = Field(default_factory=list)
    quality: str = "lossless"


class PlaylistRequest(BaseModel):
    url: str | None = None
    source: str | None = None
    id: str | None = None
    kind: str = "playlist"  # playlist | chart


class PlaylistSearchRequest(BaseModel):
    query: str
    limit_per_source: int = Field(default=1000, ge=1, le=1000)
    sources: list[str] | None = None


class PlazaRequest(BaseModel):
    cat: str = "全部"
    limit: int = Field(default=16, ge=1, le=50)
    offset: int = Field(default=0, ge=0)


class SettingsUpdate(BaseModel):
    save_dir: str | None = None
    concurrency: int | None = Field(default=None, ge=1, le=4)
    mirror_enabled: bool | None = None
    quality_pref: str | None = None
    filename_format: str | None = None
    listen_download: bool | None = None


class MinePlaylistCreate(BaseModel):
    name: str = ""


class MinePlaylistRename(BaseModel):
    name: str = ""


class MinePlaylistTracks(BaseModel):
    tracks: list[dict[str, Any]] = Field(default_factory=list)


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_dirs()
    library = Library()
    settings = library.settings()
    mirrors.set_enabled(settings.get("mirror_enabled", "1") == "1")
    search = SearchService(cache_path=HOME_DIR / "track_cache.json")
    session = SessionStore(HOME_DIR / "session.json")
    lyrics = LyricsService()
    manager = DownloadManager(
        library=library,
        search=search,
        lyrics=lyrics,
        concurrency=int(settings.get("concurrency", "2") or 2),
    )
    await manager.start()
    app.state.library = library
    app.state.search = search
    app.state.session = session
    app.state.lyrics = lyrics
    app.state.manager = manager
    app.state.started_at = time.time()
    try:
        yield
    finally:
        await manager.stop()


def create_app() -> FastAPI:
    app = FastAPI(
        title="MusicDock API",
        description="本地优先的多音源音乐搜索与下载工作台",
        version=__version__,
        lifespan=lifespan,
    )
    if WEB_DIR.exists():
        app.mount("/static", NoStoreStaticFiles(directory=WEB_DIR), name="static")

    if PUBLIC:
        @app.middleware("http")
        async def public_guard(request: Request, call_next):
            path = request.url.path
            method = request.method.upper()
            blocked = (
                path.startswith("/api/downloads")
                or path.startswith("/api/library")
                or path.startswith("/api/playlists")
                or path.startswith("/api/account")
                or path.startswith("/api/update")
                or path in {"/api/open-folder", "/api/open-site"}
                or (path == "/api/settings" and method != "GET")
            )
            if blocked:
                return JSONResponse({"detail": "网页版只提供搜索、试听、收藏和自建歌单"}, status_code=403)
            if path.startswith("/api/session"):
                # 公开网页不能共用一份播放记录，否则访客会看到别人的搜索和正在播放。
                return JSONResponse(empty_session())
            return await call_next(request)

    @app.get("/app-return", include_in_schema=False)
    async def app_return(port: int = Query(8765, ge=1, le=65535)):
        """登录完成后，把这台设备的同步凭证交回本机音乐坞。"""
        html = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>回到音乐坞</title>
<style>
body{{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#070908;color:#f6f1e7;font-family:system-ui,sans-serif}}
main{{max-width:28rem;padding:28px}}
p{{line-height:1.7;color:#c8c2b6}}
a{{color:#d89a63}}
</style></head><body><main>
<h1>正在回到音乐坞</h1>
<p id="status">正在确认登录…</p>
</main>
<script>
const port = {port};
const status = document.getElementById("status");
async function cms(path, options) {{
  const response = await fetch("https://cp.ak129.cn" + path, Object.assign({{credentials:"include"}}, options || {{}}));
  let payload = {{}};
  try {{ payload = await response.json(); }} catch (e) {{}}
  return {{response, payload}};
}}
(async function () {{
  try {{
    const current = await cms("/api/user/current");
    if (!current.payload || current.payload.code !== 0) {{
      status.textContent = "还没有登录成功。请回到音乐坞，再点一次登录。";
      return;
    }}
    const csrf = await cms("/api/interact/csrf");
    const token = csrf.payload && csrf.payload.data ? csrf.payload.data.token : "";
    const created = await cms("/api/user/music-device-token", {{
      method: "POST",
      headers: {{"Content-Type": "application/json", "X-CSRF-TOKEN": token || ""}},
      body: JSON.stringify({{label: "音乐坞"}})
    }});
    const device = created.payload && created.payload.data ? created.payload.data.token : "";
    if (!device) {{
      status.textContent = (created.payload && created.payload.msg) || "没有拿到同步凭证，请回到音乐坞重试。";
      return;
    }}
    location.replace("http://127.0.0.1:" + port + "/api/account/claim?token=" + encodeURIComponent(device));
  }} catch (error) {{
    status.textContent = "网络不通，请回到音乐坞再试一次。";
  }}
}})();
</script></body></html>"""
        return HTMLResponse(html, headers=_NO_STORE)

    @app.get("/", include_in_schema=False)
    async def index():
        target = WEB_DIR / "index.html"
        if not target.exists():
            raise HTTPException(status_code=404, detail="前端文件缺失")
        return FileResponse(target, headers=_NO_STORE)

    @app.get("/api/health")
    async def health(request: Request):
        manager: DownloadManager = request.app.state.manager
        library: Library = request.app.state.library
        return {
            "app": APP_NAME,
            "app_cn": APP_CN,
            "version": __version__,
            "uptime": int(time.time() - request.app.state.started_at),
            "sources": len(BY_KEY),
            "active_jobs": len(manager.snapshot()["active"]),
            "library": library.stats(),
            "music_dir": "" if PUBLIC else str(manager.library.settings().get("save_dir", MUSIC_DIR)),
            "mirror_enabled": mirrors.mirror_available(),
            "platform": current_platform(),
            "public": PUBLIC,
        }

    @app.get("/api/sources")
    async def sources():
        return {"sources": source_infos()}

    @app.get("/api/search")
    async def search(
        request: Request,
        q: str = Query(..., min_length=1, max_length=100),
        sources: str = "",
        limit: int = Query(12, ge=1, le=30),
    ):
        keys = [key.strip() for key in sources.split(",") if key.strip()] or None
        search_service: SearchService = request.app.state.search
        async with make_client() as client:
            return await search_service.search_all(client, q.strip(), keys, limit)

    @app.get("/api/search/stream")
    async def search_stream(
        request: Request,
        q: str = Query(..., min_length=1, max_length=100),
        sources: str = "",
        limit: int = Query(12, ge=1, le=30),
    ):
        keys = [key.strip() for key in sources.split(",") if key.strip()] or None
        search_service: SearchService = request.app.state.search

        async def event_generator():
            async with make_client() as client:
                try:
                    async for event in search_service.stream(client, q.strip(), keys, limit):
                        if await request.is_disconnected():
                            break
                        yield _sse(event)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    yield _sse({"type": "error", "message": f"搜索中断：{exc}"})

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get("/api/track/{uid:path}")
    async def track_detail(request: Request, uid: str):
        track = _require_track(request, uid)
        return {"track": track.to_dict()}

    @app.get("/api/lyrics/{uid:path}")
    async def lyrics(request: Request, uid: str):
        track = _require_track(request, uid)
        service: LyricsService = request.app.state.lyrics
        async with make_client() as client:
            payload = await service.get(client, track)
        return {"track": track.to_dict(), "lyrics": payload, **payload}

    @app.get("/api/preview/{uid:path}")
    async def preview(request: Request, uid: str):
        """试听代理：替浏览器补上 Referer/Range，避免第三方直链防盗链。"""
        track = _require_track(request, uid)
        if request.query_params.get("probe") == "1":
            client = make_client()
            try:
                target, switched_from = await asyncio.wait_for(
                    resolve_for_preview(client, track), timeout=28
                )
                direct = target.url if str(target.url).startswith(("http://", "https://")) else ""
                return {"ok": True, "from": switched_from, "url": direct}
            except Exception as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc
            finally:
                await client.aclose()

        client = make_client()
        upstream = None
        switched_from = ""
        try:
            target, switched_from = await asyncio.wait_for(
                resolve_for_preview(client, track), timeout=28
            )
            headers = dict(target.headers or {})
            range_header = request.headers.get("range")
            if range_header:
                headers["Range"] = range_header
            upstream_request = client.build_request(
                "GET",
                target.url,
                headers=headers,
                timeout=httpx.Timeout(60.0, connect=15.0, read=60.0),
            )
            upstream = await client.send(upstream_request, stream=True)
            if upstream.status_code >= 400:
                raise HTTPException(
                    status_code=502,
                    detail=f"试听源返回 HTTP {upstream.status_code}",
                )
            passthrough = {}
            for key in ("content-type", "content-length", "content-range", "accept-ranges"):
                value = upstream.headers.get(key)
                if value:
                    passthrough[key] = value
            # 不要沿用音源的缓存头。试听地址会过期，部分响应也不能被播放器当成整首歌。
            passthrough["Cache-Control"] = "no-store"
            if switched_from:
                passthrough["X-MusicDock-Preview-From"] = switched_from

            async def body():
                try:
                    async for chunk in upstream.aiter_raw():
                        yield chunk
                finally:
                    await upstream.aclose()
                    await client.aclose()

            return StreamingResponse(
                body(), status_code=upstream.status_code, headers=passthrough
            )
        except HTTPException:
            if upstream is not None:
                await upstream.aclose()
            await client.aclose()
            raise
        except Exception as exc:
            if upstream is not None:
                await upstream.aclose()
            await client.aclose()
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.get("/api/session")
    async def get_session(request: Request):
        store: SessionStore = request.app.state.session
        return store.load()

    @app.put("/api/session")
    async def put_session(request: Request, payload: SessionUpdate):
        store: SessionStore = request.app.state.session
        patch = (
            payload.model_dump(exclude_unset=True)
            if hasattr(payload, "model_dump")
            else payload.dict(exclude_unset=True)
        )
        return store.update(patch)

    @app.post("/api/session/history")
    async def add_search_history(request: Request, payload: HistoryRequest):
        store: SessionStore = request.app.state.session
        return store.add_history(payload.keyword)

    @app.delete("/api/session/history")
    async def delete_search_history(request: Request, keyword: str = ""):
        store: SessionStore = request.app.state.session
        if keyword.strip():
            return store.remove_history(keyword)
        return store.clear_history()

    @app.post("/api/tracks/remember")
    async def remember_tracks(request: Request, payload: RememberRequest):
        """前端把当前列表里的歌交回服务端。睡眠或重启后，试听和下载仍能找到这些歌。"""
        if len(payload.tracks) > 10000:
            raise HTTPException(status_code=400, detail="一次最多记住 10000 首")
        search_service: SearchService = request.app.state.search
        tracks: list[Track] = []
        for item in payload.tracks:
            if not isinstance(item, dict) or not item.get("source") or not item.get("source_id"):
                continue
            tracks.append(Track.from_dict(item))
        if tracks:
            search_service.remember(tracks)
        return {"count": len(tracks)}

    @app.post("/api/downloads")
    async def enqueue_downloads(request: Request, payload: DownloadRequest):
        if not payload.items:
            raise HTTPException(status_code=400, detail="没有选择歌曲")
        if len(payload.items) > 400:
            raise HTTPException(status_code=400, detail="一次最多 400 首，请分批加入")
        search_service: SearchService = request.app.state.search
        manager: DownloadManager = request.app.state.manager
        tracks: list[Track] = []
        for item in payload.items:
            track = _resolve_item(search_service, item)
            if track and track.source in BY_KEY:
                tracks.append(track)
        if not tracks:
            raise HTTPException(status_code=404, detail="搜索结果已过期，请重新搜索")
        search_service.remember(tracks)
        return manager.enqueue(tracks, payload.quality)

    @app.get("/api/downloads")
    async def download_snapshot(request: Request):
        manager: DownloadManager = request.app.state.manager
        return manager.snapshot()

    @app.post("/api/downloads/retry-failed")
    async def retry_failed_downloads(request: Request):
        manager: DownloadManager = request.app.state.manager
        return manager.retry_failed()

    @app.post("/api/downloads/clear-failed")
    async def clear_failed_downloads(request: Request):
        manager: DownloadManager = request.app.state.manager
        return manager.clear_failed()

    @app.post("/api/downloads/{job_id}/retry")
    async def retry_download(request: Request, job_id: str):
        manager: DownloadManager = request.app.state.manager
        report = manager.retry(job_id)
        if report is None:
            raise HTTPException(status_code=404, detail="这首歌现在不能重新下载")
        return report

    @app.delete("/api/downloads/{job_id}")
    async def cancel_download(request: Request, job_id: str):
        manager: DownloadManager = request.app.state.manager
        if manager.cancel(job_id):
            return {"canceled": job_id}
        if manager.dismiss(job_id):
            return {"removed": job_id}
        raise HTTPException(status_code=404, detail="任务不存在或还在下载")

    @app.get("/api/events")
    async def events(request: Request):
        manager: DownloadManager = request.app.state.manager

        async def generator():
            queue = manager.subscribe()
            try:
                yield _sse({"type": "snapshot", "data": manager.snapshot()})
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=15)
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
                        continue
                    yield _sse(event)
            finally:
                manager.unsubscribe(queue)

        return StreamingResponse(
            generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get("/api/library")
    async def library_list(
        request: Request,
        q: str = "",
        limit: int = Query(200, ge=1, le=20000),
    ):
        library: Library = request.app.state.library
        return {
            "items": library.list(limit=limit, query=q.strip()),
            "stats": library.stats(),
        }

    @app.delete("/api/library/{item_id}")
    async def library_delete(request: Request, item_id: int, delete_file: bool = True):
        library: Library = request.app.state.library
        item = library.get(item_id)
        if not item:
            raise HTTPException(status_code=404, detail="记录不存在")
        if delete_file:
            path = Path(item["path"])
            suffix = path.suffix.lower().lstrip(".")
            if path.is_file() and suffix in _AUDIO_TYPES:
                try:
                    # Windows 上文件正在被播放器读或被杀毒扫描时会短暂锁住，
                    # remove_file 会退避重试；仍然失败就明确告诉前端，别只丢一个 500。
                    remove_file(path)
                except OSError as exc:
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            "文件正被其它程序占用（可能还在播放），"
                            "请先停止播放再删除。"
                            f"（{exc.strerror or exc}）"
                        ),
                    ) from exc
                # 同名的 .lrc 和封面图是归档时一起落的，删歌时一起收走；
                # 封面可能正被看图工具打开，删不掉就算了，不影响删歌。
                for extra in (".lrc", ".jpg", ".jpeg", ".png", ".webp", ".gif"):
                    try:
                        remove_file(path.with_suffix(extra))
                    except OSError:
                        pass
        library.delete(item_id)
        return {"deleted": item_id}

    @app.get("/api/library/{item_id}/stream")
    async def library_stream(request: Request, item_id: int):
        library: Library = request.app.state.library
        item = library.get(item_id)
        if not item:
            raise HTTPException(status_code=404, detail="记录不存在")
        path = Path(item["path"])
        if not path.is_file():
            raise HTTPException(status_code=404, detail="音频文件已被移动或删除")
        return _stream_file(path, request)

    @app.get("/api/library/{item_id}/lyrics")
    async def library_lyrics(request: Request, item_id: int):
        library: Library = request.app.state.library
        item = library.get(item_id)
        if not item:
            raise HTTPException(status_code=404, detail="记录不存在")
        path = Path(item["path"])
        lrc = ""
        source = ""
        if path.is_file():
            lrc_path = path.with_suffix(".lrc")
            if lrc_path.is_file():
                try:
                    lrc = lrc_path.read_text(encoding="utf-8")
                    source = "本地文件"
                except OSError:
                    lrc = ""
            if not lrc.strip():
                lrc = read_lyrics(path)
                source = "内嵌标签" if lrc else ""
        translated = ""
        if not lrc.strip():
            # 下载时没配到歌词的，播放时再按标题 + 歌手在线找一次
            track = Track(
                source=str(item["source"]),
                source_id=str(item["source_id"]),
                title=str(item["title"]),
                artists=list(item["artists"]),
                album=str(item.get("album") or ""),
                duration=int(item.get("duration") or 0),
                cover_url=str(item.get("cover_url") or ""),
            )
            try:
                service: LyricsService = request.app.state.lyrics
                async with make_client() as client:
                    payload = await asyncio.wait_for(
                        service.get(client, track), timeout=15
                    )
                lrc = str(payload.get("lrc") or "")
                translated = str(payload.get("translated") or "")
                source = str(payload.get("source") or "") if lrc else ""
            except Exception:
                lrc = ""
                translated = ""
        return {"lrc": lrc, "translated": translated, "source": source, "matched": False}

    @app.get("/api/library/{item_id}/cover")
    async def library_cover(request: Request, item_id: int):
        library: Library = request.app.state.library
        item = library.get(item_id)
        if not item:
            raise HTTPException(status_code=404, detail="记录不存在")
        path = Path(item["path"])
        data = read_cover(path) if path.is_file() else b""
        if not data and item.get("cover_url"):
            async with make_client() as client:
                data = await fetch_image(client, str(item["cover_url"]))
        if not data:
            raise HTTPException(status_code=404, detail="这首没有可用封面")
        ext = cover_extension(data) or "jpg"
        filename = sanitize_filename(f"{item['artist_text']} - {item['title']}") + f".{ext}"
        quoted = quote(filename)
        return Response(
            content=data,
            media_type=cover_mime(ext),
            headers={
                "Content-Disposition": (
                    f'attachment; filename="cover.{ext}"; filename*=UTF-8\'\'{quoted}'
                )
            },
        )

    @app.post("/api/library/{item_id}/reveal")
    async def reveal_in_folder(request: Request, item_id: int):
        library: Library = request.app.state.library
        item = library.get(item_id)
        if not item:
            raise HTTPException(status_code=404, detail="记录不存在")
        path = Path(item["path"])
        if not path.exists():
            raise HTTPException(status_code=404, detail="文件不存在")
        try:
            reveal_path(path)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"无法打开文件夹：{exc}") from exc
        return {"ok": True}

    @app.post("/api/open-folder")
    async def open_music_folder(request: Request):
        library: Library = request.app.state.library
        folder = Path(library.settings().get("save_dir", MUSIC_DIR)).expanduser()
        folder.mkdir(parents=True, exist_ok=True)
        try:
            open_folder(folder)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"无法打开文件夹：{exc}") from exc
        return {"ok": True, "path": str(folder)}

    @app.post("/api/open-site")
    async def open_site():
        try:
            open_official_site()
        except OSError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return {"ok": True, "url": "https://www.ak129.cn/musicdock/"}

    @app.get("/api/playlist/browse")
    async def playlist_browse():
        async with make_client() as client:
            try:
                return await list_browse_catalog(client)
            except SourceError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/playlist/plaza")
    async def playlist_plaza(cat: str = "全部", limit: int = 16, offset: int = 0):
        async with make_client() as client:
            try:
                return await list_netease_plaza(
                    client,
                    cat=cat,
                    limit=limit,
                    offset=offset,
                )
            except SourceError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/playlist/search")
    async def playlist_search(payload: PlaylistSearchRequest):
        async with make_client() as client:
            try:
                return await search_playlists(
                    client,
                    payload.query,
                    limit_per_source=payload.limit_per_source,
                    sources=payload.sources,
                )
            except SourceError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/playlist")
    async def playlist(request: Request, payload: PlaylistRequest):
        search_service: SearchService = request.app.state.search
        async with make_client() as client:
            try:
                if payload.url and payload.url.strip():
                    result = await fetch_playlist(client, payload.url.strip())
                elif payload.source and payload.id:
                    result = await fetch_playlist_by_id(
                        client,
                        payload.source.strip(),
                        str(payload.id).strip(),
                        kind=(payload.kind or "playlist"),
                    )
                else:
                    raise SourceError("请提供歌单链接，或选择搜索到的歌单 / 热榜")
            except SourceError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        tracks = result.pop("_tracks", [])
        search_service.remember(tracks)
        return result

    @app.get("/api/update")
    async def get_update():
        try:
            return await asyncio.to_thread(check_update)
        except UpdateError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.post("/api/update/apply")
    async def post_update_apply():
        try:
            return await asyncio.to_thread(apply_update)
        except UpdateError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/settings")
    async def get_settings(request: Request):
        library: Library = request.app.state.library
        values = library.settings()
        return {
            "save_dir": values.get("save_dir", str(MUSIC_DIR)),
            "concurrency": int(values.get("concurrency", "2") or 2),
            "mirror_enabled": mirrors.mirror_available(),
            "quality_pref": values.get("quality_pref", "lossless"),
            "filename_format": values.get("filename_format", FILENAME_FORMAT_ARTIST_TITLE),
            "listen_download": values.get("listen_download", "0") == "1",
            "music_dir": str(MUSIC_DIR),
            "version": __version__,
        }

    @app.put("/api/settings")
    async def update_settings(request: Request, payload: SettingsUpdate):
        library: Library = request.app.state.library
        updates: dict[str, str] = {}
        if payload.save_dir is not None:
            folder = Path(payload.save_dir).expanduser()
            if not folder.is_absolute():
                raise HTTPException(status_code=400, detail="请填写绝对路径")
            try:
                folder.mkdir(parents=True, exist_ok=True)
                probe = folder / ".musicdock-write-test"
                probe.write_text("ok", encoding="utf-8")
                probe.unlink(missing_ok=True)
            except OSError as exc:
                raise HTTPException(status_code=400, detail=f"目录不可写：{exc}") from exc
            updates["save_dir"] = str(folder)
        if payload.concurrency is not None:
            updates["concurrency"] = str(payload.concurrency)
        if payload.mirror_enabled is not None:
            mirrors.set_enabled(payload.mirror_enabled)
            updates["mirror_enabled"] = "1" if payload.mirror_enabled else "0"
        if payload.quality_pref is not None:
            if payload.quality_pref not in {"lossless", "best", "standard"}:
                raise HTTPException(status_code=400, detail="未知的音质偏好")
            updates["quality_pref"] = payload.quality_pref
        if payload.filename_format is not None:
            if payload.filename_format not in FILENAME_FORMATS:
                raise HTTPException(status_code=400, detail="未知的命名格式")
            updates["filename_format"] = payload.filename_format
        if payload.listen_download is not None:
            updates["listen_download"] = "1" if payload.listen_download else "0"
        library.save_settings(updates)
        values = library.settings()
        return {
            "save_dir": values.get("save_dir"),
            "concurrency": int(values.get("concurrency", "2") or 2),
            "mirror_enabled": mirrors.mirror_available(),
            "quality_pref": values.get("quality_pref", "lossless"),
            "filename_format": values.get("filename_format", FILENAME_FORMAT_ARTIST_TITLE),
            "listen_download": values.get("listen_download", "0") == "1",
            "restart_required": payload.concurrency is not None,
        }

    @app.get("/api/account/claim")
    async def claim_account(token: str = ""):
        def fail(message: str, status_code: int) -> HTMLResponse:
            html = (
                "<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"UTF-8\">"
                "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
                "<title>登录没有完成</title></head>"
                "<body style=\"margin:0;min-height:100vh;display:flex;align-items:center;"
                "justify-content:center;background:#070908;color:#f6f1e7;font-family:system-ui,sans-serif\">"
                f"<main style=\"max-width:28rem;padding:28px\"><h1>登录没有完成</h1><p>{message}</p>"
                "<p><a href=\"/\" style=\"color:#d89a63\">回到音乐坞</a></p></main></body></html>"
            )
            return HTMLResponse(html, status_code=status_code, headers=_NO_STORE)

        if not TOKEN_RE.fullmatch(token or ""):
            return fail("同步凭证无效，请重新登录。", 400)
        try:
            status, payload = await cms_account_request("GET", "/api/user/music-device", token)
        except httpx.HTTPError:
            return fail("同步服务暂时连不上，请稍后重试。", 502)
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        if status >= 400 or payload.get("code") != 0 or not data:
            return fail("登录没有完成，请重新登录。", 401)
        save_account(token, str(data.get("display_name") or ""), int(data.get("user_id") or 0))
        return RedirectResponse("/?synced=1#favorites", status_code=303)

    @app.get("/api/account/me")
    async def account_me():
        account = load_account()
        if not account:
            return {"logged_in": False, "user": None}
        status, payload = await cms_account_request("GET", "/api/user/music-device", account["token"])
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        if status >= 400 or payload.get("code") != 0 or not data:
            clear_account()
            return {"logged_in": False, "user": None}
        save_account(account["token"], str(data.get("display_name") or ""), int(data.get("user_id") or 0))
        return {
            "logged_in": True,
            "user": {
                "id": int(data.get("user_id") or 0),
                "display_name": str(data.get("display_name") or "已登录"),
            },
        }

    @app.delete("/api/account/session")
    async def account_logout():
        account = load_account()
        if account:
            try:
                await cms_account_request("DELETE", "/api/user/music-device", account["token"])
            except httpx.HTTPError:
                pass
        clear_account()
        return {"logged_in": False}

    @app.get("/api/account/favorites")
    async def account_favorites_get():
        return await _account_proxy("GET", "/api/user/music-favorites")

    @app.post("/api/account/favorites")
    async def account_favorites_post(payload: dict[str, Any]):
        return await _account_proxy("POST", "/api/user/music-favorites", payload)

    @app.get("/api/account/playlists")
    async def account_playlists_get():
        return await _account_proxy("GET", "/api/user/music-playlists")

    @app.post("/api/account/playlists")
    async def account_playlists_post(payload: dict[str, Any]):
        return await _account_proxy("POST", "/api/user/music-playlists", payload)

    @app.get("/api/playlists")
    async def list_mine_playlists(request: Request):
        library: Library = request.app.state.library
        return {"items": library.list_playlists()}

    @app.post("/api/playlists")
    async def create_mine_playlist(request: Request, payload: MinePlaylistCreate):
        library: Library = request.app.state.library
        try:
            return library.create_playlist(payload.name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/playlists/{playlist_id}")
    async def get_mine_playlist(request: Request, playlist_id: str):
        library: Library = request.app.state.library
        item = library.get_playlist(playlist_id)
        if not item:
            raise HTTPException(status_code=404, detail="歌单不存在")
        return item

    @app.patch("/api/playlists/{playlist_id}")
    async def rename_mine_playlist(request: Request, playlist_id: str, payload: MinePlaylistRename):
        library: Library = request.app.state.library
        try:
            item = library.rename_playlist(playlist_id, payload.name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not item:
            raise HTTPException(status_code=404, detail="歌单不存在")
        return item

    @app.delete("/api/playlists/{playlist_id}")
    async def delete_mine_playlist(request: Request, playlist_id: str):
        library: Library = request.app.state.library
        if not library.delete_playlist(playlist_id):
            raise HTTPException(status_code=404, detail="歌单不存在")
        return {"deleted": playlist_id}

    @app.post("/api/playlists/{playlist_id}/tracks")
    async def add_mine_playlist_tracks(request: Request, playlist_id: str, payload: MinePlaylistTracks):
        library: Library = request.app.state.library
        search_service: SearchService = request.app.state.search
        tracks = []
        for item in payload.tracks:
            normalized = normalize_playlist_track(item)
            if not normalized:
                continue
            tracks.append(normalized)
            resolved = _resolve_item(search_service, normalized)
            if resolved:
                search_service.remember([resolved])
        if not tracks:
            raise HTTPException(status_code=400, detail="没有可加入的歌曲")
        try:
            item = library.add_playlist_tracks(playlist_id, tracks)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not item:
            raise HTTPException(status_code=404, detail="歌单不存在")
        return item

    @app.delete("/api/playlists/{playlist_id}/tracks/{uid:path}")
    async def remove_mine_playlist_track(request: Request, playlist_id: str, uid: str):
        library: Library = request.app.state.library
        item = library.remove_playlist_track(playlist_id, uid)
        if not item:
            raise HTTPException(status_code=404, detail="歌单不存在")
        return item

    return app


def _sse(event: dict[str, Any]) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


def _require_track(request: Request, uid: str) -> Track:
    search_service: SearchService = request.app.state.search
    track = search_service.get(uid)
    if not track:
        raise HTTPException(status_code=404, detail="结果已过期，请重新搜索")
    return track


def _resolve_item(search_service: SearchService, item: dict[str, Any]) -> Track | None:
    uid = str(item.get("uid") or "")
    if uid:
        cached = search_service.get(uid)
        if cached:
            return cached
    if item.get("source") and item.get("source_id"):
        return Track.from_dict(item)
    return None


def _stream_file(path: Path, request: Request) -> StreamingResponse | FileResponse:
    size = path.stat().st_size
    media_type = _AUDIO_TYPES.get(path.suffix.lower().lstrip("."), "application/octet-stream")
    range_header = request.headers.get("range")
    if not range_header:
        return FileResponse(
            path,
            media_type=media_type,
            headers={"Accept-Ranges": "bytes", "Content-Length": str(size)},
        )
    parsed = _parse_range(range_header, size)
    if not parsed:
        return StreamingResponse(
            iter(()),
            status_code=416,
            headers={"Content-Range": f"bytes */{size}", "Accept-Ranges": "bytes"},
        )
    start, end = parsed
    length = end - start + 1
    return StreamingResponse(
        _iter_file(path, start, end),
        status_code=206,
        media_type=media_type,
        headers={
            "Content-Range": f"bytes {start}-{end}/{size}",
            "Accept-Ranges": "bytes",
            "Content-Length": str(length),
        },
    )


def _parse_range(header: str, size: int) -> tuple[int, int] | None:
    match = re.match(r"bytes=(\d*)-(\d*)", header.strip())
    if not match:
        return None
    start_text, end_text = match.groups()
    if start_text == "" and end_text == "":
        return None
    if start_text == "":
        suffix = int(end_text)
        if suffix <= 0:
            return None
        start = max(0, size - suffix)
        end = size - 1
    else:
        start = int(start_text)
        end = int(end_text) if end_text else size - 1
    if start >= size or start > end:
        return None
    return start, min(end, size - 1)


def _iter_file(path: Path, start: int, end: int):
    remaining = end - start + 1
    with path.open("rb") as handle:
        handle.seek(start)
        while remaining > 0:
            chunk = handle.read(min(256 * 1024, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


async def _account_proxy(method: str, path: str, body: dict[str, Any] | None = None):
    account = load_account()
    if not account:
        raise HTTPException(status_code=401, detail="请先登录")
    try:
        status, payload = await cms_account_request(method, path, account["token"], body)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="同步服务暂时连不上") from exc
    if status == 401 or payload.get("code") == 401:
        clear_account()
        raise HTTPException(status_code=401, detail="登录已失效，请重新登录")
    if status >= 400 or payload.get("code") not in (0, None):
        detail = str(payload.get("msg") or "同步失败")
        raise HTTPException(status_code=502, detail=detail)
    data = payload.get("data")
    return data if isinstance(data, dict) else {}


app = create_app()
