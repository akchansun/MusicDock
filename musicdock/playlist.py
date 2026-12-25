"""歌单与热榜：链接解析、按名搜索，以及网易云 / 酷我 / QQ 公开榜单浏览。"""

from __future__ import annotations

import asyncio
import html
import re
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx

from .http import FetchError, dig, fetch, fetch_json, parse_json
from .models import Track
from .sources.base import SourceError
from .sources.fivesing import fetch_search_payload

# 单次导入列出的曲目上限。接口能一次给出上万个曲目 id，这里放到一万，
# 覆盖几百到几千首的歌单；再大的才截断并说明，避免打开歌单时无限请求。
MAX_PLAYLIST_TRACKS = 10000
_NETEASE_DETAIL_CHUNK = 200
_KUWO_PAGE_SIZE = 100
_KUWO_PAGE_CONCURRENCY = 6
_KUWO_BANG_PAGE_SIZE = 30  # bang/musicList 在 rn=100 时会返回 code=-1
_NETEASE_PLAZA_LIMIT = 16
# 网易云歌单搜索单页最多 100；再大接口会直接拒绝。酷我单页用 100 更稳。
_PLAYLIST_SEARCH_PAGE = 100
_PLAYLIST_SEARCH_CAP = 1000

# 网易云歌单广场常用分类（公开接口，不标官方）
NETEASE_PLAZA_CATEGORIES = [
    "全部",
    "华语",
    "流行",
    "怀旧",
    "摇滚",
    "民谣",
    "电子",
    "轻音乐",
    "影视原声",
    "粤语",
    "说唱",
    "古风",
]


class PlaylistResult(dict):
    pass


def detect_playlist(url: str) -> tuple[str, str] | None:
    """返回 (音源, 歌单 id)，识别不了返回 None。"""
    parsed = urlparse(url.strip())
    host = parsed.netloc.lower()
    query = parse_qs(parsed.query)
    if "music.163.com" in host:
        playlist_id = (query.get("id") or [""])[0]
        if not playlist_id and parsed.fragment:
            frag_query = parse_qs(parsed.fragment.split("?", 1)[1]) if "?" in parsed.fragment else {}
            playlist_id = (frag_query.get("id") or [""])[0]
        if not playlist_id:
            match = re.search(r"/playlist/(\d+)", parsed.fragment or parsed.path)
            playlist_id = match.group(1) if match else ""
        if playlist_id.isdigit():
            return "netease", playlist_id
    if "kuwo.cn" in host:
        match = re.search(r"/playlist_detail/(\d+)", parsed.path)
        playlist_id = match.group(1) if match else (query.get("pid") or [""])[0]
        if playlist_id.isdigit():
            return "kuwo", playlist_id
    if "y.qq.com" in host:
        match = re.search(r"/playlist/(\d+)", parsed.path)
        playlist_id = match.group(1) if match else (query.get("disstid") or [""])[0]
        if playlist_id.isdigit():
            return "qq", playlist_id
    return None


def qualities_from_kuwo(item: dict) -> list[str]:
    """从酷我曲目字段判断可选格式。没有格式字段时按公开接口常见的 320K 处理。"""
    blob = " ".join(
        str(item.get(key) or "")
        for key in ("formats", "FORMATS", "minfo", "MINFO", "N_MINFO", "n_minfo")
    ).upper()
    lossless_flag = item.get("hasLossless")
    if lossless_flag is None:
        lossless_flag = item.get("haslossless")
    if lossless_flag in (True, 1, "1", "true", "True") or re.search(
        r"FLAC|APE|ALAC|BITRATE:2000\b|2000K", blob
    ):
        return ["flac", "320k", "128k"]
    if re.search(r"320|MP3H|MUS3", blob):
        return ["320k", "128k"]
    if blob.strip():
        return ["128k"]
    return ["320k", "128k"]


def qualities_from_qq(song: dict) -> list[str]:
    """从 QQ 曲目的文件大小字段判断可选格式。"""
    file_info = song.get("file") if isinstance(song.get("file"), dict) else {}

    def size(*keys: str) -> int:
        for key in keys:
            for source in (song, file_info):
                raw = source.get(key)
                if raw is None or raw == "":
                    continue
                try:
                    return int(raw)
                except (TypeError, ValueError):
                    continue
        return 0

    known = any(
        key in song or key in file_info
        for key in ("sizeflac", "size320", "size128", "sizeape", "sizehires")
    )
    if not known:
        return ["320k", "128k"]
    if size("sizeflac", "sizeape", "sizehires") > 0:
        return ["flac", "320k", "128k"]
    if size("size320") > 0:
        return ["320k", "128k"]
    return ["128k"]


def _plain_text(value: Any) -> str:
    text = str(value or "")
    text = re.sub(r"\\+u([0-9a-fA-F]{4})", lambda match: chr(int(match.group(1), 16)), text)
    text = text.replace("\\&", "&")
    text = html.unescape(text)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _playlist_norm(value: Any) -> str:
    text = _plain_text(value).lower().replace("＆", "&")
    return re.sub(r"[\s\-_·.,，。!！?？()（）\[\]【】'\"“”‘’/\\|]+", "", text)


def _playlist_tokens(keyword: str) -> list[str]:
    text = _plain_text(keyword).lower().replace("＆", "&")
    parts = re.findall(r"[\u4e00-\u9fff]+|[a-z0-9]+(?:&[a-z0-9]+)?", text)
    tokens: list[str] = []
    for part in parts:
        if part and part not in tokens:
            tokens.append(part)
    return tokens


def _playlist_sort_key(item: dict, keyword: str) -> tuple[int, int, int, int, int, int]:
    """歌单按词语模糊匹配排序，不要求标题和输入整句一致。"""
    title = _playlist_norm(item.get("title"))
    creator = _playlist_norm(item.get("creator"))
    query = _playlist_norm(keyword)
    tokens = _playlist_tokens(keyword)
    title_hits = sum(1 for token in tokens if token and token in title)
    creator_hits = sum(1 for token in tokens if token and token in creator)
    all_tokens = 1 if tokens and title_hits == len(tokens) else 0
    contained = 1 if query and query in title else 0
    exact = 1 if query and title == query else 0
    return (
        all_tokens,
        title_hits,
        contained,
        exact,
        int(item.get("track_count") or 0),
        int(item.get("play_count") or 0),
    )


def _looks_like_url(text: str) -> bool:
    value = text.strip().lower()
    return value.startswith("http://") or value.startswith("https://") or "music.163.com" in value or "kuwo.cn" in value or "y.qq.com" in value


async def fetch_playlist(client: httpx.AsyncClient, url: str) -> dict[str, Any]:
    detected = detect_playlist(url)
    if not detected:
        raise SourceError("只支持网易云、酷我、QQ 音乐的公开歌单链接")
    source, playlist_id = detected
    return await fetch_playlist_by_id(client, source, playlist_id)


async def fetch_playlist_by_id(
    client: httpx.AsyncClient,
    source: str,
    playlist_id: str,
    *,
    kind: str = "playlist",
) -> dict[str, Any]:
    source = source.strip().lower()
    playlist_id = str(playlist_id).strip()
    kind = (kind or "playlist").strip().lower()
    if not playlist_id:
        raise SourceError("歌单 id 不能为空")
    if kind == "chart":
        return await fetch_chart(client, source, playlist_id)
    if source == "netease":
        return await _netease_playlist(client, playlist_id)
    if source == "kuwo":
        return await _kuwo_playlist(client, playlist_id)
    if source == "qq":
        return await _qq_playlist(client, playlist_id)
    if source == "kugou":
        return await _kugou_playlist(client, playlist_id)
    if source == "5sing":
        return await _fivesing_playlist(client, playlist_id)
    if source == "audius":
        return await _audius_playlist(client, playlist_id)
    raise SourceError("只支持网易云、酷我、QQ 音乐、酷狗、5sing、Audius 的公开歌单")


