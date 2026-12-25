from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from musicdock.playlist import (
    MAX_PLAYLIST_TRACKS,
    detect_playlist,
    fetch_chart,
    fetch_playlist,
    fetch_playlist_by_id,
    list_browse_catalog,
    list_netease_plaza,
    qualities_from_kuwo,
    qualities_from_qq,
    search_playlists,
)
from musicdock.sources.base import SourceError


def test_detects_netease_playlist():
    assert detect_playlist("https://music.163.com/#/playlist?id=7583298906") == (
        "netease",
        "7583298906",
    )
    assert detect_playlist("https://music.163.com/playlist/123456") == ("netease", "123456")


def test_detects_kuwo_playlist():
    assert detect_playlist("https://www.kuwo.cn/playlist_detail/2358858706") == (
        "kuwo",
        "2358858706",
    )


def test_detects_qq_playlist():
    assert detect_playlist("https://y.qq.com/n/ryqq_v2/playlist/8740590963") == (
        "qq",
        "8740590963",
    )


def test_rejects_unknown_url():
    assert detect_playlist("https://example.com/playlist?id=1") is None


@pytest.mark.asyncio
async def test_search_playlists_parses_netease_and_kuwo(monkeypatch):
    async def fake_gather(client, keyword, limit, sources=None):
        assert keyword == "一人一首成名曲"
        assert limit == 8
        return (
            [
                {
                    "source": "netease",
                    "source_label": "网易云",
                    "id": "83169609",
                    "title": "一人一首成名曲【华语篇】",
                    "creator": "呆萌Damon",
                    "track_count": 388,
                    "play_count": 1000,
                    "cover": "",
                    "official": False,
                    "playlist_type": "UGC",
                }
            ],
            [
                {
                    "source": "kuwo",
                    "source_label": "酷我",
                    "id": "3163381437",
                    "title": "一人一首成名曲",
                    "creator": "mercury",
                    "track_count": 1020,
                    "play_count": 2000,
                    "cover": "",
                    "official": False,
                    "playlist_type": "",
                }
            ],
        )

    monkeypatch.setattr("musicdock.playlist._gather_search", fake_gather)
    result = await search_playlists(AsyncMock(), "一人一首成名曲")
    assert result["count"] == 2
    # 曲目更多的酷我排前面
    assert result["items"][0]["id"] == "3163381437"
    assert result["items"][1]["source"] == "netease"
    assert "模糊" in " ".join(result["notes"])


@pytest.mark.asyncio
async def test_search_playlists_prefers_exact_title(monkeypatch):
    async def fake_gather(client, keyword, limit, sources=None):
        return (
            [
                {
                    "source": "netease",
                    "id": "big",
                    "title": "一人一首成名曲 加长版",
                    "track_count": 5000,
                    "play_count": 9,
                },
                {
                    "source": "kuwo",
                    "id": "exact",
                    "title": "一人一首成名曲",
                    "track_count": 12,
                    "play_count": 1,
                },
            ],
            [],
        )

    monkeypatch.setattr("musicdock.playlist._gather_search", fake_gather)
    result = await search_playlists(AsyncMock(), "一人一首成名曲")
    assert result["items"][0]["id"] == "exact"


def test_playlist_fuzzy_rank_keeps_partial_title_matches():
    from musicdock.playlist import _playlist_sort_key

    partial = {"title": "老歌新唱R&B", "creator": "", "track_count": 20, "play_count": 10}
    unrelated = {"title": "轻音乐合集", "creator": "", "track_count": 900, "play_count": 99999}
    assert _playlist_sort_key(partial, "老歌r&b") > _playlist_sort_key(unrelated, "老歌r&b")


def test_playlist_title_decodes_escaped_ampersand():
    from musicdock.playlist import _kuwo_playlist_item

    item = _kuwo_playlist_item({"playlistid": "1", "name": "老歌新唱R\\\\u0026B", "songnum": 3})
    assert item is not None
    assert item["title"] == "老歌新唱R&B"


