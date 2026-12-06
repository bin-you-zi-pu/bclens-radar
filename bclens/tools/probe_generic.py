# -*- coding: utf-8 -*-
"""看非二游语料里的「对抗」到底长什么样。

目的：确认现有 rhythm 模块的对抗词表（原批/粥批/仙家军…）在一般视频上
是否失效，并找出通用的对抗形态。
"""
from __future__ import annotations

import collections
import glob
import json
import pathlib
import random
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = pathlib.Path(__file__).resolve().parent.parent

# 二游专属（现有词表）
ERCIYUAN = ["原批", "米孝子", "粥批", "潮批", "仙家军", "带师姐", "岁月史书",
            "明日方舟", "终末地", "原神", "崩铁", "鸣潮", "鹰角", "米哈游", "库洛"]
# 通用对抗形态（跨领域）
GENERIC = {
    "群体标签": ["粉丝", "黑子", "路人", "水军", "饭圈", "原作党", "原著党",
                 "情怀党", "老观众", "新观众", "营销号", "键盘侠", "杠精",
                 "孝子", "结晶", "脑残粉", "nc粉", "梦女", "唯粉"],
    "对立指称": ["你们", "他们", "我们", "对面", "某些人", "有些人", "楼上",
                 "楼下", "弹幕", "评论区"],
    "冲突动词": ["洗白", "带节奏", "对线", "互撕", "开撕", "撕逼", "碰瓷",
                 "阴阳", "杠", "喷", "骂", "举报", "拉黑", "取关", "避雷"],
    "立场表达": ["踩一捧一", "拉踩", "捧", "踩", "尬吹", "尬黑", "吹爆",
                 "过誉", "名不副实", "德不配位", "洗地"],
    "地域性别等": ["地域黑", "地图炮", "性别对立", "男拳", "女拳", "小仙女"],
}


def load(p):
    return [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]


def main() -> int:
    files = [p for p in glob.glob(str(ROOT / "**/*.jsonl"), recursive=True)
             if not any(k in p for k in ("_archive", "_bert_preds", "_fusion", "_exe"))
             and not pathlib.Path(p).name.startswith("_all")]
    print("=== 各语料：二游词 vs 通用对抗词 的命中率 ===\n")
    print(f"{'视频':<14}{'条数':>6}{'二游词命中':>11}{'通用对抗词命中':>14}   备注")
    print("-" * 72)
    detail = {}
    for p in sorted(files):
        rows = load(p)
        if not rows:
            continue
        bvid = rows[0].get("bvid", "?")
        erci = sum(1 for r in rows if any(k in (r.get("content") or "") for k in ERCIYUAN))
        gen = 0
        hit_kinds = collections.Counter()
        for r in rows:
            t = r.get("content") or ""
            kinds = [k for k, ws in GENERIC.items() if any(w in t for w in ws)]
            if len(kinds) >= 2 or any(w in t for k in ("冲突动词", "立场表达")
                                     for w in GENERIC[k]):
                gen += 1
            hit_kinds.update(kinds)
        detail[bvid] = (rows, hit_kinds)
        n = len(rows)
        print(f"{bvid:<14}{n:>6}{erci / n:>11.1%}{gen / n:>14.1%}"
              f"   {'二游视频' if erci / n > 0.2 else '非二游'}")

    # 非二游语料里，通用对抗词都命中了什么
    print("\n=== 非二游语料的通用对抗词分布 ===")
    for bvid, (rows, kinds) in detail.items():
        erci_ratio = sum(1 for r in rows
                         if any(k in (r.get("content") or "") for k in ERCIYUAN)) / max(1, len(rows))
        if erci_ratio > 0.2:
            continue
        top = "、".join(f"{k}×{v}" for k, v in kinds.most_common())
        print(f"  {bvid}: {top or '（无命中）'}")

    # 找一条非二游语料，看看含通用对抗词的原话
    print("\n=== 非二游语料中含「通用对抗词」的原话（各取 5 条）===")
    for bvid, (rows, _) in detail.items():
        erci_ratio = sum(1 for r in rows
                         if any(k in (r.get("content") or "") for k in ERCIYUAN)) / max(1, len(rows))
        if erci_ratio > 0.2:
            continue
        picked = []
        for r in rows:
            t = (r.get("content") or "").strip()
            if not t:
                continue
            hits = [w for k, ws in GENERIC.items() for w in ws if w in t]
            if hits:
                picked.append((r.get("like", 0), hits[:3], t))
        picked.sort(key=lambda x: -x[0])
        if not picked:
            continue
        print(f"\n  --- {bvid}（命中 {len(picked)} 条）---")
        for lk, hits, t in picked[:5]:
            print(f"    👍{lk:<5}[{'/'.join(hits)}] {t[:58]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