async def fetch_chart(client: httpx.AsyncClient, source: str, chart_id: str) -> dict[str, Any]:
    """打开公开热榜详情。网易云榜单本身是歌单；酷我 / QQ 走榜单专用接口。"""
    source = source.strip().lower()
    chart_id = str(chart_id).strip()
    if not chart_id:
        raise SourceError("榜单 id 不能为空")
    if source == "netease":
        result = await _netease_playlist(client, chart_id)
        result["kind"] = "chart"
        result["official"] = True
        return result
    if source == "kuwo":
        return await _kuwo_bang(client, chart_id)
    if source == "qq":
        return await _qq_toplist(client, chart_id)
    raise SourceError("只支持网易云、酷我、QQ 音乐的公开榜单")


_PLAYLIST_SEARCH_SOURCES = ("netease", "kuwo", "qq", "kugou", "5sing", "audius")


async def search_playlists(
    client: httpx.AsyncClient,
    query: str,
    *,
    limit_per_source: int = 8,
    sources: list[str] | None = None,
) -> dict[str, Any]:
    """按歌单名称模糊搜索公开歌单。标题不必和输入整句一致。"""
    keyword = (query or "").strip()
    if not keyword:
        raise SourceError("请输入歌单名称")
    if _looks_like_url(keyword):
        raise SourceError("这看起来像链接，请改用「粘贴链接」解析")

    if sources is None:
        wanted = list(_PLAYLIST_SEARCH_SOURCES)
    else:
        wanted = [key for key in sources if key in _PLAYLIST_SEARCH_SOURCES]
    if not wanted:
        return {
            "query": keyword,
            "count": 0,
            "items": [],
            "notes": [
                "可按名称模糊搜索网易云、酷我、QQ 音乐、酷狗、5sing、Audius 的公开歌单。",
                "歌单标题不必和输入的词语完全一致。",
                "列表多为用户创建的歌单，不一定是平台官方。",
            ],
        }
    groups = await _gather_search(client, keyword, limit_per_source, wanted)
    items = [item for group in groups for item in group]
    # 歌单词语都出现的排前面；只出现一部分也保留，不要求整句对齐
    items.sort(key=lambda item: _playlist_sort_key(item, keyword), reverse=True)
    return {
        "query": keyword,
        "count": len(items),
        "items": items,
        "notes": [
            "可按名称模糊搜索网易云、酷我、QQ 音乐、酷狗、5sing、Audius 的公开歌单。",
            "歌单标题不必和输入的词语完全一致。",
            "列表多为用户创建的歌单，不一定是平台官方。",
        ],
    }


async def list_browse_catalog(client: httpx.AsyncClient) -> dict[str, Any]:
    """打开就能看的热榜 / 热门歌单目录（无需关键词）。"""
    netease_charts, kuwo_groups, qq_charts, plaza = await asyncio.gather(
        _list_netease_charts(client),
        _list_kuwo_charts(client),
        _list_qq_charts(client),
        list_netease_plaza(client, cat="全部", limit=_NETEASE_PLAZA_LIMIT, offset=0),
        return_exceptions=True,
    )

    platforms: list[dict[str, Any]] = []
    notes: list[str] = []

    netease: dict[str, Any] = {
        "source": "netease",
        "source_label": "网易云",
        "charts": [],
        "playlist_categories": list(NETEASE_PLAZA_CATEGORIES),
        "playlists": [],
        "playlist_total": 0,
    }
    if isinstance(netease_charts, Exception):
        notes.append(f"网易云热榜暂时不可用：{netease_charts}")
    else:
        netease["charts"] = netease_charts
    if isinstance(plaza, Exception):
        notes.append(f"网易云热门歌单暂时不可用：{plaza}")
    else:
        netease["playlists"] = plaza.get("items") or []
        netease["playlist_total"] = int(plaza.get("total") or 0)
    platforms.append(netease)

    kuwo: dict[str, Any] = {
        "source": "kuwo",
        "source_label": "酷我",
        "chart_groups": [],
        "charts": [],
    }
    if isinstance(kuwo_groups, Exception):
        notes.append(f"酷我热榜暂时不可用：{kuwo_groups}")
    else:
        kuwo["chart_groups"] = kuwo_groups
        # 扁平列表方便前端默认展示：官方分组优先，其后各分组
        flat: list[dict[str, Any]] = []
        for group in kuwo_groups:
            flat.extend(group.get("items") or [])
        kuwo["charts"] = flat
    platforms.append(kuwo)

    qq: dict[str, Any] = {
        "source": "qq",
        "source_label": "QQ 音乐",
        "charts": [],
    }
    if isinstance(qq_charts, Exception):
        notes.append(f"QQ 音乐热榜暂时不可用：{qq_charts}")
    else:
        qq["charts"] = qq_charts
    platforms.append(qq)

    return {
        "platforms": platforms,
        "notes": notes
        + [
            "热榜为各平台公开榜单；网易云「热门歌单」来自歌单广场，多为用户创建，不是官方榜。",
            "会员 / 付费曲目可能无法下载，与单曲搜索相同。",
        ],
    }


async def list_netease_plaza(
    client: httpx.AsyncClient,
    *,
    cat: str = "全部",
    limit: int = _NETEASE_PLAZA_LIMIT,
    offset: int = 0,
) -> dict[str, Any]:
    """网易云热门歌单广场（不标官方）。"""
    category = (cat or "全部").strip() or "全部"
    limit = max(1, min(int(limit or _NETEASE_PLAZA_LIMIT), 50))
    offset = max(0, int(offset or 0))
    try:
        payload = await fetch_json(
            client,
            "GET",
            "https://music.163.com/api/playlist/list",
            params={
                "cat": category,
                "order": "hot",
                "limit": str(limit),
                "offset": str(offset),
            },
            headers={"Referer": "https://music.163.com/"},
            timeout=12.0,
        )
    except FetchError as exc:
        raise SourceError(f"网易云热门歌单加载失败：{exc}") from exc
    playlists = payload.get("playlists") or []
    items: list[dict[str, Any]] = []
    for item in playlists:
        if not isinstance(item, dict):
            continue
        playlist_id = str(item.get("id") or "")
        if not playlist_id:
            continue
        cover = str(item.get("coverImgUrl") or "")
        if cover and "?" not in cover:
            cover += "?param=200y200"
        items.append(
            {
                "source": "netease",
                "source_label": "网易云",
                "id": playlist_id,
                "title": _plain_text(item.get("name") or "未命名歌单"),
                "creator": _plain_text(dig(item, "creator", "nickname", default="") or ""),
                "track_count": int(item.get("trackCount") or 0),
                "play_count": int(item.get("playCount") or 0),
                "cover": cover,
                "official": False,
                "kind": "playlist",
                "category": category,
            }
        )
    return {
        "source": "netease",
        "source_label": "网易云",
        "category": category,
        "categories": list(NETEASE_PLAZA_CATEGORIES),
        "total": int(payload.get("total") or 0),
        "count": len(items),
        "offset": offset,
        "limit": limit,
        "items": items,
        "notes": ["热门歌单来自网易云歌单广场，多为用户创建，不是官方榜。"],
    }


async def _search_source_with_fuzzy_fallback(
    searcher,
    client: httpx.AsyncClient,
    keyword: str,
    limit: int,
) -> list[dict[str, Any]]:
    items = await searcher(client, keyword, limit)
    if items:
        return items
    tokens = _playlist_tokens(keyword)
    if len(tokens) < 2:
        return items
    groups = await asyncio.gather(
        *[searcher(client, token, limit) for token in tokens],
        return_exceptions=True,
    )
    merged: list[dict[str, Any]] = []
    for group in groups:
        if isinstance(group, list):
            merged.extend(group)
    return _unique_playlists(merged)[: _playlist_search_want(limit)]