@pytest.mark.asyncio
async def test_search_playlists_respects_enabled_sources_without_playlists():
    result = await search_playlists(AsyncMock(), "老歌r&b", sources=["fma", "jamendo"])
    assert result["count"] == 0
    assert result["items"] == []


def test_playlist_track_formats():
    assert qualities_from_qq({"sizeflac": 20_000_000, "size320": 8_000_000, "size128": 3_000_000})[0] == "flac"
    assert qualities_from_qq({"size320": 0, "size128": 3_000_000}) == ["128k"]
    assert qualities_from_qq({}) == ["320k", "128k"]
    assert "flac" in qualities_from_kuwo({"MINFO": "level:ff,bitrate:2000,format:flac,size:10"})
    assert qualities_from_kuwo({"hasLossless": True})[0] == "flac"
    assert qualities_from_kuwo({"hasLossless": False}) == ["320k", "128k"]
    assert qualities_from_kuwo({"formats": "MP3H"}) == ["320k", "128k"]
    assert qualities_from_kuwo({}) == ["320k", "128k"]


@pytest.mark.asyncio
async def test_search_playlists_pages_until_source_total(monkeypatch):
    netease_offsets: list[str] = []
    kuwo_pages: list[str] = []

    async def fake_fetch_json(client, method, url, **kwargs):
        if "cloudsearch" not in url:
            return {}
        data = kwargs.get("data") or {}
        offset = str(data.get("offset") or "0")
        netease_offsets.append(offset)
        start = int(offset)
        playlists = [
            {"id": str(1000 + index), "name": f"网易云歌单{index}", "trackCount": 10, "playCount": 1}
            for index in range(start, min(start + 100, 150))
        ]
        return {"result": {"playlistCount": 150, "playlists": playlists}}

    async def fake_fetch(client, method, url, **kwargs):
        if "kuwo.cn" not in url:
            return SimpleNamespace(text="{}")
        params = kwargs.get("params") or {}
        pn = str(params.get("pn") or "0")
        kuwo_pages.append(pn)
        start = int(pn) * 100
        abslist = [
            {"playlistid": str(2000 + index), "name": f"酷我歌单{index}", "songnum": 8, "playcnt": 2}
            for index in range(start, min(start + 100, 120))
        ]
        return SimpleNamespace(text=__import__("json").dumps({"TOTAL": 120, "abslist": abslist}))

    monkeypatch.setattr("musicdock.playlist.fetch_json", fake_fetch_json)
    monkeypatch.setattr("musicdock.playlist.fetch", fake_fetch)
    monkeypatch.setattr("musicdock.playlist.parse_json", __import__("json").loads)

    result = await search_playlists(
        AsyncMock(), "华语", limit_per_source=1000, sources=["netease", "kuwo"]
    )
    assert result["count"] == 270
    assert netease_offsets == ["0", "100"]
    assert kuwo_pages == ["0", "1"]
    assert {item["source"] for item in result["items"]} == {"netease", "kuwo"}


@pytest.mark.asyncio
async def test_search_playlists_rejects_url_like_query():
    with pytest.raises(SourceError, match="链接"):
        await search_playlists(AsyncMock(), "https://music.163.com/#/playlist?id=1")


@pytest.mark.asyncio
async def test_fetch_playlist_by_id_routes(monkeypatch):
    called = {}

    async def fake_netease(client, playlist_id):
        called["netease"] = playlist_id
        return {"source": "netease", "id": playlist_id, "tracks": [], "_tracks": [], "count": 0}

    async def fake_kuwo(client, playlist_id):
        called["kuwo"] = playlist_id
        return {"source": "kuwo", "id": playlist_id, "tracks": [], "_tracks": [], "count": 0}

    monkeypatch.setattr("musicdock.playlist._netease_playlist", fake_netease)
    monkeypatch.setattr("musicdock.playlist._kuwo_playlist", fake_kuwo)
    await fetch_playlist_by_id(AsyncMock(), "netease", "111")
    await fetch_playlist_by_id(AsyncMock(), "kuwo", "222")
    assert called == {"netease": "111", "kuwo": "222"}


