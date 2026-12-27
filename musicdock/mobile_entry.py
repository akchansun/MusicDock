"""手机入口：在本机启动音乐坞服务，不连接电脑。"""

from __future__ import annotations

import os
import socket
import threading
import time

_started = False
_port = 8765
_error = ""


def _free_port(start: int) -> int:
    for port in range(start, start + 16):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise RuntimeError("手机上没有可用的本地端口")


def _run(port: int) -> None:
    global _error
    try:
        import uvicorn
        from musicdock.api import create_app

        uvicorn.run(
            create_app(),
            host="127.0.0.1",
            port=port,
            log_level="warning",
            log_config=None,
        )
    except Exception as exc:  # noqa: BLE001 - 启动失败要留给界面显示
        _error = f"{type(exc).__name__}: {exc}"


def start_server(home: str, music: str, web: str, platform: str = "android") -> int:
    """设置手机上的目录并启动本地服务，返回端口。"""
    global _started, _port, _error
    if _started:
        return _port
    kind = (platform or "android").strip().lower()
    os.environ["MUSICDOCK_MOBILE"] = "1"
    os.environ["MUSICDOCK_PLATFORM"] = kind
    if kind == "android":
        os.environ["MUSICDOCK_ANDROID"] = "1"
    elif kind == "ios":
        os.environ["MUSICDOCK_IOS"] = "1"
    elif kind in {"harmony", "ohos", "harmonyos"}:
        os.environ["MUSICDOCK_HARMONY"] = "1"
        os.environ["MUSICDOCK_PLATFORM"] = "harmony"
    os.environ["MUSICDOCK_HOME"] = home
    os.environ["MUSICDOCK_MUSIC_DIR"] = music
    os.environ["MUSICDOCK_WEB_DIR"] = web
    os.environ["MUSICDOCK_HOST"] = "127.0.0.1"
    _error = ""
    _port = _free_port(8765)
    os.environ["MUSICDOCK_PORT"] = str(_port)
    thread = threading.Thread(target=_run, args=(_port,), name="MusicDock-Mobile", daemon=True)
    thread.start()
    _started = True
    return _port


def server_error() -> str:
    return _error


def wait_ready(timeout: float = 40.0) -> bool:
    import urllib.request

    deadline = time.time() + timeout
    url = f"http://127.0.0.1:{_port}/api/health"
    while time.time() < deadline:
        if _error:
            return False
        try:
            with urllib.request.urlopen(url, timeout=1.0) as response:
                if response.status == 200:
                    return True
        except Exception:
            time.sleep(0.2)
    return False
