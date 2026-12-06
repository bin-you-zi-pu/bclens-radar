# -*- coding: utf-8 -*-
"""下载中文讽刺/反讽标注数据集（调研报告给出的两个可用来源）。

为什么需要它们
--------------
项目现有的 NTU Irony Corpus 是**纯正例**（1005 条全部确认是反讽），
所以只能量"覆盖率"，量不出"误伤率"——这是反讽模块一直只有单边指标的根本原因。

这两个数据集带**负例与分级标注**，正好补上：

* **Ciron**（LREC 2020）：微博 8766 条，**5 级**标注
  （1=不反讽 … 5=强反讽），Fleiss' Kappa 0.470；
* **Comment1000**（SinoSarcasmClassifier）：17028 条，人工标注，
  **emoji 版与纯文本版分开**，且带作者跑好的 SnowNLP 基线分。

网络说明：本机 `raw.githubusercontent.com` / `github.com` 超时，
但 `codeload.github.com`（仓库 zip）与 `cdn.jsdelivr.net` 可用。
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
OUT = ROOT / "data" / "irony_datasets"

SOURCES = [
    {
        "name": "ciron",
        "repo": "Christainx/Dataset_Chinese_Ciron",
        "files": ["train.tsv", "dev.tsv", "test.tsv"],
    },
    {
        "name": "comment1000",
        "repo": "LIUZIPEI-RYUSHIHAI/comment1000",
        "files": ["1000_for_test.csv", "emoji_comments.csv", "puretext_comments.csv"],
    },
]


def fetch_zip(repo: str, branch: str = "main") -> dict:
    """下载仓库 zip 并返回 {文件名: bytes}。main 失败时试 master。"""
    last = None
    for br in (branch, "master"):
        url = f"https://codeload.github.com/{repo}/zip/refs/heads/{br}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            raw = urllib.request.urlopen(req, timeout=60).read()
            zf = zipfile.ZipFile(io.BytesIO(raw))
            out = {}
            for info in zf.infolist():
                if info.is_dir():
                    continue
                name = info.filename.split("/", 1)[-1]
                out[name] = zf.read(info)
            return out
        except Exception as exc:                      # 换分支再试
            last = exc
    raise SystemExit(f"下载失败 {repo}: {last}")


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    for src in SOURCES:
        print(f"\n=== {src['name']}  ({src['repo']}) ===")
        try:
            files = fetch_zip(src["repo"])
        except SystemExit as exc:
            print(f"  {exc}")
            continue
        print(f"  仓库内文件 {len(files)} 个")
        for want in src["files"]:
            data = files.get(want)
            if data is None:
                # 有的仓库文件在子目录里，做一次后缀匹配
                for k, v in files.items():
                    if k.endswith(want):
                        data, want = v, k
                        break
            if data is None:
                print(f"  !! 未找到 {want}")
                continue
            dest = OUT / src["name"] / want
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            # 立刻看格式：行数、前两行、编码
            text = data.decode("utf-8-sig", "replace")
            lines = [l for l in text.splitlines() if l.strip()]
            print(f"  {want:<24}{len(data):>8} B  {len(lines):>6} 行")
            for l in lines[:2]:
                print(f"      样例: {l[:100]}")

    # 汇总：把 Ciron 的正负例分布算出来，确认能当二分类基准
    print(f"\n{'=' * 66}\n可用于反讽评测的正/负例统计\n{'=' * 66}")
    for f in sorted((OUT / "ciron").glob("*.tsv")):
        dist = {}
        for line in f.read_text(encoding="utf-8-sig").splitlines():
            parts = line.split("\t")
            if len(parts) >= 2 and parts[1].strip().isdigit():
                dist[parts[1].strip()] = dist.get(parts[1].strip(), 0) + 1
        print(f"  {f.name}: 标签分布 {dict(sorted(dist.items()))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