@pytest.mark.asyncio
async def test_link_import_still_uses_detect(monkeypatch):
    async def fake_by_id(client, source, playlist_id):
        return {
            "source": source,
            "id": playlist_id,
            "title": "demo",
            "count": 0,
            "tracks": [],
            "_tracks": [],
        }

    monkeypatch.setattr("musicdock.playlist.fetch_playlist_by_id", fake_by_id)
    result = await fetch_playlist(AsyncMock(), "https://www.kuwo.cn/playlist_detail/2358858706")
    assert result["source"] == "kuwo"
    assert result["id"] == "2358858706"


@pytest.mark.asyncio
async def test_netease_playlist_truncates_at_max(monkeypatch):
    track_ids = [{"id": i} for i in range(1, MAX_PLAYLIST_TRACKS + 51)]

    async def fake_fetch_json(client, method, url, **kwargs):
        if "playlist/detail" in url:
            return {
                "playlist": {
                    "name": "超大歌单",
                    "coverImgUrl": "",
                    "creator": {"nickname": "测试"},
                    "trackIds": track_ids,
                    "trackCount": len(track_ids),
                    "tracks": [],
                }
            }
        if "song/detail" in url:
            ids_text = kwargs["data"]["ids"].strip("[]")
            ids = [part.strip() for part in ids_text.split(",") if part.strip()]
            return {
                "songs": [
                    {
                        "id": int(song_id),
                        "name": f"曲目{song_id}",
                        "ar": [{"name": "歌手"}],
                        "al": {"name": "专辑", "picUrl": ""},
                        "dt": 180000,
                    }
                    for song_id in ids
                ]
            }
        raise AssertionError(url)

    monkeypatch.setattr("musicdock.playlist.fetch_json", fake_fetch_json)
    result = await fetch_playlist_by_id(AsyncMock(), "netease", "999")
    assert result["truncated"] is True
    assert result["listed_count"] == MAX_PLAYLIST_TRACKS
    assert result["total_count"] == MAX_PLAYLIST_TRACKS + 50
    assert result["count"] == MAX_PLAYLIST_TRACKS
    assert f"前 {MAX_PLAYLIST_TRACKS} 首" in result["truncation_message"]


@pytest.mark.asyncio
async def test_kuwo_playlist_paginates_and_truncates(monkeypatch):
    pages: dict[int, list[dict]] = {}
    # 12 页 * 100 = 1200，超过 1000 应截断
    for page in range(1, 13):
        pages[page] = [
            {
                "rid": page * 1000 + i,
                "name": f"歌{page}-{i}",
                "artist": "歌手",
                "album": "",
                "duration": 200,
                "pic": "",
            }
            for i in range(100)
        ]

    async def fake_fetch(client, method, url, **kwargs):
        pn = int(kwargs["params"]["pn"])
        body = {
            "data": {
                "name": "一人一首成名曲",
                "img": "",
                "userName": "mercury",
                "total": 1200,
                "isOfficial": 1,
                "musicList": pages.get(pn, []),
            }
        }
        return SimpleNamespace(text=__import__("json").dumps(body))

    monkeypatch.setattr("musicdock.playlist.fetch", fake_fetch)
    result = await fetch_playlist_by_id(AsyncMock(), "kuwo", "3163381437")
    assert result["official"] is True
    assert result["count"] == min(1200, MAX_PLAYLIST_TRACKS)
    assert result["total_count"] == 1200
    assert result["listed_count"] == min(1200, MAX_PLAYLIST_TRACKS)
    assert result["truncated"] is (1200 > MAX_PLAYLIST_TRACKS)
    assert result["tracks"][0]["title"] == "歌1-0"
    assert result["tracks"][-1]["title"] == "歌12-99"

