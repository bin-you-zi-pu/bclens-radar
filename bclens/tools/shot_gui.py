"""把 GUI 渲染成图片，用于在无法肉眼看界面时检查视觉效果。

原理：真实创建窗口 → 等布局稳定 → 用 PIL 抓取窗口区域 → 存 PNG。

用法::

    python tools/shot_gui.py [输出路径] [--tab 设置|运行中|完成]

``--tab`` 可以模拟不同状态（空闲 / 运行中 / 已有结果），
否则只能看到空界面。
"""
from __future__ import annotations

import pathlib
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import tkinter as tk

from bclens.gui import App, _enable_dpi_awareness


def shot(out: pathlib.Path, state: str = "idle") -> None:
    scale = _enable_dpi_awareness()
    root = tk.Tk()
    if scale > 1.0:
        try:
            root.tk.call("tk", "scaling", scale * 96.0 / 72.0)
        except tk.TclError:
            pass
    app = App(root)

    if state == "running":
        app.query_var.set("BV16io9YTEqH")
        app.log_text.insert("end", "开始抓取 B站视频评论\n", "info")
        app.log_text.insert("end", "视频：崩坏：星穹铁道 动画短片\n", "info")
        app.log_text.insert("end", "抓取中… 已获 240 条\n", "info")
        app.log_text.insert("end", "语料已保存：输出/BV16io9YTEqH.jsonl\n", "ok")
        app.log_text.insert("end", "报告已生成\n", "ok")
        app.progress.configure(value=62)
        app.progress_text.configure(text="抓取中… 已获 240 条")
        app._set_busy(True, "抓取中…")
    elif state == "done":
        app.query_var.set("BV16io9YTEqH")
        app._apply_stats({
            "total": 1244, "pos": 135, "neg": 99, "neu": 1010,
            "pos_ratio": 0.108, "neg_ratio": 0.080, "neu_ratio": 0.812,
            "irony_count": 113, "polarity_index": 0.031,
        })
        for line, tag in (
            ("视频：崩坏：星穹铁道 动画短片", "info"),
            ("共抓取 1244 条（请求 108 次）", "info"),
            ("语料已保存：输出/BV16io9YTEqH.jsonl", "ok"),
            ("判定情绪并汇总中…", "info"),
            ("报告已生成：输出/BV16io9YTEqH_报告.html", "ok"),
        ):
            app.log_text.insert("end", line + "\n", tag)
        app.progress.configure(value=100)
        app.progress_text.configure(text="完成")
        app.last_report = pathlib.Path("dummy.html")
        app.open_btn.configure(state="normal")
        app._set_busy(False, "完成")

    root.update_idletasks()
    root.update()
    root.lift()
    root.attributes("-topmost", True)
    root.update()
    time.sleep(0.9)          # 等窗口管理器真正绘制
    root.update()

    from PIL import ImageGrab
    x, y = root.winfo_rootx(), root.winfo_rooty()
    w, h = root.winfo_width(), root.winfo_height()
    # 抓边框外扩一点，避免切掉阴影
    img = ImageGrab.grab(bbox=(x - 8, y - 40, x + w + 8, y + h + 8))
    img.save(out)
    root.destroy()
    print(f"已保存 {out}  ({img.width}x{img.height})")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    state = "idle"
    for a in sys.argv[1:]:
        if a.startswith("--state="):
            state = a.split("=", 1)[1]
    target = pathlib.Path(args[0]) if args else (_ROOT / "docs" / "gui_预览.png")
    target.parent.mkdir(parents=True, exist_ok=True)
    shot(target, state)
