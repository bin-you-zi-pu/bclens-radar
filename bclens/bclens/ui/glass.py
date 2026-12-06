"""终末地风格（工业编辑风）界面的绘制与窗口外壳。

设计依据
--------
取自两份公开规范，互补使用：

* ``dsh-theme-endfield`` 的 design-language：**纸与墨是主体，强调色是信号**；
  亮色纸底 ``#e8e8e2`` 而非纯白，墨色 ``#101110`` 而非纯黑；**全直角**；
  数字等宽（tnum）。
* ``ark-ui-skill`` 的 Endfield 家族：**直角瓷砖、长引导线、切角楔块、
  超大段号**；信号黄 ``#fffa00`` 只做信号，绿色只表示「已验证/在线」。

三条落地原则
------------
1. **强调色不铺面积**。黄只出现在按钮、选中态、焦点——其余全靠纸墨层次。
2. **圆角归零**。只有形状本身是圆的（状态点、环形图）才保留圆形。
3. **层次靠线不靠影**。去掉投影，用 1px 细线（``#d8d9d5``）与重线
   （``#b6b8b3``）划分区域——这是「工程图纸」与「柔和产品」的分界。

为什么中文用 Noto Sans SC
--------------------------
终末地的拉丁字体是 condensed 技术无衬线，Bahnschrift 的可变轴正好覆盖；
中文配 Noto Sans SC 的可变字重（Medium 档），与 Bahnschrift 的窄字面
观感更接近。HarmonyOS 的字面偏宽圆，和这套几何不搭。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

# ------------------------------------------------------------------ 设计基准
DESIGN_W, DESIGN_H = 1000, 700

# ------------------------------------------------------------------ 纸墨色板
C = {
    # 纸 / 墨 / 线
    "bg_top": (236, 236, 229),      # 纸底（顶部更亮，形成受光）
    "bg_bot": (222, 222, 214),
    "card": (242, 242, 236),        # #f2f2ec 面板
    "sunken": (220, 221, 214),      # #dcddd6 沉底块
    "line": (216, 217, 213),        # #d8d9d5 细线
    "line2": (182, 184, 179),       # #b6b8b3 重线
    "ink": (16, 17, 16),            # #101110 正文
    "ink2": (74, 76, 72),           # #4a4c48 次要
    "ink3": (140, 142, 137),
    # 信号色
    "accent": (255, 245, 0),        # #fff500 谷地黄
    "accent_deep": (232, 224, 0),   # #e8e000
    "accent_text": (107, 93, 0),    # #6b5d00 黄在纸上的可读版本
    # 语义
    "green": (47, 158, 68),         # #2f9e44 成功
    "red": (255, 59, 48),           # #ff3b30 错误
    "amber": (217, 130, 43),        # #d9822b 警告
    "violet": (122, 92, 160),
    "track": (200, 202, 196),
}

HEX = {k: "#%02x%02x%02x" % v for k, v in C.items() if isinstance(v, tuple)}

FONT_DISPLAY = "C:/Windows/Fonts/bahnschrift.ttf"
FONT_CJK = "C:/Windows/Fonts/HarmonyOS_Sans_SC_Regular.ttf"
FONT_CJK_M = "C:/Windows/Fonts/HarmonyOS_Sans_SC_Medium.ttf"
FONT_CJK_B = "C:/Windows/Fonts/HarmonyOS_Sans_SC_Bold.ttf"
_FALLBACK = "C:/Windows/Fonts/msyh.ttc"

TK_FONT_FAMILY = "Microsoft YaHei UI"
TK_FONT_MONO = "Consolas"


def system_scale() -> float:
    """系统 DPI 缩放比（96 DPI 记 1.0）。"""
    try:
        return max(1.0, ctypes.windll.user32.GetDpiForSystem() / 96.0)
    except Exception:
        try:
            dc = ctypes.windll.user32.GetDC(0)
            dpi = ctypes.windll.gdi32.GetDeviceCaps(dc, 88)
            ctypes.windll.user32.ReleaseDC(0, dc)
            return max(1.0, (dpi or 96) / 96.0)
        except Exception:
            return 1.0


# ------------------------------------------------------------------ 字体
def _variation(font: ImageFont.FreeTypeFont, want: str) -> ImageFont.FreeTypeFont:
    """按关键字挑可变字体的命名实例（不同 Pillow 版本名字顺序会变）。"""
    try:
        names = [n.decode() if isinstance(n, bytes) else n
                 for n in font.get_variation_names()]
    except Exception:
        return font
    want_l = want.lower()
    for n in names:
        if n.lower() == want_l:
            try:
                font.set_variation_by_name(n)
            except Exception:
                pass
            return font
    for n in names:
        if want_l in n.lower():
            try:
                font.set_variation_by_name(n)
            except Exception:
                pass
            return font
    return font


def _font(size: float, kind: str = "ui") -> ImageFont.FreeTypeFont:
    """kind: display（段号）· num（数字）· mono（英文小标签）· ui/ui_m/ui_b（中文）。

    中文一律用 **HarmonyOS Sans SC**——终末地的界面大量采用鸿蒙这类几何无衬线，
    Noto 的字面更宽更圆，和 Bahnschrift 的窄拉丁放在一起会显得「不是一套」。
    拉丁仍用 Bahnschrift 的可变轴（Condensed / SemiBold）拿工程感。
    """
    px = max(1, int(round(size)))
    try:
        if kind == "display":
            return _variation(ImageFont.truetype(FONT_DISPLAY, px), "SemiBold Condensed")
        if kind == "num":
            return _variation(ImageFont.truetype(FONT_DISPLAY, px), "SemiBold")
        if kind == "mono":
            return _variation(ImageFont.truetype(FONT_DISPLAY, px), "Regular")
        path = {"ui_m": FONT_CJK_M, "ui_b": FONT_CJK_B}.get(kind, FONT_CJK)
        return ImageFont.truetype(path, px)
    except OSError:
        return ImageFont.truetype(_FALLBACK, px)


# ------------------------------------------------------------------ 几何
def _chamfer(d: ImageDraw.ImageDraw, box: Sequence[float], cut: float,
             fill=None, outline=None, width: int = 1) -> None:
    """右上角切角的矩形——终末地的「clipped wedge」。

    切角比圆角更「工程图纸」，而且缺口统一朝右上，读起来像一叠编号任务卡。
    """
    x1, y1, x2, y2 = box
    c = min(cut, (x2 - x1) / 3, (y2 - y1) / 3)
    pts = [(x1, y1), (x2 - c, y1), (x2, y1 + c), (x2, y2), (x1, y2)]
    if fill:
        d.polygon(pts, fill=fill)
    if outline:
        d.line(pts + [pts[0]], fill=outline, width=width)


class Renderer:
    """把界面状态画成一张 RGBA 位图。scale = 物理像素 / 逻辑像素。"""

    def __init__(self, scale: float = 1.0) -> None:
        self.S = max(0.5, float(scale))
        self.W = int(round(DESIGN_W * self.S))
        self.H = int(round(DESIGN_H * self.S))

    # -- 坐标与字号 -----------------------------------------------------
    def q(self, v: float) -> int:
        return int(round(v * self.S))

    def q4(self, box: Sequence[float]) -> List[int]:
        return [self.q(v) for v in box]

    def f(self, size: float, kind: str = "ui") -> ImageFont.FreeTypeFont:
        return _font(size * self.S, kind)

    # -- 图元 -----------------------------------------------------------
    @staticmethod
    def over(img: Image.Image, fn) -> Image.Image:
        lay = Image.new("RGBA", img.size, (0, 0, 0, 0))
        fn(ImageDraw.Draw(lay))
        return Image.alpha_composite(img, lay)

    def panel(self, img, box: Sequence[float], fill=None, cut: float = 12,
              border: bool = True, grad: bool = True,
              lift: float = 0.0) -> Image.Image:
        """切角面板：默认带一层极淡的垂直渐变（上亮下暗 = 受光面）。

        纯色面板在纸底上会显得「平」，加 2.6% 的亮度梯度就有材质感，
        而且不至于抢戏——终末地的面板都是低反差、靠线定边界的。
        """
        x, y, w, h = box
        X, Y, W_, H_ = self.q(x), self.q(y), self.q(w), self.q(h)
        c = self.q(cut)
        col = np.array(fill or C["card"], dtype=np.float32)

        # 投影：lift 越大，偏移与模糊越大。暖黑色而非纯黑，
        # 与纸底的暖灰同色相，才不会有「贴了一张灰色贴纸」的脏感。
        if lift > 0:
            sh = Image.new("RGBA", img.size, (0, 0, 0, 0))
            ox, oy = self.q(1.7 * lift), self.q(2.8 * lift)
            _chamfer(ImageDraw.Draw(sh),
                     [X + ox, Y + oy, X + W_ - 1 + ox, Y + H_ - 1 + oy], c,
                     fill=(52, 48, 26, min(56, int(17 * lift))))
            img = Image.alpha_composite(
                img, sh.filter(ImageFilter.GaussianBlur(max(1, self.q(2.6 * lift)))))

        mask = Image.new("L", (max(W_, 1), max(H_, 1)), 0)
        _chamfer(ImageDraw.Draw(mask), [0, 0, max(W_, 1) - 1, max(H_, 1) - 1],
                 c, fill=255)

        layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        if grad and H_ > 3:
            t = np.linspace(1.018, 0.982, H_, dtype=np.float32)[:, None, None]
            arr = np.empty((H_, W_, 3), dtype=np.uint8)
            arr[:] = np.clip(col[None, None, :] * t, 0, 255).astype(np.uint8)
            grad_img = Image.fromarray(arr, "RGB").convert("RGBA")
        else:
            grad_img = Image.new("RGBA", (max(W_, 1), max(H_, 1)),
                                 tuple(int(v) for v in col) + (255,))
        layer.paste(grad_img, (X, Y), mask)

        if border:
            bd = Image.new("RGBA", img.size, (0, 0, 0, 0))
            _chamfer(ImageDraw.Draw(bd), [X, Y, X + W_ - 1, Y + H_ - 1], c,
                     outline=C["line"] + (255,), width=max(1, self.q(1)))
            layer = Image.alpha_composite(layer, bd)
        return Image.alpha_composite(img, layer)

    def section(self, img, y: float, num: str, en: str, zh: str,
                x1: float = 20, x2: Optional[float] = None) -> Image.Image:
        """段号 + 英文标签 + 中文 + 长引导线。终末地版式的骨架。

        ``x1/x2`` 限定这条引导线的范围——左右并排两个区块时各画各的，
        否则两条线会在同一行叠成一团（早期版本就是这样把 03/04 糊在一起的）。
        """
        x2 = DESIGN_W - 20 if x2 is None else x2
        d = ImageDraw.Draw(img)
        d.text((self.q(x1), self.q(y)), num, font=self.f(30, "display"),
               fill=C["line2"] + (255,))
        tx = x1 + 44
        d.text((self.q(tx), self.q(y + 9)), en, font=self.f(10, "mono"),
               fill=C["ink3"] + (255,))
        en_w = d.textlength(en, font=self.f(10, "mono")) / self.S
        d.text((self.q(tx + en_w + 8), self.q(y + 8)), zh, font=self.f(11),
               fill=C["ink2"] + (255,))
        zh_w = d.textlength(zh, font=self.f(11)) / self.S
        lx = tx + en_w + 8 + zh_w + 10
        if lx < x2 - 20:
            # 双线：主线 + 其上 2px 的短饰线，让分隔不再是单薄一根
            d.line([(self.q(lx), self.q(y + 15)), (self.q(x2), self.q(y + 15))],
                   fill=C["line"] + (255,), width=max(1, self.q(1)))
            d.line([(self.q(lx + 6), self.q(y + 11)),
                    (self.q(min(lx + 46, x2)), self.q(y + 11))],
                   fill=C["line2"] + (110,), width=max(1, self.q(1)))
        return img

    def contours(self, img, center, base_r, count: int = 6) -> Image.Image:
        """表盘中心的等高线（终末地表盘中间是地形图）。

        用三重正弦扰动出闭合的不规则曲线，层层向内收，透明度极低
        （alpha 60/255 = 24%）。它不承载任何数据，作用是让表盘中心
        那块空白「有东西」，这是整套界面里最像终末地的一笔。
        """
        cx, cy = self.q(center[0]), self.q(center[1])
        lay = Image.new("RGBA", img.size, (0, 0, 0, 0))
        d = ImageDraw.Draw(lay)
        for k in range(count):
            r0 = self.q(base_r * (0.20 + k * 0.115))
            pts = []
            for deg in range(0, 361, 5):
                t = math.radians(deg)
                wob = (math.sin(t * 2.4 + k * 0.9) * 0.085 +
                       math.sin(t * 4.1 - k * 1.4) * 0.048 +
                       math.sin(t * 6.7 + k * 0.3) * 0.026)
                rr = r0 * (1 + wob)
                pts.append((cx + rr * math.cos(t), cy + rr * math.sin(t)))
            d.line(pts, fill=C["line2"] + (92,),
                   width=max(1, self.q(1)))
        return Image.alpha_composite(img, lay)

    # -- 表盘式环形图 ---------------------------------------------------
    def donut(self, img, center, radius, ring, segments,
              track=None, gap=3.2, ss=4, ticks=True) -> Image.Image:
        """终末地表盘：黄/黑/灰三色 + 圆头端点 + 外圈刻度。

        三个要点：

        * **三色是信号语言**——黄＝正面、墨黑＝负面、灰＝中性。不用红绿：
          红绿在纸墨体系里属于「另一个色系」，会把视线从信号黄上拽走。
        * **平口 + 3.2° 间隙**：试过在两端补圆头，但情绪分布里正面/负面
          通常只占 10%~15%（48°/37°），两个圆头会互相叠成一串珠子。
          段间留白反而更干净，也更像仪表盘上的扇区。
        * **外圈刻度**：每 6° 一短、每 30° 一长，这是「表盘感」的主要来源，
          也是终末地界面里最好认的符号。

        全部在 ``ss`` 倍画布上完成再 LANCZOS 缩回——PIL 的 arc 不做抗锯齿。
        """
        cx, cy = self.q(center[0]), self.q(center[1])
        radius, ring = self.q(radius), self.q(ring)
        tick_len = self.q(7)
        tick_gap = self.q(5)
        pad = ring + tick_len + tick_gap + self.q(8)
        size = int(2 * (radius + pad))
        x0, y0 = int(cx - radius - pad), int(cy - radius - pad)

        S = ss
        big = Image.new("RGBA", (size * S, size * S), (0, 0, 0, 0))
        bc = (radius + pad) * S
        r = radius * S
        box = [bc - r, bc - r, bc + r, bc + r]
        ImageDraw.Draw(big).arc(box, 0, 360, fill=(track or C["track"]) + (255,),
                                width=int(ring * S))
        for start, end, col in segments:
            s, e = start + gap / 2, end - gap / 2
            if e <= s:
                continue
            m = Image.new("L", big.size, 0)
            ImageDraw.Draw(m).arc(box, start=s, end=e, fill=255, width=int(ring * S))
            seg = Image.new("RGBA", big.size, (0, 0, 0, 0))
            seg.paste(Image.new("RGBA", big.size, col + (255,)), (0, 0), m)
            big = Image.alpha_composite(big, seg)

        if ticks:
            ct = Image.new("RGBA", big.size, (0, 0, 0, 0))
            dt = ImageDraw.Draw(ct)
            rt = (radius + tick_gap) * S
            for i in range(60):
                ang = math.radians(i * 6 - 90)
                major = (i % 5 == 0)
                ln = tick_len * S * (1.0 if major else 0.55)
                x1 = bc + rt * math.cos(ang)
                y1 = bc + rt * math.sin(ang)
                x2 = bc + (rt + ln) * math.cos(ang)
                y2 = bc + (rt + ln) * math.sin(ang)
                dt.line([(x1, y1), (x2, y2)],
                        fill=(C["line2"] if major else C["line"]) + (255,),
                        width=max(1, int(S * (1.4 if major else 1.0))))
            big = Image.alpha_composite(big, ct)

        small = big.resize((size, size), Image.LANCZOS)
        region = img.crop((x0, y0, x0 + size, y0 + size))
        img.paste(Image.alpha_composite(region, small), (x0, y0))
        return img

    # -- 背景 -----------------------------------------------------------
    def _backdrop(self) -> Image.Image:
        """纸底：极淡纵向渐变 + 极弱网格，模拟工程图纸。"""
        w, h = self.W, self.H
        base = np.zeros((h, w, 3), dtype=np.float32)
        top = np.array(C["bg_top"], np.float32)
        bot = np.array(C["bg_bot"], np.float32)
        t = np.linspace(0, 1, h).astype(np.float32)[:, None, None]
        base[:] = top[None, None, :] * (1 - t) + bot[None, None, :] * t
        img = Image.fromarray(base.astype(np.uint8), "RGB").convert("RGBA")

        # 两团极淡的径向光：左上暖、右下冷。alpha 只有 6~9，
        # 肉眼几乎看不出「有光」，但纸面因此不再是一块死平的颜色。
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        for cx_, cy_, rad, col_, strength in (
                (w * 0.16, h * 0.02, w * 0.70, (255, 250, 205), 0.150),
                (w * 0.98, h * 0.98, w * 0.60, (198, 208, 220), 0.100)):
            dd = np.sqrt((xx - cx_) ** 2 + (yy - cy_) ** 2) / max(rad, 1)
            a = (np.clip(1 - dd, 0, 1) ** 2.1 * strength * 255).astype(np.uint8)
            halo = np.zeros((h, w, 4), dtype=np.uint8)
            halo[..., 0], halo[..., 1], halo[..., 2] = col_
            halo[..., 3] = a
            img = Image.alpha_composite(img, Image.fromarray(halo, "RGBA"))

        grid = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        gd = ImageDraw.Draw(grid)
        step = max(8, self.q(48))
        for x in range(0, w, step):
            gd.line([(x, 0), (x, h)], fill=C["line"] + (52,), width=1)
        for y in range(0, h, step):
            gd.line([(0, y), (w, y)], fill=C["line"] + (52,), width=1)
        return Image.alpha_composite(img, grid)

    # -- 主绘制 ---------------------------------------------------------
    def render(self, state: Dict[str, Any]) -> Image.Image:
        W, H = self.W, self.H
        img = self._backdrop()
        d = ImageDraw.Draw(img)
        q, f, q4 = self.q, self.f, self.q4

        ov = state.get("overview") or {}
        total = int(ov.get("total") or 0)
        irony = int(ov.get("irony_count") or 0)
        pr = float(ov.get("pos_ratio") or 0.0)
        nr = float(ov.get("neg_ratio") or 0.0)
        ur = float(ov.get("neu_ratio") or 0.0)
        polar = float(ov.get("polarity_index") or 0.0)
        cov = ov.get("coverage")
        busy = bool(state.get("busy"))

        # ---------- 顶栏 ----------
        d.text((q(20), q(10)), "BCLENS", font=f(28, "display"),
               fill=C["ink"] + (255,))
        d.text((q(126), q(24)), "VIDEO COMMENT SENTIMENT", font=f(9, "mono"),
               fill=C["ink3"] + (255,))
        d.line([(q(20), q(46)), (q(DESIGN_W - 20), q(46))],
               fill=C["line2"] + (255,), width=max(1, q(1)))

        st_col = C["amber"] if busy else C["green"]
        d.rectangle(q4([DESIGN_W - 212, 18, DESIGN_W - 206, 24]),
                    fill=st_col + (255,))
        d.text((q(DESIGN_W - 198), q(14)),
               "RUNNING" if busy else "READY", font=f(10, "mono"),
               fill=C["ink2"] + (255,))

        for i, glyph in enumerate(["–", "×"]):
            bx = DESIGN_W - 92 + i * 36
            _chamfer(d, q4([bx, 12, bx + 26, 34]), q(4),
                     fill=C["card"] + (255,), outline=C["line2"] + (255,),
                     width=max(1, q(1)))
            d.text((q(bx + 13), q(22)), glyph, font=f(13, "num"),
                   fill=C["ink2"] + (255,), anchor="mm")

        LX1, LX2 = 20, 404
        RX1, RX2 = 418, 980

        # ================= 左列：表盘 =================
        img = self.section(img, 58, "01", "DIAL", "情绪表盘", x1=LX1, x2=LX2)
        d = ImageDraw.Draw(img)

        ccx, ccy, rr, ring = 212, 262, 108, 28
        segs, ang = [], 270.0
        if total:
            for pct, col in ((pr, C["accent"]), (nr, C["ink"]), (ur, C["line2"])):
                segs.append((ang, ang + 360 * pct, col))
                ang += 360 * pct
        # 先铺等高线，再压环与数字（环会盖住外圈，只留中心区域可见）
        img = self.contours(img, (ccx, ccy), rr - ring // 2, 6)
        img = self.donut(img, (ccx, ccy), rr, ring, segs)
        d = ImageDraw.Draw(img)
        d.text((q(ccx), q(ccy - 18)), f"{total:,}" if total else "--",
               font=f(38, "num"), fill=C["ink"] + (255,), anchor="mm")
        d.text((q(ccx), q(ccy + 22)), "COMMENTS", font=f(9, "mono"),
               fill=C["ink3"] + (255,), anchor="mm")
        if total:
            d.text((q(ccx), q(ccy + 44)), "SENTIMENT DIAL",
                   font=f(9, "mono"), fill=C["ink3"] + (255,), anchor="mm")

        # 横排图例（只标颜色含义；百分比在右列指标里，不重复）
        ly = 432
        lx = LX1
        for zh, col in (("正面", C["accent"]), ("负面", C["ink"]),
                        ("中性", C["line2"])):
            d.rectangle(q4([lx, ly + 4, lx + 10, ly + 14]), fill=col + (255,))
            d.text((q(lx + 18), q(ly)), zh, font=f(12), fill=C["ink2"] + (255,))
            lx += 74

        # 左列独有的三个读数：极性、覆盖率、无命中条数
        # （这三项右边没有，放这里才不重复，也把表盘下方的空档填满）
        weak = int(ov.get("neutral_hit_count") or 0)
        nohit = int(ov.get("no_hit_count") or 0)
        extra = [("POLARITY", "极性指数",
                  f"{polar:+.3f}" if total else "--"),
                 ("COVERAGE", "判定覆盖率",
                  f"{cov:.1%}" if (cov is not None and total) else "--"),
                 ("NO-EVID", "证据缺口",
                  f"{weak + nohit} 条" if total else "--")]
        for k, (tag, zh, val) in enumerate(extra):
            y = 476 + k * 40
            d.text((q(LX1), q(y + 6)), tag, font=f(9, "mono"),
                   fill=C["ink3"] + (255,))
            d.text((q(LX1), q(y + 20)), zh, font=f(11),
                   fill=C["ink2"] + (255,))
            vkind = "num" if val.isascii() else "ui"
            d.text((q(LX2), q(y + 6)), val, font=f(17, vkind),
                   fill=C["ink"] + (255,), anchor="ra")
            val_w = d.textlength(val, font=f(17, vkind)) / self.S
            dx = LX1 + 96
            while dx < LX2 - val_w - 10:
                d.rectangle(q4([dx, y + 14, dx + 1.5, y + 15.5]),
                            fill=C["line"] + (255,))
                dx += 6

        # 左列底部：引擎与阈值口径（填掉空档，也让报告可复核）
        d.line([(q(LX1), q(618)), (q(LX2), q(618))],
               fill=C["line"] + (255,), width=max(1, q(1)))
        d.text((q(LX1), q(626)), "ENGINE", font=f(9, "mono"),
               fill=C["ink3"] + (255,))
        d.text((q(LX1 + 52), q(624)), (state.get("engine") or "rule").upper(),
               font=f(11, "mono"), fill=C["ink2"] + (255,))
        _pre = (state.get("preset") or "discussion")
        _plabel = {"discussion": "讨论型", "review": "评价型"}.get(_pre, _pre)
        _th = (state.get("thresholds") or {})
        if not _th:
            _th = ({"neg": 0.15, "pos": 0.105} if _pre == "discussion"
                   else {"neg": 0.09, "pos": 0.08})
        d.text((q(LX2), q(626)),
               f"{_plabel} · 阈值 {_th['neg']:.2f}/{_th['pos']:.2f}",
               font=f(9, "ui"), fill=C["ink3"] + (255,), anchor="ra")

        # 覆盖率不足时给一句人话提示
        if total and cov is not None and cov < 0.5:
            d.text((q(LX1), q(604)),
                   f"仅 {cov:.0%} 评论有有效证据，中性率偏高多为「判不了」"
                   f"而非「真中性」", font=f(10), fill=C["amber"] + (255,))

        # ================= 右列：02 输入 =================
        img = self.section(img, 58, "02", "INPUT", "视频地址", x1=RX1, x2=RX2)
        d = ImageDraw.Draw(img)
        img = self.panel(img, (RX1, 88, RX2 - RX1, 56), fill=C["card"],
                         cut=8, lift=1.0)
        d = ImageDraw.Draw(img)
        d.text((q(RX1 + 14), q(96)), "粘贴 B 站视频链接或 BV 号", font=f(10),
               fill=C["ink3"] + (255,))
        # 输入槽的内嵌边：上沿暗、下沿亮 —— 与投影方向相反，读作「凹进去」
        d.line([(q(RX1 + 12), q(112)), (q(RX2 - 140), q(112))],
               fill=C["line2"] + (150,), width=max(1, q(1)))
        d.line([(q(RX1 + 12), q(141)), (q(RX2 - 140), q(141))],
               fill=(255, 255, 252, 160), width=max(1, q(1)))

        # 信号黄按钮：黄 → 深黄 的垂直渐变 + 1px 深边，像一块上了漆的金属牌
        btn = (RX2 - 132, 106, 118, 40)
        bx, by, bw, bh = q(btn[0]), q(btn[1]), q(btn[2]), q(btn[3])
        bmask = Image.new("L", (bw, bh), 0)
        _chamfer(ImageDraw.Draw(bmask), [0, 0, bw - 1, bh - 1], q(6), fill=255)
        top = np.array(C["accent"], np.float32)
        bot = np.array((242, 224, 0), np.float32)
        t = np.linspace(1, 0, bh, dtype=np.float32)[:, None, None]
        barr = np.empty((bh, bw, 3), dtype=np.uint8)
        barr[:] = (top[None, None, :] * t +
                   bot[None, None, :] * (1 - t)).astype(np.uint8)
        bgrad = Image.fromarray(barr, "RGB").convert("RGBA")
        # 投影：偏移 3px、blur 6，让按钮离开纸面
        shlayer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        _chamfer(ImageDraw.Draw(shlayer),
                 [bx + 2, by + 4, bx + bw + 2, by + bh + 4], q(6),
                 fill=(52, 48, 26, 58))
        img = Image.alpha_composite(
            img, shlayer.filter(ImageFilter.GaussianBlur(q(5))))
        blayer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        blayer.paste(bgrad, (bx, by), bmask)
        img = Image.alpha_composite(img, blayer)
        d = ImageDraw.Draw(img)
        _chamfer(d, [bx, by, bx + bw - 1, by + bh - 1], q(6),
                 outline=C["accent_deep"] + (255,), width=max(1, q(1)))
        d.text((q(btn[0] + btn[2] / 2), q(btn[1] + btn[3] / 2)),
               state.get("btn_text") or "开始分析", font=f(13, "ui_m"),
               fill=C["ink"] + (255,), anchor="mm")

        # ================= 右列：03 指标（数据表） =================
        img = self.section(img, 152, "03", "METRICS", "情绪指标", x1=RX1, x2=RX2)
        d = ImageDraw.Draw(img)
        # 纸台：比纸底亮 6%，无边框，右上切角——让整块表"受光"
        img = self.panel(img, (RX1 - 10, 186, RX2 - RX1 + 20, 282),
                         fill=(246, 246, 240), cut=10, border=False, lift=2.0)
        d = ImageDraw.Draw(img)

        roots = int(ov.get("roots") or 0)
        replies = int(ov.get("replies") or 0)
        p_cnt = int(ov.get("pos") or 0)
        n_cnt = int(ov.get("neg") or 0)
        u_cnt = int(ov.get("neu") or 0)

        C_TAG = RX1
        C_NAME = RX1 + 54
        C_BAR = RX1 + 150
        C_BARW = 186
        C_PCT = RX1 + 396
        C_CNT = RX2

        # ---- 主行：评论总数 ----
        y = 190
        d.text((q(C_TAG), q(y + 10)), "TOTAL", font=f(9, "mono"),
               fill=C["ink3"] + (255,))
        d.text((q(C_NAME), q(y + 4)), "评论总数", font=f(12),
               fill=C["ink2"] + (255,))
        d.text((q(RX2), q(y - 10)), f"{total:,}" if total else "--",
               font=f(30, "num"), fill=C["ink"] + (255,), anchor="ra")
        if total:
            d.text((q(C_NAME), q(y + 32)),
                   f"一级 {roots:,} · 回复 {replies:,}", font=f(9),
                   fill=C["ink3"] + (255,))

        y += 56
        d.line([(q(C_TAG), q(y)), (q(RX2), q(y))],
               fill=C["line"] + (255,), width=max(1, q(1)))
        y += 12

        # ---- 三行：占比 + 量条 + 条数 ----
        bars = [("POS", "正面", pr, p_cnt, C["accent"], C["accent_text"]),
                ("NEG", "负面", nr, n_cnt, C["ink"], C["ink"]),
                ("NEU", "中性", ur, u_cnt, C["line2"], C["ink2"])]
        for tag, name, pct, cnt, col, tcol in bars:
            d.text((q(C_TAG), q(y + 9)), tag, font=f(9, "mono"),
                   fill=C["ink3"] + (255,))
            d.text((q(C_NAME), q(y + 5)), name, font=f(11),
                   fill=C["ink2"] + (255,))
            # 量条：轨道 + 实心
            by1, by2 = y + 11, y + 17
            d.rectangle(q4([C_BAR, by1, C_BAR + C_BARW, by2]),
                        fill=C["track"] + (255,))
            if total and pct > 0:
                w_ = max(2, C_BARW * pct)
                d.rectangle(q4([C_BAR, by1, C_BAR + w_, by2]),
                            fill=col + (255,))
            d.text((q(C_PCT), q(y + 2)), f"{pct:.1%}" if total else "--",
                   font=f(16, "num"), fill=tcol + (255,), anchor="ra")
            d.text((q(C_CNT), q(y + 8)), f"{cnt:,}" if total else "--",
                   font=f(11, "num"), fill=C["ink3"] + (255,), anchor="ra")
            y += 40

        d.line([(q(C_TAG), q(y)), (q(RX2), q(y))],
               fill=C["line"] + (255,), width=max(1, q(1)))
        y += 12

        # ---- 收尾行：阴阳怪气 ----
        d.text((q(C_TAG), q(y + 9)), "IRONY", font=f(9, "mono"),
               fill=C["ink3"] + (255,))
        d.text((q(C_NAME), q(y + 5)), "阴阳怪气", font=f(11),
               fill=C["ink2"] + (255,))
        # 用「点阵」代替实心条，和前三条区分开
        dots = 18
        lit = int(round(dots * (irony / total))) if total else 0
        for k in range(dots):
            px = C_BAR + k * (C_BARW / dots)
            d.rectangle(q4([px, y + 12, px + 4, y + 16]),
                        fill=(C["ink2"] if k < lit else C["line"]) + (255,))
        d.text((q(C_PCT), q(y + 2)), f"{irony / total:.1%}" if total else "--",
               font=f(16, "num"), fill=C["ink2"] + (255,), anchor="ra")
        d.text((q(C_CNT), q(y + 8)), f"{irony:,}" if total else "--",
               font=f(11, "num"), fill=C["ink3"] + (255,), anchor="ra")

        # ---- 末行：强度分布（换质感，不再重复表格） ----
        ld = ov.get("level_dist") or {}
        y += 40
        d.text((q(C_TAG), q(y)), "DEPTH", font=f(9, "mono"),
               fill=C["ink3"] + (255,))
        seg = [("极端", int(ld.get("extreme") or 0)),
               ("强烈", int(ld.get("strong") or 0)),
               ("中等", int(ld.get("medium") or 0)),
               ("轻微", int(ld.get("mild") or 0))]
        xpos = C_NAME
        for k, (label, val) in enumerate(seg):
            d.text((q(xpos), q(y)), label, font=f(10),
                   fill=C["ink3"] + (255,))
            d.text((q(xpos + 30), q(y - 2)), f"{val:,}" if total else "--",
                   font=f(12, "num"),
                   fill=(C["ink"] if k < 2 else C["ink2"]) + (255,))
            xpos += 30 + 26 + (34 if val > 999 else 22)
            if k < len(seg) - 1:
                d.line([(q(xpos - 12), q(y)), (q(xpos - 12), q(y + 14))],
                       fill=C["line2"] + (180,), width=max(1, q(1)))
                xpos += 12

        # ================= 右列：04 日志 =================
        img = self.section(img, 468, "04", "LOG", "运行状态", x1=RX1, x2=RX2)
        d = ImageDraw.Draw(img)
        sc = C["amber"] if busy else (C["green"] if total else C["ink3"])
        d.rectangle(q4([RX1, 502, RX1 + 8, 510]), fill=sc + (255,))
        d.text((q(RX1 + 16), q(498)), state.get("stage") or "等待开始",
               font=f(10), fill=C["ink2"] + (255,))

        # ---------- 底栏 ----------
        d.line([(q(20), q(660)), (q(DESIGN_W - 20), q(660))],
               fill=C["line2"] + (255,), width=max(1, q(1)))
        for name, label in (("report", "打开报告"), ("quick", "简易分析"),
                            ("folder", "输出目录"), ("settings", "设置")):
            x1, y1, x2, y2 = HOTSPOTS[name]
            # 同样的偏移投影，但更轻——次级按钮不该和主按钮一样重
            sh2 = Image.new("RGBA", img.size, (0, 0, 0, 0))
            _chamfer(ImageDraw.Draw(sh2),
                     q4([x1 + 1, y1 + 3, x2 + 1, y2 + 3]), q(6),
                     fill=(52, 48, 26, 34))
            img = Image.alpha_composite(
                img, sh2.filter(ImageFilter.GaussianBlur(q(3))))
            d = ImageDraw.Draw(img)
            _chamfer(d, q4([x1, y1, x2, y2]), q(6),
                     fill=C["card"] + (255,), outline=C["line2"] + (255,),
                     width=max(1, q(1)))
            d.text((q((x1 + x2) / 2), q((y1 + y2) / 2)), label,
                   font=f(10.5, "ui_m"), fill=C["ink2"] + (255,), anchor="mm")
        d.text((q(DESIGN_W - 20), q(681)),
               state.get("foot") or "bclens · rule engine", font=f(9, "mono"),
               fill=C["ink3"] + (255,), anchor="rm")

        return img.convert("RGB")


# ------------------------------------------------------------------ 热区
HOTSPOTS = {
    "start":    (848, 106, 966, 146),
    "min":      (908, 12, 934, 34),
    "close":    (944, 12, 970, 34),
    "report":   (20, 666, 118, 694),
    "quick":    (126, 666, 232, 694),
    "folder":   (240, 666, 330, 694),
    "settings": (338, 666, 420, 694),
}


# ------------------------------------------------------------------ 窗口
class GlassWindow:
    """无边框窗口 + 自绘标题栏（终末地是全直角，所以明确让 DWM 不圆角）。"""

    def __init__(self, root, width: int, height: int) -> None:
        self.root = root
        self.width, self.height = width, height
        self._drag = None

    def setup(self) -> None:
        r = self.root
        r.overrideredirect(True)
        r.configure(bg=HEX["bg_top"])
        r.attributes("-topmost", False)
        sw = ctypes.windll.user32.GetSystemMetrics(0)
        sh = ctypes.windll.user32.GetSystemMetrics(1)
        x = max(0, (sw - self.width) // 2)
        y = max(0, (sh - self.height) // 3)
        r.geometry(f"{self.width}x{self.height}+{x}+{y}")
        r.update_idletasks()
        self._apply_style()
        try:
            r.lift()
            r.attributes("-topmost", True)
            r.after(350, lambda: r.attributes("-topmost", False))
            r.focus_force()
        except Exception:
            pass
        r.update_idletasks()

    def _hwnd(self) -> int:
        try:
            inner = self.root.winfo_id()
            return ctypes.windll.user32.GetParent(inner) or inner
        except Exception:
            return 0

    def _apply_style(self) -> None:
        try:
            hwnd = self._hwnd()
            v = ctypes.c_int(1)              # DWMWCP_DONOTROUND
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 33, ctypes.byref(v), ctypes.sizeof(v))
            bc = ctypes.c_uint(0x00B3B8B6)   # ABGR of #b6b8b3
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 34, ctypes.byref(bc), ctypes.sizeof(bc))
        except Exception:
            pass

    # -- 拖动 -----------------------------------------------------------
    def bind_drag(self, widget) -> None:
        widget.bind("<Button-1>", self._start, add="+")
        widget.bind("<B1-Motion>", self._move, add="+")
        widget.bind("<ButtonRelease-1>", self._end, add="+")

    def _start(self, event) -> None:
        self._drag = (event.x_root - self.root.winfo_rootx(),
                      event.y_root - self.root.winfo_rooty())

    def _move(self, event) -> None:
        if not self._drag:
            return
        dx, dy = self._drag
        self.root.geometry(f"+{event.x_root - dx}+{event.y_root - dy}")

    def _end(self, _event) -> None:
        self._drag = None

    def minimize(self) -> None:
        try:
            self.root.overrideredirect(False)
            self.root.iconify()
        except Exception:
            pass

    def close(self) -> None:
        self.root.destroy()
