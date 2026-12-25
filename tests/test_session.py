"""退出后再打开：搜索记录、结果列表和播放队列都还在，搜索记录可以删。"""

from pathlib import Path

from fastapi.testclient import TestClient

from musicdock.api import create_app
from musicdock.session_store import SessionStore


def test_session_store_keeps_list_and_history(tmp_path: Path):
    store = SessionStore(tmp_path / "session.json")
    store.add_history("晴天 周杰伦")
    store.add_history("机器铃 砍菜刀")
    store.add_history("晴天 周杰伦")
    store.update(
        {
            "keyword": "晴天 周杰伦",
            "results": [
                {
                    "uid": "kuwo:1",
                    "source": "kuwo",
                    "source_id": "1",
                    "title": "晴天",
                    "artists": ["周杰伦"],
                }
            ],
            "play_queue": [
                {
                    "kind": "preview",
                    "item": {
                        "uid": "kuwo:1",
                        "source": "kuwo",
                        "source_id": "1",
                        "title": "晴天",
                        "artists": ["周杰伦"],
                    },
                }
            ],
            "play_queue_title": "精选华语",
            "play_index": 0,
            "play_position": 42.5,
            "play_memory": {
                "qq:playlist:123": {
                    "uid": "qq:abc",
                    "index": 12,
                    "position": 18.2,
                    "title": "月亮惹的祸",
                    "kind": "preview",
                }
            },
        }
    )

    loaded = SessionStore(tmp_path / "session.json").load()
    assert loaded["search_history"] == ["晴天 周杰伦", "机器铃 砍菜刀"]
    assert loaded["results"][0]["title"] == "晴天"
    assert loaded["play_queue"][0]["item"]["source_id"] == "1"
    assert loaded["play_queue_title"] == "精选华语"
    assert loaded["play_position"] == 42.5
    assert loaded["play_memory"]["qq:playlist:123"]["index"] == 12
    assert loaded["play_memory"]["qq:playlist:123"]["title"] == "月亮惹的祸"

    store.remove_history("机器铃 砍菜刀")
    assert SessionStore(tmp_path / "session.json").load()["search_history"] == ["晴天 周杰伦"]
    store.clear_history()
    assert SessionStore(tmp_path / "session.json").load()["search_history"] == []
    assert SessionStore(tmp_path / "session.json").load()["results"][0]["title"] == "晴天"


def test_session_api_roundtrip_and_manual_history_delete():
    app = create_app()
    with TestClient(app) as client:
        saved = client.put(
            "/api/session",
            json={
                "keyword": "成都 赵雷",
                "results": [
                    {
                        "uid": "kuwo:345182170",
                        "source": "kuwo",
                        "source_id": "345182170",
                        "title": "成都",
                        "artists": ["赵雷"],
                        "duration": 328,
                    }
                ],
                "play_queue": [
                    {
                        "kind": "preview",
                        "item": {
                            "uid": "kuwo:345182170",
                            "source": "kuwo",
                            "source_id": "345182170",
                            "title": "成都",
                            "artists": ["赵雷"],
                        },
                    }
                ],
                "play_index": 0,
                "play_position": 9.5,
                "play_memory": {
                    "search:成都 赵雷": {
                        "uid": "kuwo:345182170",
                        "index": 0,
                        "position": 9.5,
                        "title": "成都",
                        "kind": "preview",
                    }
                },
            },
        )
        assert saved.status_code == 200

        client.post("/api/session/history", json={"keyword": "成都 赵雷"})
        client.post("/api/session/history", json={"keyword": "晴天"})
        history = client.get("/api/session").json()["search_history"]
        assert history[:2] == ["晴天", "成都 赵雷"]

        removed = client.delete("/api/session/history", params={"keyword": "晴天"})
        assert removed.status_code == 200
        assert removed.json()["search_history"] == ["成都 赵雷"]

        again = client.get("/api/session").json()
        assert again["results"][0]["title"] == "成都"
        assert again["play_queue"][0]["item"]["title"] == "成都"
        assert again["play_position"] == 9.5
        assert again["play_memory"]["search:成都 赵雷"]["uid"] == "kuwo:345182170"

        cleared = client.delete("/api/session/history")
        assert cleared.json()["search_history"] == []
        assert client.get("/api/session").json()["results"][0]["title"] == "成都"
