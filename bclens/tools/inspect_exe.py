# -*- coding: utf-8 -*-
"""列出 PyInstaller 单文件 exe 里体积最大的条目，用于排查打包膨胀。

PyInstaller 的 onefile 产物是一个 CArchive：末尾有目录偏移与魔数，
每条记录含 (条目头长度, 数据长度, 原始长度, 压缩标志, 类型码, 名称)。
这里直接解析，不依赖任何第三方库。
"""
from __future__ import annotations

import pathlib
import struct
import sys

sys.stdout.reconfigure(encoding="utf-8")

MAGIC = b"MEI\014\013\012\013\016"


def entries(path: pathlib.Path):
    raw = path.read_bytes()
    pos = raw.rfind(MAGIC)
    if pos < 0:
        raise SystemExit("不是有效的 PyInstaller 归档（未找到魔数）")
    # 魔数前 8 字节是目录偏移（大端）
    (cookie_off,) = struct.unpack("!I", raw[pos - 4:pos])
    buf = raw[cookie_off:pos - 4]
    p = 0
    (count,) = struct.unpack("!i", buf[p:p + 4])
    p += 4
    out = []
    for _ in range(count):
        (hlen,) = struct.unpack("!i", buf[p:p + 4])
        p += 4
        head = buf[p:p + hlen]
        p += hlen
        (dlen, ulen, flag, typ) = struct.unpack("!IIIB", head[:13])
        name = head[13:].split(b"\0", 1)[0].decode("utf-8", "replace")
        out.append((ulen, dlen, typ, name))
    return out


def main() -> int:
    target = pathlib.Path(sys.argv[1] if len(sys.argv) > 1
                          else "dist/bclens.exe")
    if not target.is_file():
        print(f"找不到 {target}")
        return 1
    items = entries(target)
    total = sum(u for u, _, _, _ in items)
    print(f"{target}  归档条目 {len(items)} 个，未压缩总量 {total / 1048576:.1f} MB\n")
    print(f"{'原始MB':>8}{'存储MB':>8}  名称")
    print("-" * 74)
    for ulen, dlen, typ, name in sorted(items, reverse=True)[:25]:
        print(f"{ulen / 1048576:>8.2f}{dlen / 1048576:>8.2f}  {name}")

    # 按目录归并，看是哪块占地方
    print("\n按顶层目录归并：")
    groups: dict = {}
    for ulen, _, typ, name in items:
        key = name.split("/")[0] if "/" in name else (
            f"<{'PYZ' if typ == 'z' else 'top-level'}>")
        groups[key] = groups.get(key, 0) + ulen
    for key, size in sorted(groups.items(), key=lambda kv: -kv[1])[:12]:
        print(f"  {size / 1048576:>8.2f} MB  {key}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
