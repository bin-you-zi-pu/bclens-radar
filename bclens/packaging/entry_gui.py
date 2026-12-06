"""PyInstaller 图形界面版入口。

打包命令见项目根目录的 ``build_exe.py``，不要直接运行本文件。
"""

from __future__ import annotations

import pathlib
import sys

# 让 PyInstaller 的静态分析能找到 bclens 包（本文件在 packaging/ 子目录里）
_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bclens.gui import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
