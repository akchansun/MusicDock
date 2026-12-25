"""macOS 桌面入口：本机后台启动本地服务，界面显示在应用自己的 Cocoa/WebKit 窗口里，不打开浏览器。

点关闭按钮只把主窗口最小化，程序继续留在程序坞。要退出时，在程序坞图标上右键选择退出。
桌面歌词是单独的置顶窗口。只有已经打开歌词或钉在桌面时，最小化后才继续显示。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

APP_TITLE = "音乐坞"
LYRICS_TITLE = "桌面歌词"
LYRICS_WIDTH = 860
LYRICS_HEIGHT = 56
LYRICS_SIZES = {
    "line": (860, 56),
    "pair": (860, 78),
    "full": (680, 760),
}


def _message_box(message: str) -> None:
    print(message, file=sys.stderr)
    if sys.platform == "darwin":
        safe = message.replace("\\", "\\\\").replace('"', '\\"')
        try:
            subprocess.run(
                ["osascript", "-e",
                 f'display alert "{APP_TITLE}" message "{safe}" as critical'],
                check=False, timeout=60,
            )
        except Exception:
            pass


def _clear_webview_cache() -> None:
    """同一应用标识会沿用旧版页面缓存。启动前清掉，窗口才会加载当前界面。"""
    cache = Path.home() / "Library" / "Caches" / "com.ruic.musicdock" / "WebKit" / "NetworkCache"
    if cache.is_dir():
        shutil.rmtree(cache, ignore_errors=True)


def _start_server():
    from musicdock.cli import (
        PORT_SCAN_LIMIT, READY_WAIT, READY_POLL_INTERVAL,
        _base_url, _listening, _next_free_port, _probe_health,
    )
    from musicdock.config import APP_NAME, HOST, PORT

    url = _base_url(HOST, PORT)
    existing = _probe_health(url)
    if existing and str(existing.get("app") or "") == APP_NAME:
        # 已有 MusicDock 服务在跑：只连上它，退出时不去停它
        return None, None, url
    port = PORT
    if _listening(HOST, port):
        port = _next_free_port(HOST, port, PORT_SCAN_LIMIT)
        if port is None:
            raise RuntimeError(f"端口 {PORT} 已被占用，后续 {PORT_SCAN_LIMIT} 个端口也不可用。")
        url = _base_url(HOST, port)
    import uvicorn

    server = uvicorn.Server(uvicorn.Config(
        "musicdock.api:app", host=HOST, port=port, log_level="warning", log_config=None,
    ))
    thread = threading.Thread(target=server.run, name="MusicDock-API", daemon=True)
    thread.start()
    deadline = time.monotonic() + READY_WAIT
    while time.monotonic() < deadline:
        if _probe_health(url):
            return server, thread, url
        if not thread.is_alive():
            raise RuntimeError("本地服务线程提前退出。")
        time.sleep(READY_POLL_INTERVAL)
    server.should_exit = True
    raise TimeoutError(f"等待本地服务就绪超时：{url}")


class DesktopLyricsController:
    """主窗口和桌面歌词窗口之间的桥。播放进度从主窗口读取，歌词由桌面窗口自己加载。"""

    def __init__(self) -> None:
        self.main = None
        self.lyrics = None
        self.pinned = False
        self.visible = False
        self._placed = False
        self._user_moved = False
        self._main_minimized = False
        self._style = ""
        self._size = LYRICS_SIZES["line"]
        self._shutting_down = False
        self._quitting = False
        self._stop = threading.Event()

    def bind(self, main, lyrics) -> None:
        self.main = main
        self.lyrics = lyrics
        main.events.minimized += self.on_minimized
        main.events.restored += self.on_restored
        main.events.moved += self.on_main_moved
        main.events.resized += self.on_main_moved
        main.events.closing += self.on_main_closing
        main.events.before_show += self.on_main_before_show
        lyrics.events.closing += self.on_lyrics_closing
        lyrics.events.loaded += self.on_lyrics_loaded

    def start_loop(self) -> None:
        threading.Thread(target=self._loop, name="MusicDock-Lyrics", daemon=True).start()

    def on_main_before_show(self) -> None:
        # 窗口即将显示时还在主线程，这时才能改退出处理。后台线程碰 AppKit 会直接崩溃。
        _install_quit_hook(self)

    def on_lyrics_loaded(self) -> None:
        self._prepare_native()

    def on_minimized(self) -> None:
        self._main_minimized = True
        snapshot = self.read_snapshot() or {}
        # 没打开歌词、也没钉在桌面时，最小化不要自己弹出歌词窗口。
        if snapshot.get("has_track") and (snapshot.get("lyrics_open") or self.pinned):
            self.show(pinned=None)

    def on_restored(self) -> None:
        self._main_minimized = False
        snapshot = self.read_snapshot() or {}
        if snapshot.get("lyrics_open") or self.pinned:
            if not self._user_moved:
                self._place_over_main()
            self.push_snapshot()
            return
        if self.visible:
            self.hide(update_pin=False)

    def on_main_moved(self, *_args) -> None:
        if self.visible and not self._user_moved and not self._main_minimized:
            self._place_over_main()

    def on_main_closing(self):
        # 点红色关闭按钮只最小化。真正退出走程序坞右键或 Command-Q。
        _install_quit_hook(self)
        if not self._quitting:
            try:
                if self.main is not None:
                    self.main.minimize()
            except Exception:
                pass
            return False
        self._shutting_down = True
        self._stop.set()
        if self.lyrics is not None:
            try:
                self.lyrics.destroy()
            except Exception:
                pass
        return None

    def on_lyrics_closing(self):
        if self._shutting_down or self._quitting:
            return None
        self.hide(notify_closed=True)
        return False

    def show(self, pinned: bool | None = None) -> bool:
        if pinned is not None:
            self.pinned = bool(pinned)
        self.visible = True
        self._prepare_native()
        snapshot = self.read_snapshot()
        if snapshot:
            self.fit_style(str(snapshot.get("style") or "full"))
        if not self._user_moved and not self._main_minimized:
            self._place_over_main()
        elif not self._placed:
            self._place_default()
        self._show_quietly()
        self._notify_main()
        self.push_snapshot()
        return self.pinned

    def hide(self, update_pin: bool = True, notify_closed: bool = False) -> bool:
        self.visible = False
        if update_pin:
            self.pinned = False
        if self.lyrics is not None:
            try:
                self.lyrics.hide()
            except Exception:
                pass
        self._notify_main()
        if notify_closed and self.main is not None and not self._shutting_down:
            try:
                self.main.run_js(
                    "window.musicdockCloseLyrics && window.musicdockCloseLyrics()"
                )
            except Exception:
                pass
        return self.pinned

    def read_snapshot(self) -> dict | None:
        if self.main is None:
            return None
        try:
            snapshot = self.main.evaluate_js(
                "window.musicdockDesktopSnapshot ? window.musicdockDesktopSnapshot() : null"
            )
        except Exception:
            return None
        return snapshot if isinstance(snapshot, dict) else None

    def push_snapshot(self) -> None:
        if not self.visible or self.lyrics is None:
            return
        snapshot = self.read_snapshot() or {"has_track": False}
        snapshot["pinned"] = bool(self.pinned)
        self.fit_style(str(snapshot.get("style") or "full"))
        payload = json.dumps(snapshot, ensure_ascii=False)
        try:
            self.lyrics.run_js(f"window.renderDesktopLyrics && window.renderDesktopLyrics({payload})")
        except Exception:
            pass

    def fit_style(self, style: str) -> None:
        if style not in LYRICS_SIZES or self.lyrics is None:
            return
        if style == self._style:
            return
        width, height = LYRICS_SIZES[style]
        try:
            self.lyrics.resize(width, height)
            self._style = style
            self._size = (width, height)
            if not self._user_moved and not self._main_minimized:
                self._place_over_main()
        except Exception:
            pass

    def resize_to(self, width, height) -> None:
        if self.lyrics is None:
            return
        try:
            width = max(320, int(width))
            height = max(48, int(height))
        except (TypeError, ValueError):
            return
        if (width, height) == self._size:
            return
        try:
            self.lyrics.resize(width, height)
            self._size = (width, height)
            if not self._user_moved and not self._main_minimized:
                self._place_over_main()
        except Exception:
            pass

    def set_style(self, style: str) -> None:
        if self.main is None or style not in LYRICS_SIZES:
            return
        try:
            self.main.run_js(
                "window.musicdockSetLyricsStyle && window.musicdockSetLyricsStyle("
                + json.dumps(style)
                + ")"
            )
        except Exception:
            pass
        self.fit_style(style)

    def seek(self, when) -> None:
        if self.main is None:
            return
        try:
            stamp = float(when)
        except (TypeError, ValueError):
            return
        try:
            self.main.run_js(
                f"window.musicdockSeekLyrics && window.musicdockSeekLyrics({stamp})"
            )
        except Exception:
            pass

    def nudge(self, dx, dy) -> None:
        if self.lyrics is None:
            return
        try:
            self.lyrics.move(int(self.lyrics.x + float(dx)), int(self.lyrics.y + float(dy)))
            self._placed = True
            self._user_moved = True
        except Exception:
            pass

    def restore_main(self) -> None:
        if self.main is None:
            return
        try:
            self.main.restore()
            self.main.show()
        except Exception:
            pass

    def _loop(self) -> None:
        while not self._stop.wait(0.25):
            if self.visible:
                self.push_snapshot()

    def _notify_main(self) -> None:
        if self.main is None or self._shutting_down:
            return
        flag = "true" if self.pinned else "false"
        try:
            self.main.run_js(
                f"window.musicdockSetDesktopLyricsPinned && window.musicdockSetDesktopLyricsPinned({flag})"
            )
        except Exception:
            pass

    def _prepare_native(self) -> None:
        native = getattr(self.lyrics, "native", None) if self.lyrics is not None else None
        if native is None:
            return

        def _apply() -> None:
            try:
                import AppKit
                native.setLevel_(AppKit.NSStatusWindowLevel)
                native.setCollectionBehavior_(
                    AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
                    | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary
                )
                native.setHidesOnDeactivate_(False)
                native.setOpaque_(False)
                native.setBackgroundColor_(AppKit.NSColor.clearColor())
            except Exception:
                pass

        try:
            from PyObjCTools import AppHelper
            AppHelper.callAfter(_apply)
        except Exception:
            _apply()

    def _show_quietly(self) -> None:
        native = getattr(self.lyrics, "native", None) if self.lyrics is not None else None
        if native is None:
            try:
                self.lyrics.show()
            except Exception:
                pass
            return

        def _show() -> None:
            try:
                native.orderFrontRegardless()
            except Exception:
                pass

        try:
            from PyObjCTools import AppHelper
            AppHelper.callAfter(_show)
        except Exception:
            _show()

    def _place_default(self) -> None:
        if self._placed or self.lyrics is None:
            return
        try:
            import AppKit
            screen = AppKit.NSScreen.mainScreen().frame()
            x = int((screen.size.width - LYRICS_WIDTH) / 2)
            y = int(screen.size.height - self._size[1] - 72)
            self.lyrics.move(max(x, 16), max(y, 48))
            self._placed = True
        except Exception:
            pass

    def _place_over_main(self) -> None:
        if self.main is None or self.lyrics is None:
            return
        try:
            width, height = self._size
            x = int(self.main.x + (self.main.width - width) / 2)
            if self._style == "full":
                y = int(self.main.y + max(36, (self.main.height - height) / 2))
            else:
                y = int(self.main.y + self.main.height - height - 98)
            self.lyrics.move(max(x, 8), max(y, 28))
            self._placed = True
        except Exception:
            pass


class _JsApi:
    """供前端调用的原生能力（文件夹选择、桌面歌词）。"""

    def __init__(self, lyrics: DesktopLyricsController) -> None:
        self._lyrics = lyrics
        self._main = None

    def bind_main(self, window) -> None:
        self._main = window

    def pick_folder(self):
        window = self._main
        if window is None:
            return None
        import webview

        result = window.create_file_dialog(webview.FOLDER_DIALOG)
        if not result:
            return None
        path = result[0] if isinstance(result, (list, tuple)) else result
        return str(path) if path else None

    def desktop_lyrics_set(self, pinned):
        if pinned:
            return self._lyrics.show(pinned=True)
        return self._lyrics.hide()

    def desktop_lyrics_show(self):
        return self._lyrics.show(pinned=None)

    def desktop_lyrics_pin(self, pinned):
        self._lyrics.pinned = bool(pinned)
        self._lyrics._notify_main()
        return bool(self._lyrics.pinned)

    def desktop_lyrics_pinned(self):
        return bool(self._lyrics.pinned)

    def desktop_lyrics_close(self):
        return self._lyrics.hide(notify_closed=True)

    def desktop_lyrics_resize(self, width, height):
        self._lyrics.resize_to(width, height)
        return True

    def desktop_lyrics_nudge(self, dx, dy):
        self._lyrics.nudge(dx, dy)
        return True

    def restore_main(self):
        self._lyrics.restore_main()
        return True

    def desktop_lyrics_style(self, style):
        self._lyrics.set_style(str(style or ""))
        return True

    def desktop_lyrics_fit(self, style):
        self._lyrics.fit_style(str(style or ""))
        return True

    def desktop_lyrics_seek(self, when):
        self._lyrics.seek(when)
        return True


def _install_quit_hook(controller: DesktopLyricsController) -> None:
    """程序坞右键退出和 Command-Q 会先走到这里，再允许关闭窗口。只能在主线程调用。"""

    if getattr(controller, "_quit_hooked", False):
        return
    try:
        import AppKit

        delegate = AppKit.NSApplication.sharedApplication().delegate()
        if delegate is None:
            return
        # 必须改类方法。只给实例赋值时，Cocoa 仍会调用原来的退出处理。
        cls = delegate.__class__
        original = cls.applicationShouldTerminate_

        def applicationShouldTerminate_(self, app):
            controller._quitting = True
            return original(self, app)

        cls.applicationShouldTerminate_ = applicationShouldTerminate_
        controller._quit_hook_impl = applicationShouldTerminate_
        controller._quit_hooked = True
    except Exception:
        pass


def main() -> int:
    server = server_thread = None
    try:
        from musicdock.config import ensure_dirs
        ensure_dirs()
        _clear_webview_cache()
        server, server_thread, url = _start_server()
        import webview

        controller = DesktopLyricsController()
        api = _JsApi(controller)
        main_window = webview.create_window(
            APP_TITLE, url, width=1280, height=820, min_size=(900, 620),
            background_color="#101411",
            js_api=api,
        )
        lyrics_window = webview.create_window(
            LYRICS_TITLE,
            url.rstrip("/") + "/static/desktop-lyrics.html",
            width=LYRICS_WIDTH,
            height=LYRICS_HEIGHT,
            min_size=(320, 48),
            background_color="#101411",
            js_api=api,
            hidden=True,
            frameless=True,
            easy_drag=False,
            on_top=True,
            resizable=False,
            focus=False,
            transparent=True,
        )
        api.bind_main(main_window)
        controller.bind(main_window, lyrics_window)
        controller.start_loop()
        # macOS 默认使用 Cocoa/WebKit；不要指定 edgechromium
        # 默认隐私模式会在每次启动时清掉本地记录，外观、音量和音源选择都会丢。
        webview.start(gui="cocoa" if sys.platform == "darwin" else None, debug=False, private_mode=False)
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