async def _gather_search(
    client: httpx.AsyncClient,
    keyword: str,
    limit_per_source: int,
    sources: list[str],
) -> list[list[dict[str, Any]]]:
    searchers = {
        "netease": _search_netease_playlists,
        "kuwo": _search_kuwo_playlists,
        "qq": _search_qq_playlists,
        "kugou": _search_kugou_playlists,
        "5sing": _search_fivesing_playlists,
        "audius": _search_audius_playlists,
    }
    keys = [key for key in sources if key in searchers]

    async def search_one(key: str) -> list[dict[str, Any]]:
        items = await _search_source_with_fuzzy_fallback(searchers[key], client, keyword, limit_per_source)
        if items or key == "5sing":
            return items
        # 个别音源并发时会偶发空结果，空了再搜一次
        return await _search_source_with_fuzzy_fallback(searchers[key], client, keyword, limit_per_source)

    results = await asyncio.gather(*[search_one(key) for key in keys], return_exceptions=True)
    groups: list[list[dict[str, Any]]] = []
    for result in results:
        if isinstance(result, Exception) or not isinstance(result, list):
            groups.append([])
        else:
            groups.append(result)
    return groups


def _playlist_search_want(limit: int) -> int:
    return max(1, min(int(limit or 1), _PLAYLIST_SEARCH_CAP))


