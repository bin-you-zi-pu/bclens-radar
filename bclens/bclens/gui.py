"""图形界面（浅色玻璃版）。

三层结构
--------
1. :class:`bclens.ui.glass.Renderer` 用 PIL 把**所有静态外观**画成一张位图：
   渐变底、光晕、圆角卡片、阴影、标题、按钮、环形图。Tk 控件画不出这些效果。
2. Tk 的 ``Canvas`` 只负责显示这张图，以及放置两个**必须真交互**的控件：
   输入框（可编辑）与日志（可滚动）。
3. 点击走坐标命中判断：``Canvas`` 上绑一个 ``<Button-1>``，按逻辑坐标判断落在
   哪个热区（开始分析 / 最小化 / 关闭），拖动则由同一循环处理——
   按下时若移动超过 3px 视为拖窗口，否则在抬起时视为点击。

为什么不用 Tk 原生控件堆界面
----------------------------
Tk 的 ``Frame``/``Button`` 只有直角、纯色、无阴影，做不出圆角玻璃。
而把界面画成图、只留两个真控件，既能拿到像素级外观，又不会牺牲可用性。

线程与任务
----------
网络与分析全部在后台线程；后台只往 ``queue.Queue`` 投消息，主线程用
``after()`` 轮询消费——Tk 不是线程安全的，跨线程碰控件会随机崩。
"""
from __future__ import annotations

import ctypes
import json
import os
import pathlib
import queue
import re
import sys
import threading
import traceback
import webbrowser
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

import tkinter as tk
from tkinter import filedialog, messagebox

from PIL import ImageTk

from . import config
from .ui import glass
from .ui.glass import C, GlassWindow, Renderer, system_scale

APP_TITLE = "bclens · 视频评论情绪分析"

HOT = glass.HOTSPOTS


# --------------------------------------------------------------------------
def app_dir() -> pathlib.Path:
    """程序所在目录（打包后是 exe 目录，而非临时解包目录）。"""
    if getattr(sys, "frozen", False):
        return pathlib.Path(sys.executable).resolve().parent
    return pathlib.Path(__file__).resolve().parent.parent


def default_out_dir() -> pathlib.Path:
    out = app_dir() / "输出"
    out.mkdir(parents=True, exist_ok=True)
    return out


def settings_path() -> pathlib.Path:
    home = config.safe_home()
    base = home if home is not None else app_dir()
    path = base / ".bclens" / "gui_settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _classify_input(text: str) -> str:
    text = (text or "").strip()
    if not text:
        return ""
    if re.search(r"BV[0-9A-Za-z]{10}", text):
        return "bilibili"
    if re.search(r"\bav\d+\b", text, re.I) or re.match(r"^\d{6,}$", text):
        return "bilibili"
    if re.search(r"(bilibili\.com|b23\.tv)", text, re.I):
        return "bilibili"
    return ""


class _Writer:
    """把 print 重定向到界面日志。"""

    def __init__(self, put: Callable[[str, str], None]) -> None:
        self._put = put

    def write(self, text: str) -> int:
        for line in (text or "").splitlines():
            line = line.rstrip()
            if not line:
                continue
            level = ("err" if ("失败" in line or "出错" in line or "!!" in line)
                     else ("ok" if ("完成" in line or "已生成" in line or "保存" in line)
                           else "info"))
            self._put(line, level)
        return len(text or "")

    def flush(self) -> None:
        pass


