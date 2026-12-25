"""歌单曲目缓存：隔夜、重启后仍能按 uid 找回，前端回传也不能冲掉内部参数。"""

from __future__ import annotations

import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

from musicdock.api import create_app
from musicdock.models import Track
from musicdock.search import SearchService


def _track(**extra) -> Track:
    return Track(
        source="kuwo",
        source_id="6716077",
        title="晴天",
        artists=["周杰伦"],
        album="叶惠美",
        duration=269,
        extra=extra or {"rid": "6716077"},
    )


def test_cache_survives_reload_after_two_hours(tmp_path: Path):
    path = tmp_path / "track_cache.json"
    SearchService(cache_path=path).remember([_track()])
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["tracks"][0]["saved_at"] = time.time() - 2 * 3600
    path.write_text(json.dumps(payload), encoding="utf-8")

    loaded = SearchService(cache_path=path).get("kuwo:6716077")
    assert loaded is not None
    assert loaded.title == "晴天"
    assert loaded.extra["rid"] == "6716077"


def test_cache_expires_after_ttl(tmp_path: Path):
    path = tmp_path / "track_cache.json"
    SearchService(cache_path=path, ttl=3600).remember([_track()])
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["tracks"][0]["saved_at"] = time.time() - 7200
    path.write_text(json.dumps(payload), encoding="utf-8")

    assert SearchService(cache_path=path, ttl=3600).get("kuwo:6716077") is None


def test_remember_keeps_extra_when_client_sends_public_fields():
    service = SearchService()
    service.remember([_track(rid="6716077", formats=["flac"])])
    service.remember(
        [
            Track(
                source="kuwo",
                source_id="6716077",
                title="晴天",
                artists=["周杰伦"],
            )
        ]
    )
    loaded = service.get("kuwo:6716077")
    assert loaded is not None
    assert loaded.extra["rid"] == "6716077"
    assert loaded.extra["formats"] == ["flac"]


def test_remember_endpoint_restores_track_for_preview_lookup():
    app = create_app()
    with TestClient(app) as client:
        missing = client.get("/api/track/kuwo:6716077")
        assert missing.status_code == 404

        remembered = client.post(
            "/api/tracks/remember",
            json={
                "tracks": [
                    {
                        "source": "kuwo",
                        "source_id": "6716077",
                        "title": "晴天",
                        "artists": ["周杰伦"],
                        "album": "叶惠美",
                        "duration": 269,
                    }
                ]
            },
        )
        assert remembered.status_code == 200
        assert remembered.json()["count"] == 1

        detail = client.get("/api/track/kuwo:6716077")
        assert detail.status_code == 200
        assert detail.json()["track"]["title"] == "晴天"


def test_download_accepts_track_fields_when_uid_cache_is_empty():
    app = create_app()
    with TestClient(app) as client:
        response = client.post(
            "/api/downloads",
            json={
                "items": [
                    {
                        "uid": "jamendo:cache-miss-test",
                        "source": "jamendo",
                        "source_id": "cache-miss-test",
                        "title": "缓存未命中测试",
                        "artists": ["测试"],
                    }
                ],
                "quality": "320k",
            },
        )
        assert response.status_code == 200
        assert response.json()["count"] == 1
        job_id = response.json()["jobs"][0]["id"]
        client.delete(f"/api/downloads/{job_id}")