@pytest.mark.asyncio
async def test_list_browse_catalog_parses_three_platforms(monkeypatch):
    async def fake_netease(client):
        return [
            {
                "source": "netease",
                "source_label": "网易云",
                "id": "3778678",
                "title": "热歌榜",
                "track_count": 200,
                "play_count": 1,
                "cover": "",
                "update_frequency": "每日更新",
                "description": "",
                "official": True,
                "kind": "chart",
            }
        ]

    async def fake_kuwo(client):
        return [
            {
                "name": "官方",
                "items": [
                    {
                        "source": "kuwo",
                        "source_label": "酷我",
                        "id": "16",
                        "title": "酷我热歌榜",
                        "cover": "",
                        "update_frequency": "今日更新",
                        "description": "",
                        "group": "官方",
                        "track_count": 0,
                        "play_count": 0,
                        "official": True,
                        "kind": "chart",
                    }
                ],
            }
        ]

    async def fake_qq(client):
        return [
            {
                "source": "qq",
                "source_label": "QQ 音乐",
                "id": "26",
                "title": "巅峰榜·热歌",
                "cover": "",
                "play_count": 1,
                "track_count": 0,
                "update_frequency": "",
                "official": True,
                "kind": "chart",
            }
        ]

    async def fake_plaza(client, *, cat="全部", limit=16, offset=0):
        return {
            "source": "netease",
            "items": [
                {
                    "source": "netease",
                    "id": "1",
                    "title": "用户歌单A",
                    "official": False,
                    "kind": "playlist",
                    "track_count": 10,
                    "play_count": 0,
                    "cover": "",
                    "creator": "某人",
                    "category": cat,
                }
            ],
            "total": 1,
            "count": 1,
        }

    monkeypatch.setattr("musicdock.playlist._list_netease_charts", fake_netease)
    monkeypatch.setattr("musicdock.playlist._list_kuwo_charts", fake_kuwo)
    monkeypatch.setattr("musicdock.playlist._list_qq_charts", fake_qq)
    monkeypatch.setattr("musicdock.playlist.list_netease_plaza", fake_plaza)

    from musicdock.playlist import list_browse_catalog

    result = await list_browse_catalog(AsyncMock())
    by_source = {p["source"]: p for p in result["platforms"]}
    assert by_source["netease"]["charts"][0]["id"] == "3778678"
    assert by_source["netease"]["playlists"][0]["official"] is False
    assert by_source["kuwo"]["charts"][0]["id"] == "16"
    assert by_source["qq"]["charts"][0]["title"] == "巅峰榜·热歌"


@pytest.mark.asyncio
async def test_fetch_chart_routes_kuwo_and_qq(monkeypatch):
    called = {}

    async def fake_netease(client, playlist_id):
        called["netease"] = playlist_id
        return {"source": "netease", "id": playlist_id, "tracks": [], "_tracks": [], "count": 0}

    async def fake_kuwo_bang(client, bang_id):
        called["kuwo"] = bang_id
        return {
            "source": "kuwo",
            "id": bang_id,
            "kind": "chart",
            "official": True,
            "tracks": [],
            "_tracks": [],
            "count": 0,
        }

    async def fake_qq_top(client, top_id):
        called["qq"] = top_id
        return {
            "source": "qq",
            "id": top_id,
            "kind": "chart",
            "official": True,
            "tracks": [],
            "_tracks": [],
            "count": 0,
        }

    monkeypatch.setattr("musicdock.playlist._netease_playlist", fake_netease)
    monkeypatch.setattr("musicdock.playlist._kuwo_bang", fake_kuwo_bang)
    monkeypatch.setattr("musicdock.playlist._qq_toplist", fake_qq_top)

    from musicdock.playlist import fetch_chart, fetch_playlist_by_id

    await fetch_chart(AsyncMock(), "netease", "3778678")
    await fetch_chart(AsyncMock(), "kuwo", "16")
    await fetch_chart(AsyncMock(), "qq", "26")
    assert called == {"netease": "3778678", "kuwo": "16", "qq": "26"}

    called.clear()
    await fetch_playlist_by_id(AsyncMock(), "kuwo", "16", kind="chart")
    assert called == {"kuwo": "16"}


