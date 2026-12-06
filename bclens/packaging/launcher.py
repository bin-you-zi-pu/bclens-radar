"""免安装包的启动器。

编译成一个**无控制台**的小 exe（PyInstaller ``--windowed``），放在包根目录。
双击它 → 找到同目录的 ``pythonw.exe`` → 启动 ``python -m bclens.gui``。

为什么需要它
------------
直接双击 ``.bat`` 时 Windows 必然先开一个 cmd 窗口（bat 由 cmd.exe 执行），
再叠加 PowerShell 与 python.exe 的控制台，会闪出三层黑框。``.vbs`` 虽然也
无窗口，但容易被杀软误报、也没有图标。一个 ``--windowed`` 的 exe 既能做到
零控制台，又能带自定义图标，是三者里体验最好的。

启动失败时必须让用户看见原因：windowed 进程没有控制台，print 会被吞掉，
所以这里用 MessageBox 兜底。
"""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys


def _msgbox(text: str, title: str = "BCLENS") -> None:
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x10)
    except Exception:
        pass


def _base_dir() -> pathlib.Path:
    """exe 所在目录（打包后 sys.executable 就是自己）。"""
    if getattr(sys, "frozen", False):
        return pathlib.Path(sys.executable).resolve().parent
    return pathlib.Path(__file__).resolve().parent.parent


def _find_python(base: pathlib.Path) -> pathlib.Path | None:
    """按优先级找解释器：优先 pythonw（无控制台）。"""
    candidates = [base / "pythonw.exe", base / "python.exe"]
    for sub in ("python", "runtime", "env", "Python312"):
        candidates += [base / sub / "pythonw.exe", base / sub / "python.exe"]
    for p in candidates:
        if p.is_file():
            return p
    return None


def main() -> int:
    base = _base_dir()
    py = _find_python(base)
    if py is None:
        _msgbox("找不到 Python 运行环境。\n\n"
                "请确认 BCLENS.exe 与 pythonw.exe 在同一个文件夹里，"
                "并且是把整个压缩包完整解压出来的。\n\n"
                f"当前目录：{base}")
        return 1

    # bclens 包缺了多半是解压不完整或被杀软隔离
    if not (base / "bclens" / "gui.py").is_file():
        _msgbox("找不到 bclens 程序文件（bclens\\gui.py）。\n\n"
                "通常是解压不完整，或杀毒软件把文件隔离了。\n"
                "请重新完整解压后再试。\n\n"
                f"当前目录：{base}")
        return 1

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    # 便携模式：用户目录可能不存在（比如从 U 盘、或换用户运行）
    home = base / ".home"
    try:
        home.mkdir(exist_ok=True)
    except OSError:
        pass
    env.setdefault("USERPROFILE", str(home))
    env.setdefault("HOME", env["USERPROFILE"])
    env.setdefault("APPDATA", str(home / "AppData"))
    # Tcl/Tk 运行时：不显式指定的话 tkinter 会按 sys.prefix 猜路径，
    # 在便携目录里经常猜不到，直接抛 `Can't find a usable init.tcl`。
    tcl = base / "tcl" / "tcl8.6"
    tk = base / "tcl" / "tk8.6"
    if tcl.is_dir():
        env["TCL_LIBRARY"] = str(tcl)
    if tk.is_dir():
        env["TK_LIBRARY"] = str(tk)
    bert = base / "bclens" / "ml" / "bert"
    if bert.is_dir():
        env["BCLENS_BERT_DIR"] = str(bert)

    flags = 0
    if sys.platform == "win32":
        flags = 0x08000000          # CREATE_NO_WINDOW，双保险

    try:
        proc = subprocess.Popen(
            [str(py), "-m", "bclens.gui"], cwd=str(base), env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, creationflags=flags)
    except Exception as exc:                            # noqa: BLE001
        _msgbox(f"启动失败：{type(exc).__name__}: {exc}")
        return 1

    # 等 2 秒：若立刻退出，说明启动阶段就崩了，把原因呈现出来比静默消失好
    try:
        code = proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        return 0
    if code not in (0, None):
        log = base / ".home" / "startup.log"
        hint = f"\n\n详细日志：{log}" if log.is_file() else ""
        _msgbox(f"程序启动后立即退出（退出码 {code}）。\n"
                "可能是缺少运行库，或 bclens 包不完整。"
                f"{hint}")
        return code
    return 0


if __name__ == "__main__":
    sys.exit(main())
