"""GUI 冒烟测试（浅色玻璃版）。

覆盖三类只在运行时才暴露的问题：

1. **控件名与方法名撞车**：实测踩过 ``self.progress`` 既是控件又被当方法调用，
   点「开始分析」直接 ``TypeError: 'Progressbar' object is not callable``。
2. **渲染管线**：``Renderer.render()`` 要能处理「无数据」与「有数据」两种状态，
   并且不能抛异常（它跑在 Tk 主线程里，一崩整个窗口就白屏）。
3. **后台线程接口**：``log`` / ``set_progress`` 只能往队列里投，绝不能碰控件。

界面已改为「PIL 画背景 + Canvas 显示 + 两个真实控件（Entry / Text）」，
所以这里不再断言旧版的 ``progress``、``donut``、``stat_labels`` 等控件。
"""
from __future__ import annotations

import unittest

try:
    import tkinter as tk
    _HAS_TK = True
except Exception:                                   # pragma: no cover
    _HAS_TK = False


@unittest.skipUnless(_HAS_TK, "需要 tkinter")
class TestGuiSmoke(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        try:
            cls.root = tk.Tk()
        except tk.TclError as exc:                  # 无图形环境
            raise unittest.SkipTest(f"无图形环境: {exc}")
        cls.root.withdraw()
        from bclens.gui import App
        cls.app = App(cls.root)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.root.destroy()
        except Exception:
            pass

    # ------------------------------------------------------------------
    def test_widget_attributes_are_not_callable(self):
        """控件属性不能同时是可调用对象。"""
        for name in ("canvas", "entry", "log_text"):
            widget = getattr(self.app, name, None)
            self.assertIsNotNone(widget, f"缺少控件 self.{name}")
            self.assertFalse(callable(widget),
                             f"self.{name} 既是控件又可调用，命名撞车")

    def test_thread_safe_apis_are_callable(self):
        """后台线程要用的接口必须是方法，且只能投队列。"""
        for name in ("set_progress", "log", "_toast", "_poll"):
            self.assertTrue(callable(getattr(self.app, name, None)),
                            f"self.{name} 不是可调用方法")
        before = self.app.log_q.qsize()
        self.app.set_progress(50, "测试")
        self.app.log("测试日志", "info")
        self.assertGreater(self.app.log_q.qsize(), before,
                           "log/set_progress 没有往队列里投消息")

    def test_classify_input(self):
        from bclens.gui import _classify_input
        self.assertEqual(_classify_input("BV16io9YTEqH"), "bilibili")
        self.assertEqual(_classify_input("https://www.bilibili.com/video/BV16io9YTEqH"),
                         "bilibili")
        self.assertEqual(_classify_input("https://b23.tv/abc"), "bilibili")
        self.assertEqual(_classify_input("av12345"), "bilibili")
        self.assertEqual(_classify_input("快乐雪花"), "")
        self.assertEqual(_classify_input(""), "")

    def test_render_empty_and_filled(self):
        """渲染管线：空态与有数据都必须能出图，且尺寸随 DPI 缩放。"""
        empty = self.app.rd.render({"overview": {}, "busy": False})
        self.assertEqual(empty.size, (self.app.rd.W, self.app.rd.H))
        self.assertEqual(empty.mode, "RGB")

        filled = self.app.rd.render({"overview": {
            "total": 9371, "pos": 1268, "neg": 962, "neu": 7141,
            "pos_ratio": 0.1353, "neg_ratio": 0.1027, "neu_ratio": 0.7620,
            "irony_count": 418, "polarity_index": 0.082,
            "covered": 4916, "coverage": 0.5246, "no_hit_count": 4455,
        }, "busy": True})
        self.assertEqual(filled.size, (self.app.rd.W, self.app.rd.H))
        # 有数据 / 无数据必须画出不同结果
        self.assertNotEqual(empty.tobytes(), filled.tobytes())

    def test_render_applies_to_canvas(self):
        """_render 后画布上必须有一张背景图。"""
        self.app.overview = {}
        self.app._render()
        images = [i for i in self.app.canvas.find_all()
                  if self.app.canvas.type(i) == "image"]
        self.assertTrue(images, "画布上没有背景图")

    def test_hotspots_are_inside_window(self):
        """热区必须落在窗口范围内，否则点了没反应。"""
        from bclens import gui
        w, h = gui.glass.DESIGN_W, gui.glass.DESIGN_H
        for name, (x1, y1, x2, y2) in gui.HOT.items():
            self.assertTrue(0 <= x1 < x2 <= w, f"{name} 横向越界: {(x1, x2)}")
            self.assertTrue(0 <= y1 < y2 <= h, f"{name} 纵向越界: {(y1, y2)}")

    def test_poll_drains_queue(self):
        """队列里的消息要被 _poll 消化掉。

        不能用 root.update() 等：_poll 靠 after() 调度，update() 不推进定时器。
        """
        self.app.log("冒烟", "info")
        self.app.set_progress(30, "进行中")
        self.app.log_q.put(("stats", {"total": 1}))
        self.app._poll()
        self.assertEqual(self.app.log_q.qsize(), 0, "队列未清空")

    def test_engine_choices(self):
        """引擎选项要能被设置弹窗里的 OptionMenu 使用。"""
        self.assertIn(self.app.engine_var.get(),
                      ("rule", "by_class", "blend", "bert", "bert_first"))


if __name__ == "__main__":
    unittest.main()
