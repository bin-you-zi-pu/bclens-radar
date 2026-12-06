"""验证打包后的 GUI exe 能正常启动（启动 → 存活检查 → 关闭）。"""
import subprocess
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

exe = Path("dist/bclens-gui.exe").resolve()
if not exe.is_file():
    print("找不到", exe)
    sys.exit(1)

print("启动", exe.name, "…")
proc = subprocess.Popen([str(exe)], cwd=str(exe.parent))
time.sleep(6)

if proc.poll() is None:
    print("  GUI 进程存活（PID %d）→ 启动成功，未崩溃" % proc.pid)
    proc.terminate()
    try:
        proc.wait(timeout=8)
        print("  已正常关闭")
    except subprocess.TimeoutExpired:
        proc.kill()
        print("  强制结束")
    code = 0
else:
    print("  !! 进程已退出，退出码 =", proc.returncode)
    print("     说明 GUI 启动失败，需要查看是否有缺失依赖")
    code = 1

# exe 同级应自动创建「输出」目录
out = exe.parent / "输出"
print("输出目录:", "已创建" if out.is_dir() else "未创建（仅首次运行任务时创建，属正常）")
sys.exit(code)
