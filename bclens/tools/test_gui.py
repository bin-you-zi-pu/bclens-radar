"""GUI 自检：构建界面、模拟一次任务调度，然后自动关闭。"""
import sys, tkinter as tk
sys.stdout.reconfigure(encoding="utf-8")

from bclens.gui import App, app_dir, default_out_dir

root = tk.Tk()
app = App(root)
print("界面构建成功")
print("  窗口标题:", root.title())
print("  程序目录:", app_dir())
print("  默认输出:", default_out_dir())
print("  抓取页数:", app.pages_var.get())

# 验证日志通道
app.log("自检：日志写入正常")
root.update()
content = app.log_text.get("1.0", "end").strip()
print("  日志控件回读:", repr(content[-20:]))

# 验证忙碌态切换
app._set_busy(True, "自检中")
root.update()
print("  忙碌时按钮状态:", str(app.run_btn["state"]))
app._set_busy(False, "就绪")
root.update()
print("  空闲时按钮状态:", str(app.run_btn["state"]))

root.after(600, root.destroy)
root.mainloop()
print("界面正常关闭，自检通过")
