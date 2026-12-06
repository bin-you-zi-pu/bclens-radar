#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地抓取 B 站评论并导出为云端可上传的 JSONL。

云端出口 IP 会被 B 站 412 风控，因此抓取放在本地，分析放到云端：
先用本脚本导出，再把文件拖到网页的 JSONL 入口。

用法：
    python scripts/export_bv_jsonl.py BV1xx411c7mD
    python scripts/export_bv_jsonl.py BV1xx411c7mD BV1yy411c7mE --pages 5 --no-replies
    python scripts/export_bv_jsonl.py BV1xx411c7mD --pages 20 --max-comments 10000
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bclens"))
sys.path.insert(0, str(ROOT / "bclens_web"))

from app import (  # noqa: E402
    MAX_BV_COMMENTS,
    MAX_BV_PAGES,
    comments_to_jsonl,
    fetch_bv_comments,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="本地抓取 B 站评论，导出云端可上传的 JSONL",
    )
    parser.add_argument("bv", nargs="+", help="一个或多个 BV 号")
    parser.add_argument("--pages", type=int, default=MAX_BV_PAGES,
                        help=f"抓取页数（1–{MAX_BV_PAGES}，默认 {MAX_BV_PAGES}）")
    parser.add_argument("--max-comments", type=int, default=MAX_BV_COMMENTS,
                        help=f"最多评论数（50–{MAX_BV_COMMENTS}，默认 {MAX_BV_COMMENTS}）")
    parser.add_argument("--no-replies", action="store_true",
                        help="不展开楼中楼，只导出一级评论")
    parser.add_argument("--budget", type=float, default=210.0,
                        help="单个视频的抓取总预算秒数，默认 210")
    parser.add_argument("--out-dir", default="exports",
                        help="导出目录，默认 exports/")
    args = parser.parse_args()

    pages = max(1, min(MAX_BV_PAGES, args.pages))
    max_comments = max(50, min(MAX_BV_COMMENTS, args.max_comments))
    include_replies = not args.no_replies
    out_dir = Path(args.out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    succeeded = 0
    for raw_bv in args.bv:
        bv = raw_bv.strip()
        print(f"[fetch] {bv} · {pages} 页 · "
              f"{'含楼中楼' if include_replies else '仅一级评论'} · "
              f"上限 {max_comments} 条", flush=True)
        started = time.time()
        try:
            comments, title, info = fetch_bv_comments(
                bv, pages, include_replies, max_comments,
                budget_seconds=args.budget,
            )
        except Exception as exc:  # noqa: BLE001 - 单个失败不影响批量
            print(f"[fail] {bv}：{exc}", flush=True)
            continue
        elapsed = time.time() - started
        if not comments:
            detail = info.get("error") or "没有抓到评论"
            print(f"[fail] {bv}：{detail}（{elapsed:.1f}s）", flush=True)
            continue

        content = comments_to_jsonl(comments, bv, title)
        path = out_dir / f"bclens-{bv}-{pages}p-{len(comments)}.jsonl"
        path.write_text(content + "\n", encoding="utf-8")
        succeeded += 1
        print(f"[ok] {bv} · {len(comments)} 条 · {elapsed:.1f}s", flush=True)
        if title:
            print(f"     {title}", flush=True)
        print(f"     -> {path}", flush=True)
        if info.get("timed_out"):
            print(f"     ! 达到 {info['budget_seconds']} 秒预算，只导出了已抓到的部分",
                  flush=True)
        if info.get("sub_roots_skipped"):
            print(f"     ! 楼中楼只展开了 {info['sub_roots_expanded']} 条根评论，"
                  f"{info['sub_roots_skipped']} 条未展开", flush=True)
        if info.get("error"):
            print(f"     ! 抓取中断：{info['error']}", flush=True)

    if not succeeded:
        print("没有导出任何文件。", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\n已停止。", file=sys.stderr)
        raise SystemExit(130)
