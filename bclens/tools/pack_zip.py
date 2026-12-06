"""把便携目录封成一个「解压即用」的 zip，并输出 SHA256。

为什么不要顶层目录
------------------
用户拿到 zip 后通常是「右键 → 解压到当前文件夹」。若压缩包里还套一层
`bclens-portable/`，解压出来就是一坨散落文件 + 一个文件夹，容易找不到入口。
这里直接把包内文件写在 zip 根，用户解压到 `D:\\BCLENS` 就是最终结构。

压缩参数
--------
``compresslevel=6`` 在体积与时间之间取平衡；包内大头是 torch/scipy 的
DLL（本身已压缩过，再压收益很小）和模型 safetensors（同理），
所以压缩比不会很夸张，1.6 GB 大约能到 700~800 MB。
"""
from __future__ import annotations

import hashlib
import pathlib
import sys
import time
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "portable" / "bclens-portable"
OUT = ROOT / "portable" / "bclens-portable-解压即用.zip"


def main() -> int:
    if not SRC.is_dir():
        print(f"源目录不存在：{SRC}")
        return 1
    files = [p for p in SRC.rglob("*") if p.is_file()]
    total = sum(p.stat().st_size for p in files)
    print(f"源：{SRC}")
    print(f"  {len(files)} 个文件，{total / 1048576:.0f} MB（未压缩）")

    if OUT.exists():
        OUT.unlink()
    t0 = time.time()
    written = 0
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED,
                         compresslevel=6, allowZip64=True) as zf:
        for i, p in enumerate(files, 1):
            zf.write(p, p.relative_to(SRC).as_posix())
            written += 1
            if i % 5000 == 0:
                pct = i / len(files) * 100
                print(f"  进度 {pct:5.1f}%  {i}/{len(files)}", flush=True)

    size = OUT.stat().st_size
    print(f"\n压缩完成：{OUT.name}")
    print(f"  {size / 1048576:.1f} MB（压缩自 {total / 1048576:.0f} MB，"
          f"{size / max(total, 1):.0%}）")
    print(f"  耗时 {time.time() - t0:.0f} 秒")

    h = hashlib.sha256()
    with OUT.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    print(f"  SHA256 {h.hexdigest().upper()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