def _unique_playlists(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for item in items:
        key = f"{item.get('source')}:{item.get('id')}"
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def _netease_playlist_item(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    playlist_id = str(item.get("id") or "")
    if not playlist_id:
        return None
    cover = str(item.get("coverImgUrl") or "")
    if cover and "?" not in cover:
        cover += "?param=200y200"
    return {
        "source": "netease",
        "source_label": "网易云",
        "id": playlist_id,
        "title": _plain_text(item.get("name") or "未命名歌单"),
        "creator": _plain_text(dig(item, "creator", "nickname", default="") or ""),
        "track_count": int(item.get("trackCount") or 0),
        "play_count": int(item.get("playCount") or 0),
        "cover": cover,
        "official": False,
        "playlist_type": str(item.get("specialType") or ""),
        "kind": "playlist",
    }


def _kuwo_playlist_item(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    playlist_id = str(item.get("playlistid") or item.get("id") or "").strip()
    if not playlist_id.isdigit():
        return None
    return {
        "source": "kuwo",
        "source_label": "酷我",
        "id": playlist_id,
        "title": _plain_text(item.get("name") or item.get("NANME") or "未命名歌单"),
        "creator": _plain_text(item.get("nickname") or item.get("uname") or ""),
        "track_count": int(item.get("songnum") or item.get("MUSICCNT") or 0),
        "play_count": int(item.get("playcnt") or 0),
        "cover": str(item.get("hts_pic") or item.get("pic") or ""),
        # 搜索结果没有稳定的官方字段；详情页才有 isOfficial，这里不编造
        "official": False,
        "playlist_type": "",
        "kind": "playlist",
    }


async def _netease_playlist_search_page(
    client: httpx.AsyncClient,
    keyword: str,
    limit: int,
    offset: int,
) -> tuple[list[dict[str, Any]], int]:
    try:
        payload = await fetch_json(
            client,
            "POST",
            "https://music.163.com/api/cloudsearch/pc",
            data={
                "s": keyword,
                "type": "1000",
                "limit": str(limit),
                "offset": str(offset),
            },
            headers={"Referer": "https://music.163.com/"},
            timeout=12.0,
        )
    except FetchError:
        return [], 0
    result = dig(payload, "result", default={}) or {}
    items = [
        mapped
        for item in (result.get("playlists") or [])
        if (mapped := _netease_playlist_item(item))
    ]
    try:
        total = int(result.get("playlistCount") or 0)
    except (TypeError, ValueError):
        total = 0
    return items, total


async def _kuwo_playlist_search_page(
    client: httpx.AsyncClient,
    keyword: str,
    rn: int,
    pn: int,
) -> tuple[list[dict[str, Any]], int]:
    try:
        response = await fetch(
            client,
            "GET",
            "https://search.kuwo.cn/r.s",
            params={
                "all": keyword,
                "ft": "playlist",
                "client": "kt",
                "cluster": "0",
                "pn": str(pn),
                "rn": str(rn),
                "rformat": "json",
                "encoding": "utf8",
                "vipver": "1",
            },
            timeout=12.0,
        )
        payload = parse_json(response.text)
    except (FetchError, ValueError):
        return [], 0
    if not isinstance(payload, dict):
        return [], 0
    items = [
        mapped
        for item in (payload.get("abslist") or [])
        if (mapped := _kuwo_playlist_item(item))
    ]
    try:
        total = int(payload.get("TOTAL") or 0)
    except (TypeError, ValueError):
        total = 0
    return items, total


async def _collect_playlist_pages(
    fetch_page,
    *,
    want: int,
    page_size: int,
) -> list[dict[str, Any]]:
    first, total = await fetch_page(0)
    items = _unique_playlists(first)
    if total > 0:
        want = min(want, total)
    if len(items) >= want or len(first) < page_size:
        return items[:want]

    indexes = list(range(1, (want + page_size - 1) // page_size))
    semaphore = asyncio.Semaphore(6)

    async def guarded(index: int) -> tuple[list[dict[str, Any]], int]:
        async with semaphore:
            return await fetch_page(index)

    pages = await asyncio.gather(
        *[guarded(index) for index in indexes],
        return_exceptions=True,
    )
    for page in pages:
        if isinstance(page, Exception):
            continue
        page_items, _total = page
        items = _unique_playlists(items + page_items)
        if len(items) >= want:
            break
    return items[:want]


async def _search_netease_playlists(
    client: httpx.AsyncClient,
    keyword: str,
    limit: int,
) -> list[dict[str, Any]]:
    want = _playlist_search_want(limit)
    page_size = min(_PLAYLIST_SEARCH_PAGE, want)

    async def fetch_page(index: int) -> tuple[list[dict[str, Any]], int]:
        offset = index * page_size
        size = min(page_size, want - offset)
        if size <= 0:
            return [], 0
        return await _netease_playlist_search_page(client, keyword, size, offset)

    return await _collect_playlist_pages(fetch_page, want=want, page_size=page_size)


async def _search_kuwo_playlists(
    client: httpx.AsyncClient,
    keyword: str,
    limit: int,
) -> list[dict[str, Any]]:
    want = _playlist_search_want(limit)
    page_size = min(_PLAYLIST_SEARCH_PAGE, want)

    async def fetch_page(index: int) -> tuple[list[dict[str, Any]], int]:
        return await _kuwo_playlist_search_page(client, keyword, page_size, index)

    return await _collect_playlist_pages(fetch_page, want=want, page_size=page_size)


def _qq_playlist_item(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    playlist_id = str(item.get("dissid") or "").strip()
    if not playlist_id.isdigit():
        return None
    creator = item.get("creator") if isinstance(item.get("creator"), dict) else {}
    return {
        "source": "qq",
        "source_label": "QQ 音乐",
        "id": playlist_id,
        "title": _plain_text(item.get("dissname") or "未命名歌单"),
        "creator": _plain_text(creator.get("name") or ""),
        "track_count": int(item.get("song_count") or 0),
        "play_count": int(item.get("listennum") or 0),
        "cover": str(item.get("imgurl") or ""),
        "official": False,
        "playlist_type": "",
        "kind": "playlist",
    }


async def _qq_playlist_search_page(
    client: httpx.AsyncClient,
    keyword: str,
    page_size: int,
    page_num: int,
) -> tuple[list[dict[str, Any]], int]:
    try:
        payload = await fetch_json(
            client,
            "POST",
            "https://u.y.qq.com/cgi-bin/musicu.fcg",
            json={
                "music.search.SearchCgiService": {
                    "module": "music.search.SearchCgiService",
                    "method": "DoSearchForQQMusicDesktop",
                    "param": {
                        "query": keyword,
                        "search_type": 3,
                        "num_per_page": page_size,
                        "page_num": page_num,
                    },
                }
            },
            headers={"Referer": "https://y.qq.com/"},
            timeout=12.0,
        )
    except FetchError:
        return [], 0
    data = dig(payload, "music.search.SearchCgiService", "data", default={}) or {}
    rows = dig(data, "body", "songlist", "list", default=[]) or []
    items = [mapped for item in rows if (mapped := _qq_playlist_item(item))]
    if not items and page_num == 1:
        try:
            payload = await fetch_json(
                client,
                "POST",
                "https://u.y.qq.com/cgi-bin/musicu.fcg",
                json={
                    "music.search.SearchCgiService": {
                        "module": "music.search.SearchCgiService",
                        "method": "DoSearchForQQMusicDesktop",
                        "param": {
                            "query": keyword,
                            "search_type": 3,
                            "num_per_page": page_size,
                            "page_num": page_num,
                        },
                    }
                },
                headers={"Referer": "https://y.qq.com/"},
                timeout=12.0,
            )
        except FetchError:
            return [], 0
        data = dig(payload, "music.search.SearchCgiService", "data", default={}) or {}
        rows = dig(data, "body", "songlist", "list", default=[]) or []
        items = [mapped for item in rows if (mapped := _qq_playlist_item(item))]
    try:
        total = int(dig(data, "meta", "sum", default=0) or 0)
    except (TypeError, ValueError):
        total = 0
    return items, total


async def _search_qq_playlists(
    client: httpx.AsyncClient,
    keyword: str,
    limit: int,
) -> list[dict[str, Any]]:
    want = _playlist_search_want(limit)
    page_size = min(50, want)

    async def fetch_page(index: int) -> tuple[list[dict[str, Any]], int]:
        return await _qq_playlist_search_page(client, keyword, page_size, index + 1)

    return await _collect_playlist_pages(fetch_page, want=want, page_size=page_size)


def _kugou_playlist_item(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    playlist_id = str(item.get("specialid") or "").strip()
    if not playlist_id.isdigit():
        return None
    cover = str(item.get("imgurl") or item.get("img") or "").replace("{size}", "150")
    if cover.startswith("http://"):
        cover = "https://" + cover[len("http://") :]
    return {
        "source": "kugou",
        "source_label": "酷狗",
        "id": playlist_id,
        "title": _plain_text(item.get("specialname") or "未命名歌单"),
        "creator": _plain_text(item.get("nickname") or ""),
        "track_count": int(item.get("songcount") or 0),
        "play_count": int(item.get("playcount") or 0),
        "cover": cover,
        "official": False,
        "playlist_type": "",
        "kind": "playlist",
    }


async def _kugou_playlist_search_page(
    client: httpx.AsyncClient,
    keyword: str,
    page_size: int,
    page: int,
) -> tuple[list[dict[str, Any]], int]:
    try:
        response = await fetch(
            client,
            "GET",
            "http://mobilecdn.kugou.com/api/v3/search/special",
            params={"keyword": keyword, "page": str(page), "pagesize": str(page_size)},
            timeout=12.0,
        )
        payload = parse_json(response.text)
    except (FetchError, ValueError):
        return [], 0
    data = payload.get("data") if isinstance(payload, dict) else {}
    if not isinstance(data, dict):
        data = {}
    items = [mapped for item in (data.get("info") or []) if (mapped := _kugou_playlist_item(item))]
    try:
        total = int(data.get("total") or 0)
    except (TypeError, ValueError):
        total = 0
    return items, total


async def _search_kugou_playlists(
    client: httpx.AsyncClient,
    keyword: str,
    limit: int,
) -> list[dict[str, Any]]:
    want = _playlist_search_want(limit)
    page_size = min(30, want)

    async def fetch_page(index: int) -> tuple[list[dict[str, Any]], int]:
        return await _kugou_playlist_search_page(client, keyword, page_size, index + 1)

    return await _collect_playlist_pages(fetch_page, want=want, page_size=page_size)


def _fivesing_playlist_item(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    playlist_id = str(item.get("songListId") or "").strip()
    if not playlist_id:
        return None
    return {
        "source": "5sing",
        "source_label": "5sing",
        "id": playlist_id,
        "title": _plain_text(item.get("title") or "未命名歌单"),
        "creator": _plain_text(item.get("userName") or ""),
        "track_count": int(item.get("songCnt") or 0),
        "play_count": int(item.get("playCount") or item.get("collectCnt") or 0),
        "cover": str(item.get("pictureUrl") or ""),
        "official": False,
        "playlist_type": "",
        "kind": "playlist",
    }


async def _fivesing_playlist_search_page(
    client: httpx.AsyncClient,
    keyword: str,
    page: int,
) -> tuple[list[dict[str, Any]], int]:
    try:
        payload = await fetch_search_payload(client, keyword, search_type="1", page=page, timeout=12.0)
    except SourceError:
        return [], 0
    if not isinstance(payload, dict):
        return [], 0
    rows = payload.get("list") if isinstance(payload.get("list"), list) else []
    items = [mapped for item in rows if (mapped := _fivesing_playlist_item(item))]
    page_info = payload.get("pageInfo") if isinstance(payload.get("pageInfo"), dict) else {}
    try:
        total = int(page_info.get("totalCount") or 0)
    except (TypeError, ValueError):
        total = 0
    # 5sing 的 totalCount 经常是上限 10000，不能当成真实条数去翻完全部页
    if total >= 10000:
        total = 0
    return items, total


async def _search_fivesing_playlists(
    client: httpx.AsyncClient,
    keyword: str,
    limit: int,
) -> list[dict[str, Any]]:
    want = _playlist_search_want(limit)
    page_size = 15
    items: list[dict[str, Any]] = []
    # 5sing 连续翻页容易被限流，按页顺序取，空页就停
    for page in range(1, (want + page_size - 1) // page_size + 1):
        page_items, _total = await _fivesing_playlist_search_page(client, keyword, page)
        if not page_items:
            break
        items = _unique_playlists(items + page_items)
        if len(page_items) < page_size or len(items) >= want:
            break
    return items[:want]


def _audius_playlist_item(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict) or item.get("is_album") is True:
        return None
    playlist_id = str(item.get("id") or "").strip()
    if not playlist_id:
        return None
    user = item.get("user") if isinstance(item.get("user"), dict) else {}
    artwork = item.get("artwork") if isinstance(item.get("artwork"), dict) else {}
    cover = str(artwork.get("480x480") or artwork.get("150x150") or "")
    return {
        "source": "audius",
        "source_label": "Audius",
        "id": playlist_id,
        "title": _plain_text(item.get("playlist_name") or "未命名歌单"),
        "creator": _plain_text(user.get("name") or ""),
        "track_count": int(item.get("track_count") or 0),
        "play_count": int(item.get("total_play_count") or 0),
        "cover": cover,
        "official": False,
        "playlist_type": "",
        "kind": "playlist",
    }


async def _audius_playlist_search_page(
    client: httpx.AsyncClient,
    keyword: str,
    page_size: int,
    offset: int,
) -> tuple[list[dict[str, Any]], int]:
    try:
        payload = await fetch_json(
            client,
            "GET",
            "https://api.audius.co/v1/playlists/search",
            params={
                "query": keyword,
                "limit": str(page_size),
                "offset": str(offset),
                "app_name": "MusicDock",
            },
            timeout=12.0,
        )
    except FetchError:
        return [], 0
    rows = payload.get("data") if isinstance(payload, dict) else []
    items = [mapped for item in (rows or []) if (mapped := _audius_playlist_item(item))]
    # Audius 不给总数；这一页满了就继续翻，直到上限
    total = 0
    return items, total


async def _search_audius_playlists(
    client: httpx.AsyncClient,
    keyword: str,
    limit: int,
) -> list[dict[str, Any]]:
    want = _playlist_search_want(limit)
    page_size = min(50, want)

    async def fetch_page(index: int) -> tuple[list[dict[str, Any]], int]:
        return await _audius_playlist_search_page(client, keyword, page_size, index * page_size)

    return await _collect_playlist_pages(fetch_page, want=want, page_size=page_size)


async def _kugou_playlist(client: httpx.AsyncClient, playlist_id: str) -> dict[str, Any]:
    try:
        info_payload = await fetch_json(
            client,
            "GET",
            "http://mobilecdn.kugou.com/api/v3/special/info",
            params={"specialid": playlist_id},
            timeout=12.0,
        )
        song_payload = await fetch_json(
            client,
            "GET",
            "http://mobilecdn.kugou.com/api/v3/special/song",
            params={"specialid": playlist_id, "page": "1", "pagesize": "100"},
            timeout=12.0,
        )
    except FetchError as exc:
        raise SourceError(f"酷狗歌单解析失败：{exc}") from exc
    info = info_payload.get("data") if isinstance(info_payload, dict) else {}
    if not isinstance(info, dict):
        info = {}
    data = song_payload.get("data") if isinstance(song_payload, dict) else {}
    rows = data.get("info") if isinstance(data, dict) else []
    total_count = int((data or {}).get("total") or info.get("songcount") or 0)
    tracks: list[Track] = []
    seen: set[str] = set()
    page = 1
    while isinstance(rows, list):
        for item in rows:
            if not isinstance(item, dict):
                continue
            file_hash = str(item.get("hash") or "").strip()
            if not file_hash or file_hash in seen:
                continue
            seen.add(file_hash)
            filename = _plain_text(item.get("filename") or "")
            artist, title = "未知艺术家", filename or "未知曲目"
            if " - " in filename:
                artist, title = filename.split(" - ", 1)
            qualities = ["128k"]
            if item.get("320hash"):
                qualities = ["320k", "128k"]
            if item.get("sqhash"):
                qualities = ["flac", "320k", "128k"]
            tracks.append(
                Track(
                    source="kugou",
                    source_id=file_hash,
                    title=title or "未知曲目",
                    artists=[artist or "未知艺术家"],
                    album="",
                    duration=int(item.get("duration") or 0),
                    cover_url="",
                    qualities=qualities,
                    extra={"hash": file_hash, "sq_hash": item.get("sqhash"), "hq_hash": item.get("320hash")},
                )
            )
            if len(tracks) >= MAX_PLAYLIST_TRACKS:
                break
        if len(tracks) >= MAX_PLAYLIST_TRACKS or len(tracks) >= total_count or not rows:
            break
        page += 1
        try:
            song_payload = await fetch_json(
                client,
                "GET",
                "http://mobilecdn.kugou.com/api/v3/special/song",
                params={"specialid": playlist_id, "page": str(page), "pagesize": "100"},
                timeout=12.0,
            )
        except FetchError:
            break
        data = song_payload.get("data") if isinstance(song_payload, dict) else {}
        rows = data.get("info") if isinstance(data, dict) else []
        if not rows:
            break
    cover = str(info.get("imgurl") or "").replace("{size}", "150")
    meta = _truncation_fields(total_count or len(tracks), len(tracks))
    return {
        "source": "kugou",
        "id": playlist_id,
        "title": _plain_text(info.get("specialname") or "酷狗歌单"),
        "cover": cover,
        "creator": _plain_text(info.get("nickname") or ""),
        "kind": "playlist",
        "count": len(tracks),
        "tracks": [track.to_dict() for track in tracks],
        "_tracks": tracks,
        **meta,
    }


async def _fivesing_playlist(client: httpx.AsyncClient, playlist_id: str) -> dict[str, Any]:
    try:
        detail = await fetch_json(
            client,
            "GET",
            "http://mobileapi.5sing.kugou.com/song/getsonglist",
            params={"id": playlist_id, "version": "6.0.3"},
            timeout=12.0,
        )
        songs_payload = await fetch_json(
            client,
            "GET",
            "http://mobileapi.5sing.kugou.com/song/getsonglistsong",
            params={"id": playlist_id, "version": "6.0.3"},
            timeout=12.0,
        )
    except FetchError as exc:
        raise SourceError(f"5sing 歌单解析失败：{exc}") from exc
    info = detail.get("data") if isinstance(detail, dict) else {}
    if not isinstance(info, dict):
        info = {}
    rows = songs_payload.get("data") if isinstance(songs_payload, dict) else []
    if not isinstance(rows, list):
        rows = []
    user = info.get("user") if isinstance(info.get("user"), dict) else {}
    tracks: list[Track] = []
    seen: set[str] = set()
    for item in rows[:MAX_PLAYLIST_TRACKS]:
        if not isinstance(item, dict) or not item.get("ID"):
            continue
        song_type = str(item.get("SK") or "yc").strip() or "yc"
        source_id = f"{item['ID']}:{song_type}"
        if source_id in seen:
            continue
        seen.add(source_id)
        singer = item.get("user") if isinstance(item.get("user"), dict) else {}
        tracks.append(
            Track(
                source="5sing",
                source_id=source_id,
                title=_plain_text(item.get("SN") or "未知曲目"),
                artists=[_plain_text(singer.get("NN") or "未知歌手")],
                album="",
                duration=0,
                cover_url="",
                qualities=["320k", "128k"],
                extra={"song_id": str(item["ID"]), "song_type": song_type},
            )
        )
    total_count = max(len(rows), int(info.get("S") or 0) if str(info.get("S") or "").isdigit() else len(rows))
    meta = _truncation_fields(total_count, len(tracks))
    return {
        "source": "5sing",
        "id": playlist_id,
        "title": _plain_text(info.get("T") or "5sing 歌单"),
        "cover": str(info.get("P") or ""),
        "creator": _plain_text(user.get("NN") or ""),
        "kind": "playlist",
        "count": len(tracks),
        "tracks": [track.to_dict() for track in tracks],
        "_tracks": tracks,
        **meta,
    }


async def _audius_playlist(client: httpx.AsyncClient, playlist_id: str) -> dict[str, Any]:
    try:
        detail = await fetch_json(
            client,
            "GET",
            f"https://api.audius.co/v1/playlists/{playlist_id}",
            params={"app_name": "MusicDock"},
            timeout=12.0,
        )
        tracks_payload = await fetch_json(
            client,
            "GET",
            f"https://api.audius.co/v1/playlists/{playlist_id}/tracks",
            params={"app_name": "MusicDock"},
            timeout=12.0,
        )
    except FetchError as exc:
        raise SourceError(f"Audius 歌单解析失败：{exc}") from exc
    info_rows = detail.get("data") if isinstance(detail, dict) else []
    info = info_rows[0] if isinstance(info_rows, list) and info_rows and isinstance(info_rows[0], dict) else {}
    rows = tracks_payload.get("data") if isinstance(tracks_payload, dict) else []
    if not isinstance(rows, list):
        rows = []
    user = info.get("user") if isinstance(info.get("user"), dict) else {}
    artwork = info.get("artwork") if isinstance(info.get("artwork"), dict) else {}
    tracks: list[Track] = []
    seen: set[str] = set()
    for item in rows[:MAX_PLAYLIST_TRACKS]:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        if item.get("is_streamable") is False:
            continue
        track_id = str(item["id"])
        if track_id in seen:
            continue
        seen.add(track_id)
        track_user = item.get("user") if isinstance(item.get("user"), dict) else {}
        track_art = item.get("artwork") if isinstance(item.get("artwork"), dict) else {}
        tracks.append(
            Track(
                source="audius",
                source_id=track_id,
                title=_plain_text(item.get("title") or "未知曲目"),
                artists=[_plain_text(track_user.get("name") or "Audius 音乐人")],
                album=_plain_text(item.get("genre") or "Audius"),
                duration=int(float(item.get("duration") or 0)),
                cover_url=str(track_art.get("480x480") or track_art.get("150x150") or ""),
                qualities=["320k", "128k"],
                extra={"permalink": item.get("permalink")},
            )
        )
    total_count = max(len(rows), int(info.get("track_count") or 0))
    meta = _truncation_fields(total_count, len(tracks))
    return {
        "source": "audius",
        "id": playlist_id,
        "title": _plain_text(info.get("playlist_name") or "Audius 歌单"),
        "cover": str(artwork.get("480x480") or artwork.get("150x150") or ""),
        "creator": _plain_text(user.get("name") or ""),
        "kind": "playlist",
        "count": len(tracks),
        "tracks": [track.to_dict() for track in tracks],
        "_tracks": tracks,
        **meta,
    }


def _truncation_fields(total: int, listed: int) -> dict[str, Any]:
    truncated = total > listed
    message = ""
    if truncated:
        message = (
            f"该歌单共 {total} 首，这次先载入前 {listed} 首。"
            "已载入的可以一次全部加入下载，曲库里已有的会自动跳过。"
        )
    return {
        "total_count": total,
        "listed_count": listed,
        "truncated": truncated,
        "truncation_message": message,
    }


async def _list_netease_charts(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    try:
        payload = await fetch_json(
            client,
            "GET",
            "https://music.163.com/api/toplist",
            headers={"Referer": "https://music.163.com/"},
            timeout=12.0,
        )
    except FetchError as exc:
        raise SourceError(f"网易云热榜加载失败：{exc}") from exc
    items: list[dict[str, Any]] = []
    for item in payload.get("list") or []:
        if not isinstance(item, dict):
            continue
        chart_id = str(item.get("id") or "")
        if not chart_id:
            continue
        cover = str(item.get("coverImgUrl") or "")
        if cover and "?" not in cover:
            cover += "?param=200y200"
        items.append(
            {
                "source": "netease",
                "source_label": "网易云",
                "id": chart_id,
                "title": str(item.get("name") or "未命名榜单"),
                "track_count": int(item.get("trackCount") or 0),
                "play_count": int(item.get("playCount") or 0),
                "cover": cover,
                "update_frequency": str(item.get("updateFrequency") or ""),
                "description": str(item.get("description") or "")[:120],
                "official": True,
                "kind": "chart",
            }
        )
    return items


async def _list_kuwo_charts(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    try:
        response = await fetch(
            client,
            "GET",
            "https://wapi.kuwo.cn/api/www/bang/bang/bangMenu",
            headers={"Referer": "https://kuwo.cn/"},
            timeout=12.0,
        )
        payload = parse_json(response.text)
    except (FetchError, ValueError) as exc:
        raise SourceError(f"酷我热榜加载失败：{exc}") from exc
    if int(payload.get("code") or 0) not in (0, 200) and payload.get("data") is None:
        raise SourceError("酷我热榜加载失败")
    groups: list[dict[str, Any]] = []
    for group in payload.get("data") or []:
        if not isinstance(group, dict):
            continue
        group_name = str(group.get("name") or "榜单")
        children: list[dict[str, Any]] = []
        for item in group.get("list") or []:
            if not isinstance(item, dict):
                continue
            # musicList 接口要用 sourceid，不是页面展示用的 id
            bang_id = str(item.get("sourceid") or "").strip()
            if not bang_id:
                continue
            children.append(
                {
                    "source": "kuwo",
                    "source_label": "酷我",
                    "id": bang_id,
                    "title": str(item.get("name") or "未命名榜单"),
                    "cover": str(item.get("pic") or ""),
                    "update_frequency": str(item.get("pub") or ""),
                    "description": str(item.get("intro") or "")[:120],
                    "group": group_name,
                    "track_count": 0,
                    "play_count": 0,
                    "official": group_name == "官方",
                    "kind": "chart",
                }
            )
        if children:
            groups.append({"name": group_name, "items": children})
    return groups


async def _list_qq_charts(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    try:
        payload = await fetch_json(
            client,
            "GET",
            "https://c.y.qq.com/v8/fcg-bin/fcg_myqq_toplist.fcg",
            params={
                "g_tk": "5381",
                "format": "json",
                "inCharset": "utf-8",
                "outCharset": "utf-8",
                "notice": "0",
                "platform": "h5",
                "needNewCode": "1",
            },
            headers={"Referer": "https://y.qq.com/"},
            timeout=12.0,
        )
    except FetchError as exc:
        raise SourceError(f"QQ 音乐热榜加载失败：{exc}") from exc
    top_list = dig(payload, "data", "topList", default=None)
    if top_list is None:
        top_list = payload.get("topList") or []
    items: list[dict[str, Any]] = []
    for item in top_list or []:
        if not isinstance(item, dict):
            continue
        chart_id = str(item.get("id") or item.get("topId") or "").strip()
        if not chart_id:
            continue
        items.append(
            {
                "source": "qq",
                "source_label": "QQ 音乐",
                "id": chart_id,
                "title": str(item.get("topTitle") or item.get("title") or "未命名榜单"),
                "cover": str(item.get("picUrl") or ""),
                "play_count": int(item.get("listenCount") or 0),
                "track_count": 0,
                "update_frequency": "",
                "official": True,
                "kind": "chart",
            }
        )
    return items


async def _netease_playlist(client: httpx.AsyncClient, playlist_id: str) -> dict[str, Any]:
    try:
        payload = await fetch_json(
            client,
            "GET",
            "https://music.163.com/api/v6/playlist/detail",
            params={"id": playlist_id, "n": str(MAX_PLAYLIST_TRACKS), "s": "0"},
            headers={"Referer": "https://music.163.com/"},
            timeout=12.0,
        )
    except FetchError as exc:
        raise SourceError(f"网易云歌单解析失败：{exc}") from exc
    playlist = dig(payload, "playlist", default={}) or {}
    seen_ids: set[str] = set()
    track_ids: list[str] = []
    for item in playlist.get("trackIds") or []:
        song_id = str(item.get("id") or "").strip()
        if not song_id or song_id in seen_ids:
            continue
        seen_ids.add(song_id)
        track_ids.append(song_id)
    declared = int(playlist.get("trackCount") or 0)
    total_count = max(len(track_ids), declared)
    track_ids = track_ids[:MAX_PLAYLIST_TRACKS]
    songs: list[dict] = []
    if track_ids:
        for start in range(0, len(track_ids), _NETEASE_DETAIL_CHUNK):
            chunk = track_ids[start : start + _NETEASE_DETAIL_CHUNK]
            try:
                detail = await fetch_json(
                    client,
                    "POST",
                    "https://music.163.com/api/song/detail",
                    data={"ids": "[" + ",".join(chunk) + "]"},
                    headers={"Referer": "https://music.163.com/"},
                    timeout=12.0,
                )
                songs.extend(detail.get("songs") or [])
            except FetchError:
                if not songs:
                    songs = playlist.get("tracks") or []
                break
    else:
        songs = playlist.get("tracks") or []

    by_id = {str(song.get("id")): song for song in songs if isinstance(song, dict)}
    tracks: list[Track] = []
    for song_id in track_ids or list(by_id):
        song = by_id.get(str(song_id))
        if not song:
            continue
        album = song.get("al") or song.get("album") or {}
        artists_raw = song.get("ar") or song.get("artists") or []
        maxbr = int(dig(song, "privilege", "maxbr", default=0) or 0)
        if maxbr >= 999000 or song.get("sqMusic"):
            qualities = ["flac", "320k", "128k"]
        elif maxbr >= 320000 or song.get("hMusic"):
            qualities = ["320k", "128k"]
        else:
            qualities = ["128k"]
        cover = str(album.get("picUrl") or "")
        if cover and "?" not in cover:
            cover += "?param=240y240"
        duration_ms = int(song.get("dt") or song.get("duration") or 0)
        tracks.append(
            Track(
                source="netease",
                source_id=str(song_id),
                title=str(song.get("name") or "未知曲目"),
                artists=[
                    str(a.get("name"))
                    for a in artists_raw
                    if isinstance(a, dict) and a.get("name")
                ],
                album=str(album.get("name") or ""),
                duration=int(duration_ms / 1000),
                cover_url=cover,
                qualities=qualities,
                extra={"fee": song.get("fee")},
            )
        )
    meta = _truncation_fields(total_count or len(tracks), len(tracks))
    return {
        "source": "netease",
        "id": playlist_id,
        "title": str(playlist.get("name") or "网易云歌单"),
        "cover": str(playlist.get("coverImgUrl") or ""),
        "creator": str(dig(playlist, "creator", "nickname", default="") or ""),
        "kind": "playlist",
        "count": len(tracks),
        "tracks": [track.to_dict() for track in tracks],
        "_tracks": tracks,
        **meta,
    }


async def _kuwo_playlist_page(
    client: httpx.AsyncClient, playlist_id: str, page: int
) -> tuple[dict[str, Any], list]:
    response = await fetch(
        client,
        "GET",
        "https://m.kuwo.cn/newh5app/wapi/api/www/playlist/playListInfo",
        params={"pid": playlist_id, "pn": str(page), "rn": str(_KUWO_PAGE_SIZE)},
        timeout=12.0,
    )
    payload = parse_json(response.text)
    data = payload.get("data") or {}
    if not isinstance(data, dict):
        data = {}
    items = data.get("musicList") or data.get("list") or []
    if not isinstance(items, list):
        items = []
    return data, items


def _kuwo_track(item: dict, *, bang_id: str = "") -> Track | None:
    rid = str(item.get("rid") or item.get("musicrid") or "").replace("MUSIC_", "")
    if not rid:
        return None
    pic = str(item.get("pic") or item.get("albumpic") or "")
    if pic and not pic.startswith("http"):
        pic = "https://img1.kuwo.cn/star/albumcover/" + pic.lstrip("/")
    extra = {"rid": rid}
    if bang_id:
        extra["bang_id"] = bang_id
    return Track(
        source="kuwo",
        source_id=rid,
        title=str(item.get("name") or "未知曲目"),
        artists=[str(item.get("artist") or "未知艺术家")],
        album=str(item.get("album") or ""),
        duration=int(item.get("duration") or 0),
        cover_url=pic,
        qualities=qualities_from_kuwo(item),
        extra=extra,
    )


def _collect_kuwo_tracks(pages: dict[int, list], *, bang_id: str = "") -> list[Track]:
    tracks: list[Track] = []
    seen_ids: set[str] = set()
    for page in sorted(pages):
        for item in pages[page]:
            if len(tracks) >= MAX_PLAYLIST_TRACKS:
                return tracks
            if not isinstance(item, dict):
                continue
            track = _kuwo_track(item, bang_id=bang_id)
            if not track or track.source_id in seen_ids:
                continue
            seen_ids.add(track.source_id)
            tracks.append(track)
    return tracks


async def _kuwo_playlist(client: httpx.AsyncClient, playlist_id: str) -> dict[str, Any]:
    try:
        data, first_items = await _kuwo_playlist_page(client, playlist_id, 1)
    except (FetchError, ValueError) as exc:
        raise SourceError(f"酷我歌单解析失败：{exc}") from exc
    title = str(data.get("name") or data.get("title") or "酷我歌单")
    cover = str(data.get("img") or data.get("img700") or "")
    creator = str(data.get("userName") or data.get("uname") or "")
    total_count = int(data.get("total") or 0)
    # 详情接口有 isOfficial，可标注；搜索列表没有时不强行标注
    official = bool(data.get("isOfficial"))
    pages = {1: first_items}
    wanted = min(total_count or len(first_items), MAX_PLAYLIST_TRACKS)
    page_count = max(1, (wanted + _KUWO_PAGE_SIZE - 1) // _KUWO_PAGE_SIZE)
    if page_count > 1 and len(first_items) >= _KUWO_PAGE_SIZE:
        semaphore = asyncio.Semaphore(_KUWO_PAGE_CONCURRENCY)

        async def load(page: int) -> tuple[int, list]:
            async with semaphore:
                try:
                    _, items = await _kuwo_playlist_page(client, playlist_id, page)
                except (FetchError, ValueError):
                    return page, []
                return page, items

        loaded = await asyncio.gather(*(load(page) for page in range(2, page_count + 1)))
        pages.update(dict(loaded))
    elif not total_count:
        page = 2
        while len(first_items) >= _KUWO_PAGE_SIZE and sum(len(items) for items in pages.values()) < MAX_PLAYLIST_TRACKS:
            try:
                _, items = await _kuwo_playlist_page(client, playlist_id, page)
            except (FetchError, ValueError):
                break
            if not items:
                break
            pages[page] = items
            if len(items) < _KUWO_PAGE_SIZE:
                break
            page += 1
    tracks = _collect_kuwo_tracks(pages)

    if not total_count:
        total_count = len(tracks)
    meta = _truncation_fields(total_count, len(tracks))
    return {
        "source": "kuwo",
        "id": playlist_id,
        "title": title,
        "cover": cover,
        "creator": creator,
        "official": official,
        "kind": "playlist",
        "count": len(tracks),
        "tracks": [track.to_dict() for track in tracks],
        "_tracks": tracks,
        **meta,
    }


async def _kuwo_bang(client: httpx.AsyncClient, bang_id: str) -> dict[str, Any]:
    """酷我榜单（bangId / sourceid），不要当成普通歌单 pid。"""
    tracks: list[Track] = []
    title = "酷我榜单"
    cover = ""
    total_count = 0
    page = 1
    seen_ids: set[str] = set()
    while len(tracks) < MAX_PLAYLIST_TRACKS:
        try:
            response = await fetch(
                client,
                "GET",
                "https://wapi.kuwo.cn/api/www/bang/bang/musicList",
                params={
                    "bangId": bang_id,
                    "pn": str(page),
                    "rn": str(_KUWO_BANG_PAGE_SIZE),
                },
                headers={"Referer": "https://kuwo.cn/"},
                timeout=12.0,
            )
            payload = parse_json(response.text)
        except (FetchError, ValueError) as exc:
            if page == 1:
                raise SourceError(f"酷我榜单解析失败：{exc}") from exc
            break
        if int(payload.get("code") or 0) not in (0, 200) and not (payload.get("data") or {}).get("musicList"):
            if page == 1:
                raise SourceError("酷我榜单解析失败")
            break
        data = payload.get("data") or {}
        if page == 1:
            title = str(data.get("name") or data.get("title") or "酷我榜单")
            cover = str(data.get("img") or data.get("pic") or "")
            total_count = int(data.get("num") or data.get("total") or 0)
        items = data.get("musicList") or []
        if not items:
            break
        for item in items:
            if len(tracks) >= MAX_PLAYLIST_TRACKS:
                break
            rid = str(item.get("rid") or item.get("musicrid") or "").replace("MUSIC_", "")
            if not rid or rid in seen_ids:
                continue
            seen_ids.add(rid)
            pic = str(item.get("pic") or item.get("albumpic") or "")
            if pic and not pic.startswith("http"):
                pic = "https://img1.kuwo.cn/star/albumcover/" + pic.lstrip("/")
            tracks.append(
                Track(
                    source="kuwo",
                    source_id=rid,
                    title=str(item.get("name") or "未知曲目"),
                    artists=[str(item.get("artist") or "未知艺术家")],
                    album=str(item.get("album") or ""),
                    duration=int(item.get("duration") or 0),
                    cover_url=pic,
                    qualities=qualities_from_kuwo(item),
                    extra={"rid": rid, "bang_id": bang_id},
                )
            )
        if len(items) < _KUWO_BANG_PAGE_SIZE:
            break
        page += 1
        if total_count and len(tracks) >= total_count:
            break

    if not total_count:
        total_count = len(tracks)
    # 接口有时不回 name，用常见官方榜兜底
    if title == "酷我榜单":
        fallback_names = {"16": "酷我热歌榜", "93": "酷我飙升榜", "17": "酷我新歌榜"}
        title = fallback_names.get(bang_id, title)
    meta = _truncation_fields(total_count, len(tracks))
    return {
        "source": "kuwo",
        "id": bang_id,
        "title": title,
        "cover": cover,
        "creator": "",
        "official": True,
        "kind": "chart",
        "count": len(tracks),
        "tracks": [track.to_dict() for track in tracks],
        "_tracks": tracks,
        **meta,
    }


async def _qq_playlist(client: httpx.AsyncClient, playlist_id: str) -> dict[str, Any]:
    try:
        payload = await fetch_json(
            client,
            "GET",
            "https://c.y.qq.com/qzone/fcg-bin/fcg_ucc_getcdinfo_byids_cp.fcg",
            params={
                "type": "1",
                "json": "1",
                "utf8": "1",
                "onlysong": "0",
                "disstid": playlist_id,
                "format": "json",
            },
            headers={"Referer": "https://y.qq.com/"},
            timeout=12.0,
        )
    except FetchError as exc:
        raise SourceError(f"QQ 音乐歌单解析失败：{exc}") from exc
    cdlist = payload.get("cdlist") or []
    playlist = cdlist[0] if cdlist else {}
    songs = playlist.get("songlist") or []
    seen_ids: set[str] = set()
    unique_songs: list[dict] = []
    for song in songs:
        if not isinstance(song, dict):
            continue
        mid = str(song.get("songmid") or "")
        if not mid or mid in seen_ids:
            continue
        seen_ids.add(mid)
        unique_songs.append(song)
    total_count = max(len(unique_songs), int(playlist.get("songnum") or playlist.get("total_song_num") or 0))
    songs = unique_songs[:MAX_PLAYLIST_TRACKS]
    tracks: list[Track] = []
    for song in songs:
        mid = str(song.get("songmid") or "")
        if not mid:
            continue
        album_mid = str(song.get("albummid") or "")
        tracks.append(
            Track(
                source="qq",
                source_id=mid,
                title=str(song.get("songname") or song.get("name") or "未知曲目"),
                artists=[
                    str(s.get("name"))
                    for s in (song.get("singer") or [])
                    if isinstance(s, dict) and s.get("name")
                ],
                album=str(song.get("albumname") or ""),
                duration=int(song.get("interval") or 0),
                cover_url=(
                    f"https://y.gtimg.cn/music/photo_new/T002R300x300M000{album_mid}.jpg"
                    if album_mid
                    else ""
                ),
                qualities=qualities_from_qq(song),
                extra={"mid": mid},
            )
        )
    meta = _truncation_fields(total_count, len(tracks))
    return {
        "source": "qq",
        "id": playlist_id,
        "title": _plain_text(playlist.get("dissname") or "QQ 音乐歌单"),
        "cover": str(playlist.get("logo") or ""),
        "creator": str(playlist.get("nickname") or ""),
        "kind": "playlist",
        "count": len(tracks),
        "tracks": [track.to_dict() for track in tracks],
        "_tracks": tracks,
        **meta,
    }


async def _qq_toplist(client: httpx.AsyncClient, top_id: str) -> dict[str, Any]:
    tracks: list[Track] = []
    title = "QQ 音乐榜单"
    cover = ""
    total_count = 0
    begin = 0
    page_size = 50  # 该接口单次常返回最多约 50 首
    seen: set[str] = set()
    while len(tracks) < MAX_PLAYLIST_TRACKS:
        try:
            payload = await fetch_json(
                client,
                "GET",
                "https://c.y.qq.com/v8/fcg-bin/fcg_v8_toplist_cp.fcg",
                params={
                    "topid": top_id,
                    "format": "json",
                    "inCharset": "utf8",
                    "outCharset": "utf-8",
                    "notice": "0",
                    "platform": "yqq.json",
                    "needNewCode": "0",
                    "tpl": "3",
                    "page": "detail",
                    "type": "top",
                    "song_begin": str(begin),
                    "song_num": str(page_size),
                },
                headers={"Referer": "https://y.qq.com/"},
                timeout=12.0,
            )
        except FetchError as exc:
            if begin == 0:
                raise SourceError(f"QQ 音乐榜单解析失败：{exc}") from exc
            break
        if begin == 0:
            topinfo = payload.get("topinfo") or {}
            title = str(topinfo.get("ListName") or topinfo.get("title") or "QQ 音乐榜单")
            cover = str(topinfo.get("pic") or topinfo.get("pic_v2") or "")
            total_count = int(payload.get("total_song_num") or payload.get("total") or 0)
        songlist = payload.get("songlist") or []
        if not songlist:
            break
        before = len(tracks)
        for row in songlist:
            if len(tracks) >= MAX_PLAYLIST_TRACKS:
                break
            song = row.get("data") if isinstance(row, dict) and isinstance(row.get("data"), dict) else row
            if not isinstance(song, dict):
                continue
            mid = str(song.get("songmid") or "")
            if not mid or mid in seen:
                continue
            seen.add(mid)
            album_mid = str(song.get("albummid") or "")
            tracks.append(
                Track(
                    source="qq",
                    source_id=mid,
                    title=str(song.get("songname") or song.get("name") or "未知曲目"),
                    artists=[
                        str(s.get("name"))
                        for s in (song.get("singer") or [])
                        if isinstance(s, dict) and s.get("name")
                    ],
                    album=str(song.get("albumname") or ""),
                    duration=int(song.get("interval") or 0),
                    cover_url=(
                        f"https://y.gtimg.cn/music/photo_new/T002R300x300M000{album_mid}.jpg"
                        if album_mid
                        else ""
                    ),
                    qualities=qualities_from_qq(song),
                    extra={"mid": mid, "top_id": top_id},
                )
            )
        if len(tracks) == before:
            break
        begin += len(songlist)
        if total_count and begin >= total_count:
            break

    if not total_count:
        total_count = len(tracks)
    meta = _truncation_fields(total_count, len(tracks))
    return {
        "source": "qq",
        "id": top_id,
        "title": title,
        "cover": cover,
        "creator": "",
        "official": True,
        "kind": "chart",
        "count": len(tracks),
        "tracks": [track.to_dict() for track in tracks],
        "_tracks": tracks,
        **meta,
    }

