"""截取终末地风格主界面（空态 + 有数据态）。"""
from __future__ import annotations

import ctypes
import ctypes.wintypes
import pathlib
import sys
import tkinter as tk

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

ctypes.windll.shcore.SetProcessDpiAwareness(1)
from PIL import ImageGrab                      # noqa: E402

from bclens.gui import App                     # noqa: E402

FILLED = {
    "total": 9371, "roots": 812, "replies": 8559,
    "pos": 1268, "neg": 962, "neu": 7141,
    "pos_ratio": 0.1353, "neg_ratio": 0.1027, "neu_ratio": 0.7620,
    "irony_count": 418, "polarity_index": 0.082,
    "covered": 3288, "coverage": 0.3510,
    "neutral_hit_count": 1628, "neutral_hit_ratio": 0.1737,
    "no_hit_count": 4455, "no_hit_ratio": 0.4754,
    "level_dist": {"extreme": 621, "strong": 1344,
                   "medium": 1802, "mild": 5604},
}


def shot(root: tk.Tk, path: pathlib.Path) -> None:
    root.update_idletasks()
    root.update()
    hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
    r = ctypes.wintypes.RECT()
    ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(r))
    ImageGrab.grab(bbox=(r.left, r.top, r.right, r.bottom)).save(path)
    print("saved", path, (r.right - r.left, r.bottom - r.top))


def main() -> int:
    out = ROOT / "docs" / "gui_endfield.png"
    root = tk.Tk()
    app = App(root)
    app.overview = dict(FILLED)
    app._render()
    root.lift()
    root.attributes("-topmost", True)
    root.after(1200, lambda: (shot(root, out), root.destroy()))
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
