# macOS 打包与安装

## 产物

Intel 在本机执行：

```bash
./packaging/build_macos.sh
./packaging/build_macos_pkg.sh x86_64
```

M 芯片需要在 Apple Silicon Mac 上执行同样步骤，或使用对应构建环境，再运行：

```bash
./packaging/build_macos_pkg.sh arm64
```

| 文件 | 说明 |
| --- | --- |
| `MusicDock.app` | 可直接用于本机调试的 App Bundle |
| `MusicDock-<版本>-macOS-arm64.pkg` | M 芯片安装包 |
| `MusicDock-<版本>-macOS-x86_64.pkg` | Intel 安装包 |
| `MusicDock-<版本>-macOS-<架构>.zip` | 自动更新使用的压缩包 |

## 安装

1. 按芯片下载对应安装包。
2. 打开安装包，按步骤继续。
3. 安装时输入密码或触控 ID。
4. 安装程序会把音乐坞放到“应用程序”，并完成打开认证。

不要解压压缩包后手动拖进“应用程序”。那样可能带上隐藏文件，系统会提示“已损坏，无法打开”。

## 卸载

```bash
rm -rf /Applications/音乐坞.app
```

用户数据不在 App 里：曲库/设置/日志在 `~/.musicdock`。
