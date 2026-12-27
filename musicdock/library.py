"""本地曲库：下载记录与设置，SQLite 持久化。"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import DB_PATH, MUSIC_DIR

_SCHEMA = """
CREATE TABLE IF NOT EXISTS downloads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL,
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    title TEXT NOT NULL,
    artists TEXT NOT NULL,
    album TEXT,
    quality TEXT,
    ext TEXT,
    path TEXT NOT NULL UNIQUE,
    size INTEGER DEFAULT 0,
    duration INTEGER DEFAULT 0,
    cover_url TEXT,
    provider TEXT,
    lyrics INTEGER DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_downloads_created ON downloads(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_downloads_uid ON downloads(uid);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS playlists (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS playlist_tracks (
    playlist_id TEXT NOT NULL,
    uid TEXT NOT NULL,
    position INTEGER NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (playlist_id, uid)
);
CREATE INDEX IF NOT EXISTS idx_playlist_tracks_order
    ON playlist_tracks(playlist_id, position);
"""

_DEFAULT_SETTINGS = {
    "save_dir": str(MUSIC_DIR),
    "concurrency": "2",
    "mirror_enabled": "1",
    "quality_pref": "lossless",
    "filename_format": "artist_title",
    "listen_download": "0",
}

PLAYLIST_LIMIT = 30
PLAYLIST_TRACK_LIMIT = 200
PLAYLIST_NAME_LIMIT = 20


class Library:
    def __init__(self, db_path: Path | str = DB_PATH) -> None:
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.init()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def init(self) -> None:
        with self._connect() as conn:
            conn.executescript(_SCHEMA)
            for key, value in _DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)",
                    (key, value),
                )
            conn.commit()

    def add(
        self,
        *,
        uid: str,
        source: str,
        source_id: str,
        title: str,
        artists: list[str],
        album: str,
        quality: str,
        ext: str,
        path: Path,
        size: int,
        duration: int,
        cover_url: str,
        provider: str,
        lyrics: bool,
    ) -> dict[str, Any]:
        created_at = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO downloads
                (uid, source, source_id, title, artists, album, quality, ext,
                 path, size, duration, cover_url, provider, lyrics, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    uid,
                    source,
                    source_id,
                    title,
                    json.dumps(artists, ensure_ascii=False),
                    album,
                    quality,
                    ext,
                    str(path),
                    int(size),
                    int(duration),
                    cover_url,
                    provider,
                    1 if lyrics else 0,
                    created_at,
                ),
            )
            conn.commit()
            item_id = int(cursor.lastrowid)
        return self.get(item_id) or {}

    def get(self, item_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM downloads WHERE id = ?", (item_id,)).fetchone()
        return self._row(row)

    def list(self, limit: int = 200, query: str = "") -> list[dict[str, Any]]:
        sql = "SELECT * FROM downloads"
        params: list[Any] = []
        if query:
            sql += " WHERE title LIKE ? OR artists LIKE ? OR album LIKE ?"
            like = f"%{query}%"
            params.extend([like, like, like])
        sql += " ORDER BY datetime(created_at) DESC, id DESC LIMIT ?"
        params.append(max(1, min(limit, 20000)))
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row(row) for row in rows if row]

    def delete(self, item_id: int) -> dict[str, Any] | None:
        item = self.get(item_id)
        if not item:
            return None
        with self._connect() as conn:
            conn.execute("DELETE FROM downloads WHERE id = ?", (item_id,))
            conn.commit()
        return item

    def present_uids(self, uids) -> set[str]:
        """曲库里文件还在的 uid。文件已被删掉的记录不算，允许重新下载。"""
        unique = list(dict.fromkeys(str(uid) for uid in uids if uid))
        found: set[str] = set()
        if not unique:
            return found
        with self._connect() as conn:
            for start in range(0, len(unique), 400):
                chunk = unique[start : start + 400]
                placeholders = ",".join("?" * len(chunk))
                rows = conn.execute(
                    f"SELECT uid, path FROM downloads WHERE uid IN ({placeholders})",
                    chunk,
                ).fetchall()
                for row in rows:
                    if row["uid"] in found:
                        continue
                    if Path(row["path"]).is_file():
                        found.add(row["uid"])
        return found

    def stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS count, COALESCE(SUM(size), 0) AS size FROM downloads"
            ).fetchone()
        return {"count": int(row["count"]), "size": int(row["size"])}

    def settings(self) -> dict[str, str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        values = dict(_DEFAULT_SETTINGS)
        values.update({row["key"]: row["value"] for row in rows})
        return values

    def list_playlists(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT p.id, p.name, p.created_at, p.updated_at,
                       COUNT(t.uid) AS track_count
                FROM playlists p
                LEFT JOIN playlist_tracks t ON t.playlist_id = p.id
                GROUP BY p.id
                ORDER BY datetime(p.updated_at) DESC, p.name
                """
            ).fetchall()
        return [
            {
                "id": row["id"],
                "name": row["name"],
                "track_count": int(row["track_count"] or 0),
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
            for row in rows
        ]

    def get_playlist(self, playlist_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, name, created_at, updated_at FROM playlists WHERE id = ?",
                (playlist_id,),
            ).fetchone()
            if not row:
                return None
            tracks = conn.execute(
                """
                SELECT payload FROM playlist_tracks
                WHERE playlist_id = ?
                ORDER BY position ASC, uid ASC
                """,
                (playlist_id,),
            ).fetchall()
        items = []
        for track in tracks:
            try:
                payload = json.loads(track["payload"] or "{}")
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict) and payload.get("uid"):
                items.append(payload)
        return {
            "id": row["id"],
            "name": row["name"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "track_count": len(items),
            "tracks": items,
        }

    def create_playlist(self, name: str) -> dict[str, Any]:
        clean = _clean_playlist_name(name)
        now = datetime.now().isoformat(timespec="seconds")
        playlist_id = f"p{datetime.now().strftime('%Y%m%d%H%M%S')}{os_urandom_hex()}"
        with self._connect() as conn:
            count = conn.execute("SELECT COUNT(*) AS n FROM playlists").fetchone()["n"]
            if int(count) >= PLAYLIST_LIMIT:
                raise ValueError(f"最多创建 {PLAYLIST_LIMIT} 个歌单")
            if _playlist_name_taken(conn, clean):
                raise ValueError("已经有同名歌单")
            conn.execute(
                "INSERT INTO playlists(id, name, created_at, updated_at) VALUES(?, ?, ?, ?)",
                (playlist_id, clean, now, now),
            )
            conn.commit()
        return self.get_playlist(playlist_id) or {}

    def rename_playlist(self, playlist_id: str, name: str) -> dict[str, Any] | None:
        clean = _clean_playlist_name(name)
        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            row = conn.execute("SELECT id FROM playlists WHERE id = ?", (playlist_id,)).fetchone()
            if not row:
                return None
            if _playlist_name_taken(conn, clean, exclude=playlist_id):
                raise ValueError("已经有同名歌单")
            conn.execute(
                "UPDATE playlists SET name = ?, updated_at = ? WHERE id = ?",
                (clean, now, playlist_id),
            )
            conn.commit()
        return self.get_playlist(playlist_id)

    def delete_playlist(self, playlist_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute("SELECT id FROM playlists WHERE id = ?", (playlist_id,)).fetchone()
            if not row:
                return False
            conn.execute("DELETE FROM playlist_tracks WHERE playlist_id = ?", (playlist_id,))
            conn.execute("DELETE FROM playlists WHERE id = ?", (playlist_id,))
            conn.commit()
        return True

    def add_playlist_tracks(self, playlist_id: str, tracks: list[dict[str, Any]]) -> dict[str, Any] | None:
        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            row = conn.execute("SELECT id FROM playlists WHERE id = ?", (playlist_id,)).fetchone()
            if not row:
                return None
            existing = {
                item["uid"]
                for item in conn.execute(
                    "SELECT uid FROM playlist_tracks WHERE playlist_id = ?",
                    (playlist_id,),
                ).fetchall()
            }
            position = conn.execute(
                "SELECT COALESCE(MAX(position), 0) AS n FROM playlist_tracks WHERE playlist_id = ?",
                (playlist_id,),
            ).fetchone()["n"]
            added = 0
            skipped = 0
            for raw in tracks:
                item = normalize_playlist_track(raw)
                if not item:
                    continue
                if item["uid"] in existing:
                    skipped += 1
                    continue
                if len(existing) >= PLAYLIST_TRACK_LIMIT:
                    raise ValueError(f"每个歌单最多 {PLAYLIST_TRACK_LIMIT} 首")
                position = int(position) + 1
                conn.execute(
                    """
                    INSERT INTO playlist_tracks(playlist_id, uid, position, payload)
                    VALUES(?, ?, ?, ?)
                    """,
                    (playlist_id, item["uid"], position, json.dumps(item, ensure_ascii=False)),
                )
                existing.add(item["uid"])
                added += 1
            conn.execute(
                "UPDATE playlists SET updated_at = ? WHERE id = ?",
                (now, playlist_id),
            )
            conn.commit()
        playlist = self.get_playlist(playlist_id) or {}
        playlist["added"] = added
        playlist["skipped"] = skipped
        return playlist

    def remove_playlist_track(self, playlist_id: str, uid: str) -> dict[str, Any] | None:
        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            row = conn.execute("SELECT id FROM playlists WHERE id = ?", (playlist_id,)).fetchone()
            if not row:
                return None
            conn.execute(
                "DELETE FROM playlist_tracks WHERE playlist_id = ? AND uid = ?",
                (playlist_id, uid),
            )
            conn.execute(
                "UPDATE playlists SET updated_at = ? WHERE id = ?",
                (now, playlist_id),
            )
            conn.commit()
        return self.get_playlist(playlist_id)

    def save_settings(self, updates: dict[str, str]) -> dict[str, str]:
        allowed = set(_DEFAULT_SETTINGS)
        with self._connect() as conn:
            for key, value in updates.items():
                if key not in allowed:
                    continue
                conn.execute(
                    "INSERT INTO settings(key, value) VALUES(?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, str(value)),
                )
            conn.commit()
        return self.settings()

    @staticmethod
    def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        item = dict(row)
        try:
            item["artists"] = json.loads(item.get("artists") or "[]")
        except json.JSONDecodeError:
            item["artists"] = [item.get("artists") or "未知艺术家"]
        item["artist_text"] = " / ".join(item["artists"])
        item["lyrics"] = bool(item.get("lyrics"))
        item["exists"] = Path(item["path"]).exists() if item.get("path") else False
        return item


def os_urandom_hex() -> str:
    import secrets

    return secrets.token_hex(3)


def _clean_playlist_name(name: str) -> str:
    text = " ".join(str(name or "").split())
    if not text:
        raise ValueError("请填写歌单名称")
    if len(text) > PLAYLIST_NAME_LIMIT:
        raise ValueError(f"歌单名称最多 {PLAYLIST_NAME_LIMIT} 个字")
    return text


def _playlist_name_taken(conn: sqlite3.Connection, name: str, exclude: str = "") -> bool:
    row = conn.execute(
        "SELECT id FROM playlists WHERE name = ? AND id != ?",
        (name, exclude),
    ).fetchone()
    return row is not None


def normalize_playlist_track(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    source = str(item.get("source") or "").strip()[:40]
    source_id = str(item.get("source_id") or "").strip()[:80]
    uid = str(item.get("uid") or "").strip()[:140]
    if not uid and source and source_id:
        uid = f"{source}:{source_id}"
    title = str(item.get("title") or "").strip()[:180]
    if not uid or not title:
        return None
    artists = []
    raw_artists = item.get("artists")
    if isinstance(raw_artists, list):
        for artist in raw_artists[:8]:
            name = str(artist or "").strip()[:80]
            if name:
                artists.append(name)
    artist_text = str(item.get("artist_text") or "").strip()[:180]
    if not artist_text and artists:
        artist_text = " / ".join(artists)
    cover = str(item.get("cover_url") or "").strip()[:500]
    if cover and not cover.startswith(("http://", "https://")):
        cover = ""
    qualities = []
    raw_qualities = item.get("qualities")
    if isinstance(raw_qualities, list):
        for quality in raw_qualities[:8]:
            label = str(quality or "").strip()[:20]
            if label:
                qualities.append(label)
    return {
        "uid": uid,
        "source": source,
        "source_id": source_id,
        "title": title,
        "artists": artists,
        "artist_text": artist_text or "未知歌手",
        "album": str(item.get("album") or "").strip()[:180],
        "duration": max(0, int(item.get("duration") or 0)),
        "cover_url": cover,
        "qualities": qualities,
        "max_quality": str(item.get("max_quality") or "").strip()[:20],
        "max_quality_label": str(item.get("max_quality_label") or "").strip()[:20],
    }
