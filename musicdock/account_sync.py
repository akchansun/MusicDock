"""本机保存的账号同步凭证。只用于收藏和歌单，不保存网页登录密码。"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import httpx

from .config import HOME_DIR

CMS_ORIGIN = "https://cp.ak129.cn"
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32,80}$")


def account_path() -> Path:
    return HOME_DIR / "account.json"


def load_account() -> dict[str, Any]:
    path = account_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    token = str(data.get("token") or "")
    if not TOKEN_RE.fullmatch(token):
        return {}
    return {
        "token": token,
        "display_name": str(data.get("display_name") or ""),
        "user_id": int(data.get("user_id") or 0),
    }


def save_account(token: str, display_name: str, user_id: int) -> dict[str, Any]:
    if not TOKEN_RE.fullmatch(token):
        raise ValueError("同步凭证无效")
    payload = {
        "token": token,
        "display_name": display_name[:80],
        "user_id": int(user_id),
    }
    path = account_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return payload


def clear_account() -> None:
    path = account_path()
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


async def cms_account_request(
    method: str,
    path: str,
    token: str,
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    headers = {"X-MusicDock-Token": token, "Accept": "application/json"}
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=False) as client:
        response = await client.request(
            method,
            f"{CMS_ORIGIN}{path}",
            headers=headers,
            json=body,
        )
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    return response.status_code, payload
