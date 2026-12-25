"""把标志画成铺满画布的 macOS 图标，避免圆角外露出白底。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import AppKit

ROOT = Path(__file__).resolve().parents[1]
ICONSET = ROOT / "build" / "MusicDock.iconset"
OUTPUT = ROOT / "packaging" / "musicdock.icns"

# 以 256 画布为基准，背景铺满，系统自己切圆角。
BARS = (
    (58, 104, 14, 58),
    (90, 78, 14, 108),
    (122, 58, 14, 148),
    (154, 90, 14, 92),
    (186, 72, 14, 124),
)


def _color(hex_color: str) -> AppKit.NSColor:
    value = hex_color.lstrip("#")
    red = int(value[0:2], 16) / 255
    green = int(value[2:4], 16) / 255
    blue = int(value[4:6], 16) / 255
    return AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(red, green, blue, 1)


def render(size: int, path: Path) -> None:
    scale = size / 256
    bitmap = AppKit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None,
        size,
        size,
        8,
        4,
        True,
        False,
        AppKit.NSCalibratedRGBColorSpace,
        0,
        0,
    )
    bitmap.setSize_((size, size))
    AppKit.NSGraphicsContext.saveGraphicsState()
    context = AppKit.NSGraphicsContext.graphicsContextWithBitmapImageRep_(bitmap)
    AppKit.NSGraphicsContext.setCurrentContext_(context)
    context.setImageInterpolation_(AppKit.NSImageInterpolationHigh)
    background = AppKit.NSGradient.alloc().initWithStartingColor_endingColor_(
        _color("#1a211c"), _color("#0b0e0c")
    )
    background.drawInRect_angle_(((0, 0), (size, size)), 135)
    bar = AppKit.NSGradient.alloc().initWithColors_(
        [_color("#bf7f4b"), _color("#d89a63"), _color("#f0c39a")]
    )
    for x, y, width, height in BARS:
        # AppKit 的 y 轴向上。
        rect = ((x * scale, (256 - y - height) * scale), (width * scale, height * scale))
        radius = (width * scale) / 2
        path_bar = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
            rect, radius, radius
        )
        bar.drawInBezierPath_angle_(path_bar, 90)
    if size >= 32:
        dot = 6 * scale
        AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(
            0x93 / 255, 0xBA / 255, 0xA4 / 255, 1
        ).setFill()
        AppKit.NSBezierPath.bezierPathWithOvalInRect_(
            (((198 - 6) * scale, (256 - 64 - 6) * scale), (dot, dot))
        ).fill()
    AppKit.NSGraphicsContext.restoreGraphicsState()
    png = bitmap.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {})
    path.write_bytes(bytes(png))


def main() -> None:
    if ICONSET.exists():
        shutil.rmtree(ICONSET)
    ICONSET.mkdir(parents=True)
    sizes = {
        "icon_16x16.png": 16,
        "icon_16x16@2x.png": 32,
        "icon_32x32.png": 32,
        "icon_32x32@2x.png": 64,
        "icon_128x128.png": 128,
        "icon_128x128@2x.png": 256,
        "icon_256x256.png": 256,
        "icon_256x256@2x.png": 512,
        "icon_512x512.png": 512,
        "icon_512x512@2x.png": 1024,
    }
    for name, size in sizes.items():
        render(size, ICONSET / name)
    subprocess.run(
        ["iconutil", "-c", "icns", str(ICONSET), "-o", str(OUTPUT)],
        check=True,
    )
    print(OUTPUT)


if __name__ == "__main__":
    main()
