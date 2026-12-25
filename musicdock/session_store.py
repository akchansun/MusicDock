"""退出后再打开时，恢复搜索记录、结果列表和播放队列。"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

_HISTORY_LIMIT = 30
_LIST_LIMIT = 10000
_MEMORY_LIMIT = 80


def empty_session() -> dict[str, Any]:
    return {
        "search_history": [],
        "keyword": "",
        "results": [],
        "browse": None,
        "play_queue": [],
        "play_queue_title": "",
        "play_index": -1,
        "playing": None,
        "play_position": 0,
        "play_memory": {},
    }


class SessionStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def load(self) -> dict[str, Any]:
        with self._lock:
            return self._load_unlocked()

    def save(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            return self._save_unlocked(payload)

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            current = self._load_unlocked()
            for key in empty_session():
                if key in patch:
                    current[key] = patch[key]
            return self._save_unlocked(current)

    def add_history(self, keyword: str) -> dict[str, Any]:
        with self._lock:
            current = self._load_unlocked()
            text = _clean_keyword(keyword)
            if text:
                current["search_history"] = [text, *[item for item in current["search_history"] if item != text]]
            return self._save_unlocked(current)

    def remove_history(self, keyword: str) -> dict[str, Any]:
        with self._lock:
            current = self._load_unlocked()
            text = _clean_keyword(keyword)
            current["search_history"] = [item for item in current["search_history"] if item != text]
            return self._save_unlocked(current)

    def clear_history(self) -> dict[str, Any]:
        with self._lock:
            current = self._load_unlocked()
            current["search_history"] = []
            return self._save_unlocked(current)

    def _load_unlocked(self) -> dict[str, Any]:
        if not self.path.is_file():
            return empty_session()
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return empty_session()
        if not isinstance(payload, dict):
            return empty_session()
        return normalize_session(payload)

    def _save_unlocked(self, payload: dict[str, Any]) -> dict[str, Any]:
        session = normalize_session(payload)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(session, ensure_ascii=False), encoding="utf-8")
        temporary.replace(self.path)
        return session


def normalize_session(payload: dict[str, Any]) -> dict[str, Any]:
    session = empty_session()
    history: list[str] = []
    seen: set[str] = set()
    for item in payload.get("search_history") or []:
        text = _clean_keyword(item)
        if not text or text in seen:
            continue
        seen.add(text)
        history.append(text)
        if len(history) >= _HISTORY_LIMIT:
            break
    session["search_history"] = history
    session["keyword"] = _clean_keyword(payload.get("keyword"))
    session["results"] = _clean_tracks(payload.get("results"))
    browse = payload.get("browse")
    session["browse"] = browse if isinstance(browse, dict) else None
    session["play_queue"] = _clean_queue(payload.get("play_queue"))
    session["play_queue_title"] = _clean_keyword(payload.get("play_queue_title"))[:80]
    try:
        session["play_index"] = int(payload.get("play_index"))
    except (TypeError, ValueError):
        session["play_index"] = -1
    if session["play_index"] < 0 or session["play_index"] >= len(session["play_queue"]):
        session["play_index"] = 0 if session["play_queue"] else -1
    playing = payload.get("playing")
    session["playing"] = playing if isinstance(playing, dict) else None
    session["play_position"] = _clean_position(payload.get("play_position"))
    session["play_memory"] = _clean_memory(payload.get("play_memory"))
    return session


def _clean_keyword(value: Any) -> str:
    return " ".join(str(value or "").split())[:100]


def _clean_tracks(rows: Any) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    if not isinstance(rows, list):
        return cleaned
    for row in rows:
        if not isinstance(row, dict):
            continue
        if not row.get("source") or not row.get("source_id"):
            continue
        item = dict(row)
        item["uid"] = str(item.get("uid") or f"{item['source']}:{item['source_id']}")
        cleaned.append(item)
        if len(cleaned) >= _LIST_LIMIT:
            break
    return cleaned


def _clean_position(value: Any) -> float:
    try:
        position = float(value)
    except (TypeError, ValueError):
        return 0.0
    if position < 0 or position != position:
        return 0.0
    return round(position, 3)


def _clean_memory(payload: Any) -> dict[str, dict[str, Any]]:
    cleaned: dict[str, dict[str, Any]] = {}
    if not isinstance(payload, dict):
        return cleaned
    for raw_key, raw_item in payload.items():
        key = " ".join(str(raw_key or "").split())[:180]
        if not key or not isinstance(raw_item, dict):
            continue
        uid = str(raw_item.get("uid") or "").strip()
        if not uid:
            continue
        try:
            index = int(raw_item.get("index"))
        except (TypeError, ValueError):
            index = 0
        kind = raw_item.get("kind")
        cleaned[key] = {
            "uid": uid[:180],
            "index": max(index, 0),
            "position": _clean_position(raw_item.get("position")),
            "title": str(raw_item.get("title") or "")[:200],
            "kind": kind if kind in {"preview", "library"} else "preview",
        }
        if len(cleaned) >= _MEMORY_LIMIT:
            break
    return cleaned


def _clean_queue(rows: Any) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    if not isinstance(rows, list):
        return cleaned
    for row in rows:
        if not isinstance(row, dict):
            continue
        kind = row.get("kind")
        item = row.get("item")
        if kind not in {"preview", "library"} or not isinstance(item, dict):
            continue
        cleaned.append({"kind": kind, "item": item})
        if len(cleaned) >= _LIST_LIMIT:
            break
    return cleaned
