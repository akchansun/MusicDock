"""Linux / 国产系统桌面入口：本机启动服务，界面显示在独立窗口里，不打开浏览器。"""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from pathlib import Path

APP_TITLE = "音乐坞"


def _message_box(message: str) -> None:
    print(message, file=sys.stderr)
    for command in (
        ["zenity", "--error", "--title", APP_TITLE, "--text", message, "--width", "420"],
        ["kdialog", "--error", message, "--title", APP_TITLE],
    ):
        try:
            subprocess.run(command, check=False, timeout=60)
            return
        except Exception:
            continue


def _start_server():
    from musicdock.cli import (
        PORT_SCAN_LIMIT,
        READY_POLL_INTERVAL,
        READY_WAIT,
        _base_url,
        _listening,
        _next_free_port,
        _probe_health,
    )
    from musicdock.config import APP_NAME, HOST, PORT

    url = _base_url(HOST, PORT)
    existing = _probe_health(url)
    if existing and str(existing.get("app") or "") == APP_NAME:
        return None, None, url
    port = PORT
    if _listening(HOST, port):
        port = _next_free_port(HOST, port, PORT_SCAN_LIMIT)
        if port is None:
            raise RuntimeError(f"端口 {PORT} 已被占用，后续 {PORT_SCAN_LIMIT} 个端口也不可用。")
        url = _base_url(HOST, port)
    import uvicorn

    server = uvicorn.Server(
        uvicorn.Config(
            "musicdock.api:app",
            host=HOST,
            port=port,
            log_level="warning",
            log_config=None,
        )
    )
    thread = threading.Thread(target=server.run, name="MusicDock-API", daemon=True)
    thread.start()
    deadline = time.monotonic() + READY_WAIT
    while time.monotonic() < deadline:
        if _probe_health(url):
            return server, thread, url
        if not thread.is_alive():
            raise RuntimeError("本地服务线程提前退出，请检查 ~/.musicdock/musicdock.log。")
        time.sleep(READY_POLL_INTERVAL)
    server.should_exit = True
    raise TimeoutError(f"等待本地服务就绪超时：{url}")


class _JsApi:
    """供前端调用的原生能力（文件夹选择等）。"""

    def pick_folder(self):
        import webview

        if not webview.windows:
            return None
        result = webview.windows[0].create_file_dialog(webview.FOLDER_DIALOG)
        if not result:
            return None
        path = result[0] if isinstance(result, (list, tuple)) else result
        return str(path) if path else None


def main() -> int:
    server = server_thread = None
    try:
        from musicdock.config import ensure_dirs

        ensure_dirs()
        server, server_thread, url = _start_server()
        import webview

        webview.create_window(
            APP_TITLE,
            url,
            width=1280,
            height=820,
            min_size=(900, 620),
            background_color="#101411",
            js_api=_JsApi(),
        )
        # Linux 和国产系统使用系统自带的 GTK/WebKit 窗口。
        webview.start(gui="gtk", debug=False, private_mode=False)
        return 0
    except Exception as exc:
        _message_box(f"桌面窗口启动失败：{type(exc).__name__}: {exc}")
        return 1
    finally:
        if server is not None:
            server.should_exit = True
        if server_thread is not None:
            server_thread.join(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
