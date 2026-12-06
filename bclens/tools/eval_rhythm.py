# -*- coding: utf-8 -*-
"""对全部语料算节奏指数并排名。

用法::

    python tools/eval_rhythm.py                 # 排名表
    python tools/eval_rhythm.py --detail BV1uFh86CEcV   # 看某个语料的细节
    python tools/eval_rhythm.py --json out.json # 导出完整结果
"""
from __future__ import annotations

import argparse
import glob
import json
import pathlib
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bclens.analysis.rhythm import analyze_rhythm   # noqa: E402


def load(p: str):
    from bclens.store.corpus import load_corpus
    try:
        return load_corpus(p)
    except Exception:
        return []


def corpus_files() -> list:
    out = []
    for p in glob.glob(str(ROOT / "**/*.jsonl"), recursive=True):
        name = pathlib.Path(p).name
        if any(k in p for k in ("_archive", "_bert_preds", "_fusion", "_exe")):
            continue
        if name.startswith("_all"):
            continue
        out.append(p)
    return sorted(out)


def main() -> int:
    ap = argparse.ArgumentParser(description="节奏指数排名")
    ap.add_argument("--detail", default="", help="打印某个视频的完整细节")
    ap.add_argument("--json", default="", help="导出完整结果为 JSON")
    ap.add_argument("--top", type=int, default=8, help="细节里的样例条数")
    args = ap.parse_args()

    reports = []
    for p in corpus_files():
        comments = load(p)
        if not comments:
            continue
        bvid = getattr(comments[0], "bvid", "") or pathlib.Path(p).stem
        rep = analyze_rhythm(comments)
        if rep.total:
            reports.append((bvid, p, rep))

    if not reports:
        print("没有找到可用语料。")
        return 1

    print(f"语料文件 {len(reports)} 个\n")
    print(f"{'视频':<14}{'条数':>6}{'对抗型':>7}{'占比':>7}{'阵营':>5}"
          f"{'爆发':>7}{'峰值倍数':>9}{'指数':>8}   判定")
    print("-" * 84)
    for bvid, _, r in sorted(reports, key=lambda x: -x[2].index):
        print(f"{bvid:<14}{r.total:>6}{r.conflict_count:>7}{r.density:>7.1%}"
              f"{r.diversity:>5}{r.burst:>7.1%}{r.peak_lift:>9.1f}{r.index:>8.2f}"
              f"   {r.level}")
    print("-" * 84)

    for bvid, _, r in sorted(reports, key=lambda x: -x[2].index)[:3]:
        print(f"\n=== {bvid}（指数 {r.index:.2f}，{r.level}）===")
        for line in r.summary_lines():
            print("  " + line)
        if r.opponent_pairs:
            print("  对手盘    : " + "、".join(
                f"{p['a']}×{p['b']}({p['count']})" for p in r.opponent_pairs[:5]))
        if r.samples:
            print("  火力点原话:")
            for s in r.samples[:4]:
                print(f"    👍{s['like']:<5}〔{s['hour']}〕{s['text'][:54]}")

    if args.detail:
        for bvid, _, r in reports:
            if bvid != args.detail:
                continue
            print(f"\n{'=' * 70}\n{bvid} 完整时间线（对抗占比 Top 12 小时）\n{'=' * 70}")
            tl = sorted(r.timeline, key=lambda d: -d["conflict"])[:12]
            for d in tl:
                bar = "#" * min(40, d["conflict"] * 2)
                print(f"  {d['t']}  共 {d['total']:>4} 条 / 对抗 {d['conflict']:>3}"
                      f"  {d['ratio']:>6.1%}  {bar}")
            print(f"\n  阵营提及：")
            for name, cnt in list(r.factions.items())[:10]:
                print(f"    {name}: {cnt}")
            print(f"\n  全部样例（Top {args.top}）：")
            for s in r.samples[:args.top]:
                print(f"    👍{s['like']:<5}〔{s['hour']}〕{s['text'][:60]}")

    if args.json:
        out = pathlib.Path(args.json)
        if not out.is_absolute():
            out = ROOT / out
        out.write_text(json.dumps(
            {bvid: r.to_dict() for bvid, _, r in reports},
            ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\n完整结果 -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