@pytest.mark.asyncio
async def test_kuwo_bang_parses_music_list(monkeypatch):
    async def fake_fetch(client, method, url, **kwargs):
        assert "bang/musicList" in url
        assert kwargs["params"]["bangId"] == "16"
        body = {
            "code": 200,
            "data": {
                "name": "酷我热歌榜",
                "num": 3,
                "musicList": [
                    {
                        "rid": 101,
                        "name": "歌A",
                        "artist": "歌手A",
                        "album": "",
                        "duration": 200,
                        "pic": "",
                    },
                    {
                        "rid": 102,
                        "name": "歌B",
                        "artist": "歌手B",
                        "album": "",
                        "duration": 180,
                        "pic": "",
                    },
                ],
            },
        }
        return SimpleNamespace(text=__import__("json").dumps(body))

    monkeypatch.setattr("musicdock.playlist.fetch", fake_fetch)
    from musicdock.playlist import fetch_chart

    result = await fetch_chart(AsyncMock(), "kuwo", "16")
    assert result["kind"] == "chart"
    assert result["official"] is True
    assert result["title"] == "酷我热歌榜"
    assert result["count"] == 2
    assert result["tracks"][0]["source"] == "kuwo"
    assert result["tracks"][0]["title"] == "歌A"


@pytest.mark.asyncio
async def test_qq_toplist_parses_songlist(monkeypatch):
    async def fake_fetch_json(client, method, url, **kwargs):
        assert "fcg_v8_toplist_cp.fcg" in url
        assert kwargs["params"]["topid"] == "26"
        return {
            "total_song_num": 2,
            "topinfo": {"ListName": "巅峰榜·热歌"},
            "songlist": [
                {
                    "data": {
                        "songmid": "mid001",
                        "songname": "一眼万年",
                        "singer": [{"name": "林俊杰"}],
                        "albumname": "专辑",
                        "albummid": "alb001",
                        "interval": 258,
                    }
                },
                {
                    "data": {
                        "songmid": "mid002",
                        "songname": "歌B",
                        "singer": [{"name": "歌手B"}],
                        "albumname": "",
                        "albummid": "",
                        "interval": 200,
                    }
                },
            ],
        }

    monkeypatch.setattr("musicdock.playlist.fetch_json", fake_fetch_json)
    from musicdock.playlist import fetch_chart

    result = await fetch_chart(AsyncMock(), "qq", "26")
    assert result["title"] == "巅峰榜·热歌"
    assert result["count"] == 2
    assert result["tracks"][0]["source_id"] == "mid001"
    assert result["kind"] == "chart"


@pytest.mark.asyncio
async def test_netease_plaza_not_marked_official(monkeypatch):
    async def fake_fetch_json(client, method, url, **kwargs):
        assert "playlist/list" in url
        assert kwargs["params"]["cat"] == "华语"
        return {
            "total": 1,
            "playlists": [
                {
                    "id": 99,
                    "name": "华语精选",
                    "trackCount": 40,
                    "playCount": 100,
                    "coverImgUrl": "https://example.com/a.jpg",
                    "creator": {"nickname": "用户甲"},
                }
            ],
        }

    monkeypatch.setattr("musicdock.playlist.fetch_json", fake_fetch_json)
    from musicdock.playlist import list_netease_plaza

    result = await list_netease_plaza(AsyncMock(), cat="华语")
    assert result["items"][0]["official"] is False
    assert result["items"][0]["kind"] == "playlist"
    assert "官方" in " ".join(result["notes"]) or "非" in " ".join(result["notes"]) or "用户" in " ".join(result["notes"])

