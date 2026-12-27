"""安卓入口：在手机本机启动音乐坞服务，不连接电脑。"""

from __future__ import annotations

from musicdock.mobile_entry import server_error, start_server as _start_server, wait_ready


def start_server(home: str, music: str, web: str) -> int:
    """设置手机上的目录并启动本地服务，返回端口。"""
    return _start_server(home, music, web, platform="android")


__all__ = ["server_error", "start_server", "wait_ready"]
