# Linux 与国产系统

统信 UOS、银河麒麟、深度和普通 Linux 使用同一个安装包。

## 安装

按芯片下载：

| 电脑 | 文件 |
| --- | --- |
| Intel / AMD | `MusicDock-<版本>-linux-x86_64.deb` |
| ARM | `MusicDock-<版本>-linux-arm64.deb` |

双击安装包，或在终端执行：

```bash
sudo dpkg -i MusicDock-1.2.5-linux-x86_64.deb
```

安装时输入密码。装好后在应用菜单里打开“音乐坞”。

系统需要自带的 GTK 和 WebKit。缺少时先安装：

```bash
sudo apt install libgtk-3-0 gir1.2-gtk-3.0 gir1.2-webkit2-4.1
```

较旧的系统如果没有 4.1，改用 `gir1.2-webkit2-4.0`。

## 自己打包

需要在对应芯片的 Linux 上执行：

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]" pyinstaller pywebview
.venv/bin/python -m PyInstaller --noconfirm --clean --distpath dist --workpath build/pyinstaller packaging/MusicDock-Linux.spec
./packaging/build_linux_deb.sh
```

## 数据位置

歌曲默认在 `~/Music/MusicDock`。设置和曲库在 `~/.musicdock`，卸载程序不会删除它们。
