# -*- coding: utf-8 -*-
"""下载 ToxiCN / STATE-ToxiCN 的**现成中文攻击性与群体对立词典**。

为什么需要
----------
「对抗/节奏」模块的词表（GENERIC_GROUP / CONFLICT_ACTS / ERCIYUAN_SLURS）
全是我手写的启发式。调研发现这两个 ACL 论文仓库里有**人工整理好的词典**：

* ToxiCN（ACL 2023）：`lexicon/{general,LGBT,racism,region,sexism}.json`
  —— 五类群体攻击词，格式 ``{"词": [token_id...]}``
* STATE-ToxiCN（ACL 2025）：`data/annotated lexicon.json`（163KB）
  —— **830 条中文隐式仇恨俚语 + 中文释义**，正好对应「阴阳怪气/隐式攻击」

网络：用 codeload 拉 zip（raw.githubusercontent 在本机超时）。
"""
from __future__ import annotations

import io
import json
import pathlib
import sys
import urllib.request
import zipfile

sys.stdout.reconfigure(encoding="utf-8")
ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "toxic_lexicon"

REPOS = [
    ("DUT-lujunyu/ToxiCN", "toxiCN", ("lexicon/",)),
    ("shenmeyemeifashengguo/STATE-ToxiCN", "state_toxicn", ("lexicon",)),
]


def fetch_zip(repo: str) -> dict:
    last = None
    for br in ("main", "master"):
        url = f"https://codeload.github.com/{repo}/zip/refs/heads/{br}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            raw = urllib.request.urlopen(req, timeout=90).read()
            zf = zipfile.ZipFile(io.BytesIO(raw))
            return {i.filename.split("/", 1)[-1]: zf.read(i)
                    for i in zf.infolist() if not i.is_dir()}
        except Exception as exc:
            last = exc
    print(f"  !! 下载失败 {repo}: {type(last).__name__} {last}")
    return {}


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    saved = 0
    for repo, tag, _hints in REPOS:
        print(f"\n=== {repo} ===")
        files = fetch_zip(repo)
        if not files:
            continue
        print(f"  仓库内 {len(files)} 个文件")
        # 只挑词典类文件（json/txt，路径含 lexicon 或名含 lexicon）
        picked = [k for k in files
                  if ("lexicon" in k.lower() or "dict" in k.lower())
                  and k.lower().endswith((".json", ".txt"))]
        if not picked:
            # 退一步：所有 json 里挑小的（词典通常很小）
            picked = [k for k in files if k.lower().endswith(".json")
                      and len(files[k]) < 400_000][:6]
        for name in picked:
            dest = OUT / tag / name.replace("/", "_")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(files[name])
            saved += 1
            print(f"  已保存 {dest.name:<34}{len(files[name]):>8} B")
            # 立刻看结构：词条数
            try:
                obj = json.loads(files[name].decode("utf-8-sig", "replace"))
                if isinstance(obj, dict):
                    print(f"      结构: dict，{len(obj)} 个键；"
                          f"样例 {list(obj.items())[:2]}")
                elif isinstance(obj, list):
                    print(f"      结构: list，{len(obj)} 项；样例 {obj[:2]}")
            except Exception as exc:
                print(f"      非 JSON 或解析失败（{type(exc).__name__}）")
    print(f"\n共保存 {saved} 个词典文件到 {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
