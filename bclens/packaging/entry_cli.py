"""PyInstaller 命令行版入口。

打包命令见项目根目录的 ``build_exe.py``，不要直接运行本文件。
"""

from __future__ import annotations

import pathlib
import sys

_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bclens.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