# --------------------------------------------------------------------------
class App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.scale = system_scale()
        self.rd = Renderer(self.scale)
        self.win = GlassWindow(root, self.rd.W, self.rd.H)
        self.win.setup()

        self.log_q: "queue.Queue[tuple]" = queue.Queue()
        self.busy = False
        self.last_report: Optional[pathlib.Path] = None
        self.overview: Dict[str, Any] = {}
        self.words: list = []
        self.quick_data: Dict[str, Any] = {}
        self.settings = self._load_settings()
        self.history: List[Dict[str, str]] = list(self.settings.get("history") or [])
        self._picked_files: List[str] = []
        self._cancel = threading.Event()
        self._bg_photo = None
        self._press: Optional[tuple] = None
        self._dragged = False

        self.canvas = tk.Canvas(root, bg=glass.HEX["bg_top"],
                                highlightthickness=0, bd=0,
                                width=self.rd.W, height=self.rd.H)
        self.canvas.pack(fill="both", expand=True)

        self.out_var = tk.StringVar(value=str(default_out_dir()))
        self.cookie_var = tk.StringVar()
        self.pages_var = tk.StringVar(value="10")
        self.replies_var = tk.BooleanVar(value=True)
        self.engine_var = tk.StringVar(value=self.settings.get("engine", "rule"))
        self.preset_var = tk.StringVar(
            value=self.settings.get("preset", config.DEFAULT_PRESET))
        # 楼中楼门槛：抓取速度的主要开关
        self.sub_rcount_var = tk.StringVar(
            value=self.settings.get("sub_rcount", "1"))
        self.query_var = tk.StringVar()

        self._render()
        self._place_widgets()
        self._bind()
        self._poll()

    # ------------------------------------------------------------------
    # 渲染
    # ------------------------------------------------------------------
    def _render(self) -> None:
        img = self.rd.render({
            "overview": self.overview,
            "busy": self.busy,
            "btn_text": "停 止" if self.busy else "开 始 分 析",
            "stage": self._stage_text(),
            "engine": self.engine_var.get() or "rule",
            "preset": self.preset_var.get() or config.DEFAULT_PRESET,
            "foot": "bclens · %s" % (self.engine_var.get() or "rule"),
            "stage_state": "busy" if self.busy else
                           ("ok" if self.overview else "idle"),
        })
        photo = ImageTk.PhotoImage(img)
        self.canvas.delete("bg")
        self.canvas.create_image(0, 0, image=photo, anchor="nw", tags="bg")
        self.canvas.tag_lower("bg")
        self._bg_photo = photo

    def _stage_text(self) -> str:
        """状态行：给空白的日志区一个明确交代。"""
        if self.busy:
            return "运行中 · 详细过程见下方日志"
        if self.overview:
            return "已完成 · 点「打开报告」查看完整分析"
        return "等待开始 · 粘贴 B 站链接后点「开始分析」"

    def _place_widgets(self) -> None:
        s = self.scale
        # 输入框
        # 输入框：白纸底 + 墨字，光标用信号黄
        self.entry = tk.Entry(
            self.canvas, textvariable=self.query_var, bd=0, relief="flat",
            bg="#fafaf6", fg=glass.HEX["ink"],
            insertbackground=glass.HEX["accent_text"],
            font=("Consolas", -int(round(17 * s))),
            highlightthickness=max(1, int(s)),
            highlightbackground=glass.HEX["line"],
            highlightcolor=glass.HEX["line2"])
        self.canvas.create_window(
            int(432 * s), int(112 * s), window=self.entry, anchor="nw",
            width=int(400 * s), height=int(28 * s))
        self.entry.bind("<Return>", lambda e: self._start())

        # 日志
        # 日志：与面板同色，靠字色区分信息层级
        self.log_text = tk.Text(
            self.canvas, wrap="word", bd=0, relief="flat",
            bg=glass.HEX["bg_top"], fg=glass.HEX["ink2"],
            font=("Consolas", -int(round(10 * s))), padx=0, pady=0,
            highlightthickness=0, spacing1=int(2 * s), spacing3=int(3 * s))
        self.canvas.create_window(
            int(418 * s), int(522 * s), window=self.log_text, anchor="nw",
            width=int(562 * s), height=int(122 * s))
        for tag, color in (("ok", glass.HEX["green"]), ("err", glass.HEX["red"]),
                           ("info", glass.HEX["ink2"]), ("dim", glass.HEX["ink3"])):
            self.log_text.tag_configure(tag, foreground=color)
        self.log_text.configure(state="disabled")

    def _bind(self) -> None:
        c = self.canvas
        c.bind("<Button-1>", self._press_evt)
        c.bind("<B1-Motion>", self._drag_evt)
        c.bind("<ButtonRelease-1>", self._release_evt)
        self.root.bind("<Escape>", lambda e: None)

    # ------------------------------------------------------------------
    # 点击 / 拖动
    # ------------------------------------------------------------------
    def _press_evt(self, event) -> None:
        self._press = (event.x_root, event.y_root)
        self._dragged = False
        self.win._start(event)

    def _drag_evt(self, event) -> None:
        if self._press:
            dx = abs(event.x_root - self._press[0])
            dy = abs(event.y_root - self._press[1])
            if dx + dy > 3:
                self._dragged = True
        if self._dragged:
            self.win._move(event)

    def _release_evt(self, event) -> None:
        self.win._end(event)
        if self._dragged or not self._press:
            self._press = None
            return
        self._press = None
        x, y = event.x / self.scale, event.y / self.scale
        for name, (x1, y1, x2, y2) in HOT.items():
            if x1 <= x <= x2 and y1 <= y <= y2:
                self._hot(name)
                return

    def _hot(self, name: str) -> None:
        if name == "start":
            if self.busy:
                # 抓取可能跑几分钟，必须能中途停下；已抓到的部分仍会落盘
                self._cancel.set()
                self._toast("正在停止…已抓到的评论会保存", "dim")
            else:
                self._start()
        elif name == "min":
            self.win.minimize()
        elif name == "close":
            self._save_settings()
            self.win.close()
        elif name == "report":
            self._open_report()
        elif name == "folder":
            self._open_folder()
        elif name == "quick":
            self._open_quick_scan()
        elif name == "settings":
            self._open_settings()

    # ------------------------------------------------------------------
    # 设置持久化
    # ------------------------------------------------------------------
    def _load_settings(self) -> Dict[str, Any]:
        try:
            return json.loads(settings_path().read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _save_settings(self) -> None:
        data = {
            "out_dir": self.out_var.get(),
            "cookie": self.cookie_var.get(),
            "pages": self.pages_var.get(),
            "replies": self.replies_var.get(),
            "engine": self.engine_var.get(),
            "preset": self.preset_var.get(),
            "sub_rcount": self.sub_rcount_var.get(),
            "history": self.history[:12],
        }
        try:
            settings_path().write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    # ------------------------------------------------------------------
    # 输出
    # ------------------------------------------------------------------
    def _out_dir(self) -> pathlib.Path:
        raw = self.out_var.get().strip()
        path = pathlib.Path(raw) if raw else default_out_dir()
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError:
            path = default_out_dir()
        return path

    def _open_report(self) -> None:
        if self.last_report and self.last_report.is_file():
            webbrowser.open(self.last_report.resolve().as_uri())
        else:
            self._toast("还没有生成报告", "dim")

    def _open_folder(self) -> None:
        path = self._out_dir()
        try:
            os.startfile(path)               # type: ignore[attr-defined]
        except Exception:
            webbrowser.open(path.as_uri())

    # ------------------------------------------------------------------
    # 日志与进度
    # ------------------------------------------------------------------
    def log(self, message: str, level: str = "info") -> None:
        self.log_q.put(("log", message, level))

    def _toast(self, message: str, level: str = "ok") -> None:
        self.log(message, level)

    def set_progress(self, pct: float, text: str = "") -> None:
        self.log_q.put(("progress", pct, text))

    def _poll(self) -> None:
        try:
            while True:
                item = self.log_q.get_nowait()
                kind = item[0]
                if kind == "log":
                    _, msg, level = item
                    self.log_text.configure(state="normal")
                    self.log_text.insert("end", str(msg) + "\n", level)
                    self.log_text.see("end")
                    self.log_text.configure(state="disabled")
                elif kind == "progress":
                    pass
                elif kind == "stats":
                    self.overview = item[1] or {}
                    self._render()
        except queue.Empty:
            pass
        self.root.after(120, self._poll)

    def _sub_threshold(self) -> int:
        """楼中楼门槛。值越大抓得越快，因为跳过了大量「只有 1~2 条回复」的根评论。

        楼中楼是抓取的主要瓶颈：每条根评论一次请求、平均只换回 2 条回复，
        而一级评论能到 48 条/秒。实测 10 页内：门槛 6 时 9.7 分钟/万条，
        全抓要 28 分钟。
        """
        try:
            return max(0, int(self.sub_rcount_var.get() or 0))
        except ValueError:
            return 3

    def _set_busy(self, busy: bool, status: str = "") -> None:
        self.busy = busy
        self._render()

    # ------------------------------------------------------------------
    # 任务
    # ------------------------------------------------------------------
    def _start(self) -> None:
        if self.busy:
            return
        self._cancel.clear()
        files = self._picked_files
        if files:
            job = lambda: self._job_local(files)          # noqa: E731
            self._picked_files = []
        else:
            text = self.query_var.get().strip()
            if not text:
                self._toast("请先粘贴 B 站视频链接或 BV 号", "err")
                return
            if _classify_input(text) != "bilibili":
                self._toast("没识别出 B 站视频，请检查输入", "err")
                return
            job = lambda: self._job_bilibili(text)        # noqa: E731

        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")
        self.last_report = None
        self._set_busy(True, "启动中…")
        threading.Thread(target=self._guard, args=(job,), daemon=True).start()

    def _guard(self, job: Callable[[], None]) -> None:
        original = sys.stdout
        sys.stdout = _Writer(lambda m, lv: self.log(m, lv))   # type: ignore[assignment]
        try:
            job()
            self.root.after(0, self._on_done)
        except Exception as exc:                              # noqa: BLE001
            self.log("")
            self.log(f"执行失败：{type(exc).__name__}: {exc}", "err")
            for line in traceback.format_exc().splitlines()[-4:]:
                self.log("   " + line, "err")
            self.root.after(0, lambda: (self._set_busy(False, "出错"),
                                        messagebox.showerror("执行失败", str(exc))))
        finally:
            sys.stdout = original

    def _on_done(self) -> None:
        self._set_busy(False, "完成")
        if self.last_report and self.last_report.is_file():
            self._push_history(self.last_report.stem[:20], self.last_report)
            if messagebox.askyesno("分析完成", "报告已生成，现在打开吗？"):
                self._open_report()

    # ---- 具体任务 ----
    def _job_bilibili(self, target: str) -> None:
        from .fetch.bili import BiliClient

        cookie = self.cookie_var.get().strip()
        self.set_progress(3, "获取视频信息…")
        self.log("开始抓取 B站视频评论")

        client = BiliClient(cookie=cookie or None,
                            include_replies=self.replies_var.get(),
                            min_sub_rcount=self._sub_threshold())
        meta = client.get_video_meta(target)
        self.log(f"视频：{meta.title}")
        self.log(f"UP主：{meta.owner_name}｜播放 {meta.view:,}｜评论 {meta.reply:,}")

        pages = max(1, int(self.pages_var.get() or 10))
        comments: List[Any] = []
        stopped = False
        for i, c in enumerate(client.iter_comments(meta.bvid, max_pages=pages)):
            if self._cancel.is_set():
                stopped = True
                self.log(f"已停止抓取，保留已抓到的 {len(comments)} 条", "dim")
                break
            comments.append(c)
            if i % 20 == 0:
                self.set_progress(5 + 55 * min(1.0, (i + 1) / max(1, pages * 20)),
                                  f"抓取中… {len(comments)} 条")

        self.log(f"共抓取 {len(comments)} 条")
        if not comments:
            raise RuntimeError("没有抓到任何评论。可能视频无评论、被风控，"
                               "或在设置里填写 Cookie 后重试。")

        # 先把已抓到的存下来：取消或后面出错都不至于白跑几分钟
        out = self._out_dir()
        from .store.corpus import save_corpus
        corpus_path = out / f"{meta.bvid}.jsonl"
        save_corpus(comments, corpus_path)
        self.log(f"语料已保存：{corpus_path}")

        if stopped:
            self.log("已停止，未生成报告。可以对上面这份语料再分析。", "dim")
            return
        self._analyze_and_report(comments, meta, out, meta.bvid)

    def _job_local(self, paths: List[str]) -> None:
        from .store.corpus import load_corpus, merge_dedupe

        self.set_progress(5, "读取文件…")
        files = [pathlib.Path(p) for p in paths]
        self.log(f"分析本地语料（{len(files)} 个文件）")
        comments = merge_dedupe(files) if len(files) > 1 else load_corpus(files[0])
        self.log(f"载入 {len(comments)} 条评论")
        if not comments:
            raise RuntimeError("语料为空。请确认文件格式（.jsonl/.json/.csv/.txt）。")
        self._analyze_and_report(comments, None, self._out_dir(), files[0].stem)

    def _analyze_and_report(self, comments, meta, out: pathlib.Path, stem: str) -> None:
        from .analysis.pipeline import analyze_comments
        from .report.builder import build_report

        self.set_progress(65, f"判定情绪…（{len(comments)} 条）")
        strategy = (self.engine_var.get() or "rule").strip()
        preset = (self.preset_var.get() or config.DEFAULT_PRESET).strip()
        label = config.THRESHOLD_PRESETS.get(preset, {}).get("label", preset)
        th = config.preset_thresholds(preset)
        self.log(f"语料类型：{label}（阈值 负 {th['neg']:.3f} / 正 {th['pos']:.3f}）")
        if strategy != "rule":
            self.log(f"判定引擎：{strategy}（会加载模型，首次较慢）")
        from .analysis.pipeline import default_engine
        engine = default_engine(
            strategy=None if strategy == "rule" else strategy, preset=preset)
        self.log("判定情绪并汇总中…")
        result = analyze_comments(comments, meta=meta, engine=engine,
                                  preset=preset)
        self.log_q.put(("stats", result.overview))
        # 高频词留给「简易分析」窗口用（只取前 15 个，够看了）
        self.words = list(getattr(result, "words", []) or [])[:15]
        # 正式分析完成后，简易窗口也能直接用这批结果
        self.quick_data = {
            "comments": int(result.overview.get("total") or 0),
            "words": self.words,
            "user_concentration": result.overview.get("user_concentration") or {},
            "title": getattr(meta, "title", ""),
        }
        self.log(result.summary())

        self.set_progress(88, "生成报告…")
        report = build_report(result, out / f"{stem}_报告.html")
        self.last_report = report
        self.set_progress(100, "完成")
        self.log(f"报告已生成：{report}")

    # ------------------------------------------------------------------
    # 历史 / 设置
    # ------------------------------------------------------------------
    def _push_history(self, label: str, report: pathlib.Path) -> None:
        self.history = [h for h in self.history if h.get("label") != label]
        self.history.insert(0, {"label": label, "report": str(report),
                                "time": datetime.now().strftime("%m-%d %H:%M")})
        self.history = self.history[:12]
        self._save_settings()

    # ------------------------------------------------------------------
    # 设置窗口（Canvas 自绘，与主界面同一套层次）
    # ------------------------------------------------------------------
    SET_W, SET_H = 660, 596

    def _settings_render(self):
        """把设置窗口的静态外观画成一张图。

        层次与主界面一致：纸底（渐变+网格）→ 纸台（切角+投影）→ 控件。
        文字全部用 PIL 渲染，保证和主界面同一套字体与抗锯齿。
        """
        from PIL import Image, ImageDraw, ImageFilter
        import numpy as np
        from .ui import glass as G

        s = self.scale
        W, H = int(self.SET_W * s), int(self.SET_H * s)
        LW = self.SET_W          # 逻辑宽度

        def q(v: float) -> int:
            return int(round(v * s))

        def f(sz: float, kind: str = "ui"):
            return G._font(sz * s, kind)

        C = G.C

        # 纸底：与主界面同一条纵向渐变
        base = np.zeros((H, W, 3), np.float32)
        top = np.array(C["bg_top"], np.float32)
        bot = np.array(C["bg_bot"], np.float32)
        t = np.linspace(0, 1, H).astype(np.float32)[:, None, None]
        base[:] = top[None, None, :] * (1 - t) + bot[None, None, :] * t
        img = Image.fromarray(base.astype(np.uint8), "RGB").convert("RGBA")

        grid = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        gd = ImageDraw.Draw(grid)
        step = max(8, q(48))
        for x in range(0, W, step):
            gd.line([(x, 0), (x, H)], fill=C["line"] + (52,), width=1)
        for y in range(0, H, step):
            gd.line([(0, y), (W, y)], fill=C["line"] + (52,), width=1)
        img = Image.alpha_composite(img, grid)

        def panel(x, y, w, h, cut=10, lift=1.0, fill=(246, 246, 240)):
            nonlocal img
            X, Y, W_, H_ = q(x), q(y), q(w), q(h)
            if lift > 0:
                sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
                ox, oy = q(1.7 * lift), q(2.8 * lift)
                G._chamfer(ImageDraw.Draw(sh),
                           [X + ox, Y + oy, X + W_ - 1 + ox, Y + H_ - 1 + oy],
                           q(cut), fill=(52, 48, 26, min(56, int(17 * lift))))
                img = Image.alpha_composite(
                    img, sh.filter(ImageFilter.GaussianBlur(max(1, q(2.6 * lift)))))
            layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            G._chamfer(ImageDraw.Draw(layer), [X, Y, X + W_ - 1, Y + H_ - 1],
                       q(cut), fill=fill + (255,), outline=C["line"] + (255,),
                       width=max(1, q(1)))
            img = Image.alpha_composite(img, layer)

        def section(y, num, en, zh):
            d = ImageDraw.Draw(img)
            d.text((q(20), q(y)), num, font=f(26, "display"),
                   fill=C["line2"] + (255,))
            d.text((q(58), q(y + 8)), en, font=f(9, "mono"),
                   fill=C["ink3"] + (255,))
            en_w = d.textlength(en, font=f(9, "mono")) / s
            d.text((q(58 + en_w + 8), q(y + 7)), zh, font=f(11),
                   fill=C["ink2"] + (255,))
            zh_w = d.textlength(zh, font=f(11)) / s
            lx = 58 + en_w + 8 + zh_w + 10
            d.line([(q(lx), q(y + 13)), (q(LW - 20), q(y + 13))],
                   fill=C["line"] + (255,), width=max(1, q(1)))
            d.line([(q(lx + 6), q(y + 9)), (q(min(lx + 40, LW - 20)), q(y + 9))],
                   fill=C["line2"] + (110,), width=max(1, q(1)))

        def label(x, y, text):
            ImageDraw.Draw(img).text((q(x), q(y)), text, font=f(10),
                                     fill=C["ink2"] + (255,))

        def button(x, y, w, h, text, primary=False):
            nonlocal img
            X, Y, W_, H_ = q(x), q(y), q(w), q(h)
            sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            G._chamfer(ImageDraw.Draw(sh), [X + 2, Y + 4, X + W_ + 2, Y + H_ + 4],
                       q(6), fill=(52, 48, 26, 58 if primary else 34))
            img = Image.alpha_composite(
                img, sh.filter(ImageFilter.GaussianBlur(q(4 if primary else 3))))
            if primary:
                arr = np.empty((H_, W_, 3), np.uint8)
                tt = np.linspace(1, 0, H_, dtype=np.float32)[:, None, None]
                arr[:] = (np.array(C["accent"], np.float32)[None, None, :] * tt +
                          np.array((242, 224, 0), np.float32)[None, None, :] *
                          (1 - tt)).astype(np.uint8)
                grad = Image.fromarray(arr, "RGB").convert("RGBA")
                mask = Image.new("L", (W_, H_), 0)
                G._chamfer(ImageDraw.Draw(mask), [0, 0, W_ - 1, H_ - 1], q(6),
                           fill=255)
                grad.putalpha(mask)
                layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
                layer.paste(grad, (X, Y))
                img = Image.alpha_composite(img, layer)
                G._chamfer(ImageDraw.Draw(img), [X, Y, X + W_ - 1, Y + H_ - 1],
                           q(6), outline=C["accent_deep"] + (255,),
                           width=max(1, q(1)))
            else:
                layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
                G._chamfer(ImageDraw.Draw(layer),
                           [X, Y, X + W_ - 1, Y + H_ - 1], q(6),
                           fill=(242, 242, 236, 255), outline=C["line2"] + (255,),
                           width=max(1, q(1)))
                img = Image.alpha_composite(img, layer)
            ImageDraw.Draw(img).text((q(x + w / 2), q(y + h / 2)), text,
                                     font=f(11, "ui_m"), fill=C["ink"] + (255,),
                                     anchor="mm")

        # ---- 顶栏 ----
        d = ImageDraw.Draw(img)
        d.text((q(20), q(10)), "BCLENS", font=f(22, "display"),
               fill=C["ink"] + (255,))
        d.text((q(104), q(20)), "SETTINGS", font=f(9, "mono"),
               fill=C["ink3"] + (255,))
        d.line([(q(20), q(44)), (q(LW - 20), q(44))],
               fill=C["line2"] + (255,), width=max(1, q(1)))
        G._chamfer(d, [q(LW - 60), q(10), q(LW - 32), q(38)], q(4),
                   fill=C["card"] + (255,), outline=C["line2"] + (255,),
                   width=max(1, q(1)))
        d.text((q(LW - 46), q(24)), "×", font=f(13, "num"),
               fill=C["ink2"] + (255,), anchor="mm")

        # ---- 01 输出 ----
        section(56, "01", "OUTPUT", "输出目录")
        panel(20, 84, LW - 40, 60)
        label(34, 100, "报告与语料保存到")
        button(494, 98, 96, 30, "浏览…")

        # ---- 02 抓取 ----
        section(154, "02", "FETCH", "抓取参数")
        panel(20, 182, LW - 40, 126)
        label(34, 198, "Cookie（可选）")
        label(34, 270, "楼中楼门槛")
        label(34, 236, "抓取页数")
        label(190, 237, "含楼中楼")

        # ---- 03 引擎 ----
        section(320, "03", "ENGINE", "判定引擎")
        panel(20, 348, LW - 40, 58)
        ImageDraw.Draw(img).text(
            (q(300), q(368)), "rule 纯规则 · by_class 分车道（负面召回最高）",
            font=f(9), fill=C["ink3"] + (255,))

        # ---- 04 语料类型 ----
        section(418, "04", "PRESET", "语料类型")
        panel(20, 446, LW - 40, 58)
        ImageDraw.Draw(img).text(
            (q(330), q(466)), "讨论型保守（中性多）· 评价型激进（几乎全有极性）",
            font=f(9), fill=C["ink3"] + (255,))

        # ---- 底栏 ----
        d.line([(q(20), q(522)), (q(LW - 20), q(522))],
               fill=C["line2"] + (255,), width=max(1, q(1)))
        button(20, 534, 148, 34, "选择本地语料…")
        button(LW - 140, 534, 120, 34, "保存", primary=True)
        return img

    # ------------------------------------------------------------------
    # 简易分析（独立窗口）
    # ------------------------------------------------------------------
    QUICK_W, QUICK_H = 600, 470

    def _guard_quick(self, target: str) -> None:
        """跑轻量任务，结束后自动开窗；失败只提示不弹报告。"""
        original = sys.stdout
        sys.stdout = _Writer(lambda m, lv: self.log(m, lv))   # type: ignore[assignment]
        try:
            self._job_quick(target)
            self.root.after(0, self._after_quick)
        except Exception as exc:                              # noqa: BLE001
            self.log("")
            self.log(f"简易分析失败：{type(exc).__name__}: {exc}", "err")
            self.root.after(0, lambda: self._set_busy(False, "出错"))
        finally:
            sys.stdout = original

    def _after_quick(self) -> None:
        self._set_busy(False, "简易分析完成")
        self._open_quick_scan()

    def _job_quick(self, target: str) -> None:
        """抓评论 → 分词统计。**全程不加载情感模型**。"""
        from .fetch.bili import BiliClient
        from .analysis.aggregate import quick_scan
        from .nlp.tokenizer import build_default_tokenizer

        cookie = self.cookie_var.get().strip()
        self.set_progress(5, "获取视频信息…")
        client = BiliClient(cookie=cookie or None,
                            include_replies=self.replies_var.get(),
                            min_sub_rcount=self._sub_threshold())
        meta = client.get_video_meta(target)
        self.log(f"视频：{meta.title}")
        self.log(f"UP主：{meta.owner_name}｜播放 {meta.view:,}｜评论 {meta.reply:,}")
        self.log("简易分析：只做分词与计数，不做情绪判定")

        pages = max(1, int(self.pages_var.get() or 10))
        comments: List[Any] = []
        for i, c in enumerate(client.iter_comments(meta.bvid, max_pages=pages)):
            if self._cancel.is_set():
                self.log(f"已停止抓取，用已抓到的 {len(comments)} 条统计", "dim")
                break
            comments.append(c)
            if i % 20 == 0:
                self.set_progress(10 + 70 * min(1.0, (i + 1) / max(1, pages * 20)),
                                  f"抓取中… {len(comments)} 条")
        if not comments:
            raise RuntimeError("没有抓到任何评论。可能无评论、被风控，"
                               "或在设置里填 Cookie 后重试。")
        self.log(f"共抓取 {len(comments)} 条")

        self.set_progress(88, "统计高频词…")
        data = quick_scan(comments, build_default_tokenizer(), top_k=15)
        data["title"] = meta.title
        self.quick_data = data
        self.log(f"高频词 {len(data['words'])} 个，"
                 f"参与用户 {data['user_concentration'].get('users', 0)} 人")
        self.set_progress(100, "完成")

    def _quick_render(self):
        """把简易分析的静态外观画成一张图。"""
        from PIL import Image, ImageDraw, ImageFilter
        import numpy as np
        from .ui import glass as G

        s = self.scale
        LW, LH = self.QUICK_W, self.QUICK_H
        W, H = int(LW * s), int(LH * s)

        def q(v):
            return int(round(v * s))

        def f(sz, kind="ui"):
            return G._font(sz * s, kind)

        C = G.C
        base = np.zeros((H, W, 3), np.float32)
        top = np.array(C["bg_top"], np.float32)
        bot = np.array(C["bg_bot"], np.float32)
        t = np.linspace(0, 1, H).astype(np.float32)[:, None, None]
        base[:] = top[None, None, :] * (1 - t) + bot[None, None, :] * t
        img = Image.fromarray(base.astype(np.uint8), "RGB").convert("RGBA")

        grid = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        gd = ImageDraw.Draw(grid)
        step = max(8, q(48))
        for x in range(0, W, step):
            gd.line([(x, 0), (x, H)], fill=C["line"] + (52,), width=1)
        for y in range(0, H, step):
            gd.line([(0, y), (W, y)], fill=C["line"] + (52,), width=1)
        img = Image.alpha_composite(img, grid)

        def panel(x, y, w, h, cut=10, lift=1.0, fill=(246, 246, 240)):
            nonlocal img
            X, Y, W_, H_ = q(x), q(y), q(w), q(h)
            sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            ox, oy = q(1.7 * lift), q(2.8 * lift)
            G._chamfer(ImageDraw.Draw(sh),
                       [X + ox, Y + oy, X + W_ - 1 + ox, Y + H_ - 1 + oy],
                       q(cut), fill=(52, 48, 26, min(56, int(17 * lift))))
            img = Image.alpha_composite(
                img, sh.filter(ImageFilter.GaussianBlur(max(1, q(2.6 * lift)))))
            layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            G._chamfer(ImageDraw.Draw(layer), [X, Y, X + W_ - 1, Y + H_ - 1],
                       q(cut), fill=fill + (255,), outline=C["line"] + (255,),
                       width=max(1, q(1)))
            img = Image.alpha_composite(img, layer)

        def section(y, num, en, zh):
            d = ImageDraw.Draw(img)
            d.text((q(20), q(y)), num, font=f(24, "display"), fill=C["line2"] + (255,))
            d.text((q(54), q(y + 7)), en, font=f(9, "mono"), fill=C["ink3"] + (255,))
            en_w = d.textlength(en, font=f(9, "mono")) / s
            d.text((q(54 + en_w + 8), q(y + 6)), zh, font=f(11), fill=C["ink2"] + (255,))
            zh_w = d.textlength(zh, font=f(11)) / s
            lx = 54 + en_w + 8 + zh_w + 10
            d.line([(q(lx), q(y + 12)), (q(LW - 20), q(y + 12))],
                   fill=C["line"] + (255,), width=max(1, q(1)))

        # 顶栏
        d = ImageDraw.Draw(img)
        d.text((q(20), q(10)), "BCLENS", font=f(22, "display"), fill=C["ink"] + (255,))
        d.text((q(104), q(20)), "QUICK SCAN", font=f(9, "mono"), fill=C["ink3"] + (255,))
        d.line([(q(20), q(44)), (q(LW - 20), q(44))],
               fill=C["line2"] + (255,), width=max(1, q(1)))
        G._chamfer(d, [q(LW - 56), q(10), q(LW - 28), q(38)], q(4),
                   fill=C["card"] + (255,), outline=C["line2"] + (255,), width=max(1, q(1)))
        d.text((q(LW - 42), q(24)), "×", font=f(13, "num"),
               fill=C["ink2"] + (255,), anchor="mm")

        qd = self.quick_data or {}
        conc = qd.get("user_concentration") or {}

        # ---- 01 高频词 ----
        section(56, "01", "WORDS", "高频词")
        panel(20, 84, LW - 40, 116)
        d = ImageDraw.Draw(img)
        words = qd.get("words") or self.words or []
        if not words:
            d.text((q(38), q(120)), "还没有分析结果", font=f(11), fill=C["ink3"] + (255,))
        else:
            x, y = 38, 100
            for w in words[:15]:
                label = str(w.get("word", ""))
                cnt = int(w.get("count") or 0)
                txt = f"{label} {cnt}"
                tw = d.textlength(txt, font=f(11)) / s
                bw = tw + 20
                if x + bw > LW - 38:
                    x = 38
                    y += 30
                G._chamfer(d, [q(x), q(y), q(x + bw), q(y + 24)], q(4),
                           fill=C["card"] + (255,), outline=C["line"] + (255,),
                           width=max(1, q(1)))
                d.text((q(x + 10), q(y + 12)), txt, font=f(11),
                       fill=C["ink2"] + (255,), anchor="lm")
                x += bw + 8

        # ---- 02 评论者分布 ----
        section(214, "02", "USERS", "评论者分布")
        panel(20, 242, LW - 40, 142)
        d = ImageDraw.Draw(img)
        if not conc:
            d.text((q(38), q(280)), "没有可用的统计", font=f(11),
                   fill=C["ink3"] + (255,))
        else:
            def kv(x, y, k, v, vcol=None):
                d.text((q(x), q(y)), k, font=f(10), fill=C["ink3"] + (255,))
                d.text((q(x), q(y + 16)), v, font=f(17, "num" if v.replace(",", "")
                                                       .replace("%", "").replace(".", "")
                                                       .replace("+", "").isdigit() else "ui"),
                       fill=(vcol or C["ink"]) + (255,))

            kv(38, 258, "参与用户", f"{int(conc.get('users') or 0):,}")
            kv(178, 258, "人均", f"{conc.get('avg_per_user') or 0} 条")
            kv(288, 258, "Top 1 用户",
               f"{float(conc.get('top1_share') or 0):.1%}")
            kv(428, 258, "只发 1 条",
               f"{float(conc.get('singleton_share') or 0):.1%}")

            d.line([(q(38), q(322)), (q(LW - 38), q(322))],
                   fill=C["line"] + (255,), width=max(1, q(1)))
            kv(38, 336, "前 10% 用户",
               f"{float(conc.get('top10_share') or 0):.1%}")
            kv(178, 336, "前 20% 用户",
               f"{float(conc.get('top20_share') or 0):.1%}")
            ph = conc.get("peak_hour") or {}
            if ph:
                kv(288, 336, "峰值小时前 20%",
                   f"{float(ph.get('top20_share') or 0):.1%}")
                d.text((q(430), q(336)), f"{ph.get('label') or ''}",
                       font=f(9, "mono"), fill=C["ink3"] + (255,))
                d.text((q(430), q(352)), f"{int(ph.get('users') or 0):,} 人",
                       font=f(9), fill=C["ink3"] + (255,))

        # ---- 03 说明 ----
        section(398, "03", "NOTE", "怎么读")
        d = ImageDraw.Draw(img)
        d.text((q(20), q(424)),
               "整体集中度跨越多天，天然偏低；二八定律只在「同一议题密集爆发」时才有意义。",
               font=f(10), fill=C["ink3"] + (255,))
        d.text((q(20), q(442)),
               "想看是否少数人主导，请对照「峰值小时前 20%」和「整体前 20%」两个数。",
               font=f(10), fill=C["ink3"] + (255,))
        return img

    def _open_quick_scan(self) -> None:
        """简易分析：有结果就开窗，没有就先抓一批数据做轻量统计。"""
        from PIL import ImageTk
        if self.busy:
            self._toast("正在忙，等当前任务结束", "warn")
            return
        if not self.quick_data:
            text = self.query_var.get().strip()
            if not text:
                self._toast("先粘贴 B 站链接或 BV 号，或者直接跑一次分析", "err")
                return
            if _classify_input(text) != "bilibili":
                self._toast("简易分析目前只支持 B 站链接 / BV 号", "err")
                return
            # 不判情绪、不出报告，只抓评论做统计
            self._cancel.clear()
            self._set_busy(True, "简易分析…")
            threading.Thread(target=self._guard_quick,
                             args=(text,), daemon=True).start()
            return
        s = self.scale
        win = tk.Toplevel(self.root)
        win.title("BCLENS_QUICK_DLG")
        win.configure(bg=glass.HEX["bg_top"])
        W, H = int(self.QUICK_W * s), int(self.QUICK_H * s)
        win.overrideredirect(True)
        _sw = ctypes.windll.user32.GetSystemMetrics(0)
        _sh = ctypes.windll.user32.GetSystemMetrics(1)
        win.geometry(f"{W}x{H}+{max(0, (_sw - W) // 2)}+{max(0, (_sh - H) // 2)}")
        win.transient(self.root)
        win.grab_set()
        win.lift()
        win.attributes("-topmost", True)
        win.focus_force()

        canvas = tk.Canvas(win, bg=glass.HEX["bg_top"], highlightthickness=0,
                           bd=0, width=W, height=H)
        canvas.pack(fill="both", expand=True)
        photo = ImageTk.PhotoImage(self._quick_render())
        canvas.create_image(0, 0, image=photo, anchor="nw")
        canvas._photo = photo

        hot = {"close": (self.QUICK_W - 56, 10, self.QUICK_W - 28, 38)}
        drag = {"ox": 0, "oy": 0, "sx": 0, "sy": 0, "moved": False}

        def press(e):
            drag["ox"] = e.x_root - win.winfo_x()
            drag["oy"] = e.y_root - win.winfo_y()
            drag["sx"], drag["sy"] = e.x_root, e.y_root
            drag["moved"] = False

        def move(e):
            if abs(e.x_root - drag["sx"]) + abs(e.y_root - drag["sy"]) > 3:
                drag["moved"] = True
            if drag["moved"]:
                win.geometry(f"+{e.x_root - drag['ox']}+{e.y_root - drag['oy']}")

        def release(e):
            if drag["moved"]:
                return
            x, y = e.x / s, e.y / s
            x1, y1, x2, y2 = hot["close"]
            if x1 <= x <= x2 and y1 <= y <= y2:
                win.destroy()

        canvas.bind("<Button-1>", press)
        canvas.bind("<B1-Motion>", move)
        canvas.bind("<ButtonRelease-1>", release)
        canvas.bind("<Escape>", lambda e: win.destroy())

    def _open_settings(self) -> None:
        from PIL import ImageTk
        s = self.scale
        win = tk.Toplevel(self.root)
        win.title("BCLENS_SETTINGS_DLG")
        win.configure(bg=glass.HEX["bg_top"])
        W, H = int(self.SET_W * s), int(self.SET_H * s)
        win.overrideredirect(True)
        # 无边框窗口不会自动定位，默认落在 (0,0) 正好和主窗口重叠
        _sw = ctypes.windll.user32.GetSystemMetrics(0)
        _sh = ctypes.windll.user32.GetSystemMetrics(1)
        win.geometry(f"{W}x{H}+{max(0, (_sw - W) // 2)}+{max(0, (_sh - H) // 2)}")
        win.transient(self.root)
        win.grab_set()
        win.lift()
        win.attributes("-topmost", True)
        win.focus_force()

        canvas = tk.Canvas(win, bg=glass.HEX["bg_top"], highlightthickness=0,
                           bd=0, width=W, height=H)
        canvas.pack(fill="both", expand=True)
        photo = ImageTk.PhotoImage(self._settings_render())
        canvas.create_image(0, 0, image=photo, anchor="nw")
        canvas._photo = photo

        def at(x, y, w, h, widget):
            canvas.create_window(int(x * s), int(y * s), window=widget,
                                 anchor="nw", width=int(w * s), height=int(h * s))

        def entry(var):
            return tk.Entry(canvas, textvariable=var, bd=0, relief="flat",
                            bg="#fafaf6", fg=glass.HEX["ink"],
                            insertbackground=glass.HEX["accent_text"],
                            font=("Consolas", -int(11 * s)),
                            highlightthickness=max(1, int(s)),
                            highlightbackground=glass.HEX["line"],
                            highlightcolor=glass.HEX["line2"])

        at(150, 98, 330, 30, entry(self.out_var))
        at(150, 198, 400, 30, entry(self.cookie_var))

        spin = tk.Spinbox(canvas, from_=1, to=300, textvariable=self.pages_var,
                          width=5, bd=0, relief="flat", bg="#fafaf6",
                          fg=glass.HEX["ink"], font=("Consolas", -int(11 * s)),
                          buttonbackground="#f2f2ec",
                          highlightthickness=max(1, int(s)),
                          highlightbackground=glass.HEX["line"])
        at(104, 230, 50, 30, spin)

        chk = tk.Checkbutton(canvas, text="", variable=self.replies_var,
                             bg="#f6f6f0", bd=0, activebackground="#f6f6f0",
                             selectcolor="#fafaf6", highlightthickness=0)
        at(162, 232, 22, 22, chk)

        from tkinter import ttk as _ttk
        combo_engine = _ttk.Combobox(
            canvas, textvariable=self.engine_var, state="readonly", width=13,
            values=["rule", "by_class", "blend", "bert", "bert_first"],
            font=("Consolas", -int(11 * s)))
        at(150, 358, 130, 30, combo_engine)

        labels = [config.THRESHOLD_PRESETS[k]["label"]
                  for k in config.THRESHOLD_PRESETS]
        keys = list(config.THRESHOLD_PRESETS)
        combo_preset = _ttk.Combobox(
            canvas, state="readonly", width=18, values=labels,
            font=("Microsoft YaHei UI", -int(10 * s)))
        cur = self.preset_var.get()
        combo_preset.set(config.THRESHOLD_PRESETS.get(cur, {}).get("label", labels[0]))
        combo_preset.bind("<<ComboboxSelected>>", lambda e: self.preset_var.set(
            keys[labels.index(combo_preset.get())]))
        at(150, 456, 170, 30, combo_preset)

        # 楼中楼门槛（仅一级 / ≥3 / ≥6 / 全部）
        _sub_labels = ["仅一级评论", "≥3 条回复", "≥6 条回复", "全部楼中楼"]
        _sub_values = ["999999", "3", "6", "1"]
        combo_sub = _ttk.Combobox(
            canvas, state="readonly", width=12, values=_sub_labels,
            font=("Microsoft YaHei UI", -int(10 * s)))
        _cur = str(self.sub_rcount_var.get() or "1")
        combo_sub.set(_sub_labels[_sub_values.index(_cur)]
                      if _cur in _sub_values else _sub_labels[1])
        combo_sub.bind("<<ComboboxSelected>>", lambda e: self.sub_rcount_var.set(
            _sub_values[_sub_labels.index(combo_sub.get())]))
        at(150, 264, 150, 30, combo_sub)

        def choose() -> None:
            p = filedialog.askdirectory(
                initialdir=self.out_var.get() or str(app_dir()))
            if p:
                self.out_var.set(p)

        def save() -> None:
            self._save_settings()
            win.destroy()
            self._toast("设置已保存", "ok")

        # 热区：浏览 / 选择语料 / 保存 / 关闭
        hot = {
            "browse": (494, 98, 590, 128),
            "pick": (20, 534, 168, 568),
            "save": (self.SET_W - 140, 534, self.SET_W - 20, 568),
            "close": (self.SET_W - 60, 10, self.SET_W - 32, 38),
        }
        actions = {"browse": choose, "pick": self._pick_files,
                   "save": save, "close": win.destroy}

        def click(event):
            x, y = event.x / s, event.y / s
            for name, (x1, y1, x2, y2) in hot.items():
                if x1 <= x <= x2 and y1 <= y <= y2:
                    actions[name]()
                    return

        drag = {"ox": 0, "oy": 0, "sx": 0, "sy": 0, "moved": False}

        def press(event):
            drag["ox"] = event.x_root - win.winfo_x()
            drag["oy"] = event.y_root - win.winfo_y()
            drag["sx"], drag["sy"] = event.x_root, event.y_root
            drag["moved"] = False

        def move(event):
            if abs(event.x_root - drag["sx"]) + abs(event.y_root - drag["sy"]) > 3:
                drag["moved"] = True
            if drag["moved"]:
                win.geometry(f"+{event.x_root - drag['ox']}"
                             f"+{event.y_root - drag['oy']}")

        def release(event):
            if not drag["moved"]:
                click(event)

        canvas.bind("<Button-1>", press)
        canvas.bind("<B1-Motion>", move)
        canvas.bind("<ButtonRelease-1>", release)
        canvas.bind("<Escape>", lambda e: win.destroy())

    def _pick_files(self) -> None:
        paths = filedialog.askopenfilenames(
            title="选择已有语料文件",
            filetypes=[("语料文件", "*.jsonl *.json *.csv *.txt"),
                       ("所有文件", "*.*")])
        if paths:
            self._picked_files = list(paths)
            self.log(f"已选择 {len(paths)} 个本地文件", "ok")


# --------------------------------------------------------------------------
def main() -> int:
    # **顺序很重要**：必须先声明 DPI 感知，再读缩放比。
    # 反过来时，未感知的进程会被系统虚拟化成 96 DPI，GetDpiForSystem 返回 1.0，
    # 结果窗口只有应有的一半大（200% 屏上实测 1000×700 而不是 2000×1400）。
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    scale = system_scale()
    root = tk.Tk()
    try:
        root.tk.call("tk", "scaling", scale * 96.0 / 72.0)
    except tk.TclError:
        pass
    App(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
