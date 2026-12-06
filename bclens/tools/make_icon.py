"""生成程序图标（纯 PIL，输出多尺寸 .ico）。

设计：深色圆角底 + 三根情绪柱（绿/灰/红）+ 对话气泡尖角，
一眼能看出是「评论区情绪统计」。
"""
from __future__ import annotations

import pathlib
import sys

from PIL import Image, ImageDraw

OUT = pathlib.Path(__file__).resolve().parent.parent / "packaging" / "icon.ico"
S = 512
BG = (30, 31, 34, 255)
POS = (46, 158, 91, 255)
NEU = (138, 143, 152, 255)
NEG = (217, 83, 79, 255)
ACCENT = (139, 92, 246, 255)


def rounded(draw, box, radius, fill):
    draw.rounded_rectangle(box, radius=radius, fill=fill)


def build() -> Image.Image:
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    # 圆角底板
    rounded(d, (24, 24, S - 24, S - 24), 96, BG)

    # 三根情绪柱：正 / 中 / 负
    base_y = S - 132
    bars = [(POS, 0.68), (NEU, 0.42), (NEG, 0.86)]
    bar_w = 72
    gap = 26
    total = len(bars) * bar_w + (len(bars) - 1) * gap
    x = (S - total) // 2
    for color, ratio in bars:
        h = int((base_y - 150) * ratio)
        rounded(d, (x, base_y - h, x + bar_w, base_y), 26, color)
        x += bar_w + gap

    # 基线
    rounded(d, (118, base_y + 12, S - 118, base_y + 30), 9, (70, 72, 78, 255))

    # 对话气泡尖角（底部小三角，点出「评论」语义）
    d.polygon([(S // 2 - 40, base_y + 44), (S // 2 + 40, base_y + 44),
               (S // 2 - 6, base_y + 104)], fill=ACCENT)

    return img


def main() -> int:
    img = build()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)]
    img.save(OUT, format="ICO", sizes=sizes)
    print("图标已生成:", OUT, "%.1f KB" % (OUT.stat().st_size / 1024))
    png = OUT.with_suffix(".png")
    img.resize((256, 256), Image.LANCZOS).save(png)
    print("预览图:", png)
    return 0


if __name__ == "__main__":
    sys.exit(main())
