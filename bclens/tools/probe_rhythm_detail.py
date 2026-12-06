# -*- coding: utf-8 -*-
"""节奏的深度探针：阵营碰撞对 + 对抗爆发窗口。

在 probe_rhythm 的基础上回答两个问题：
1. **在跟谁打**——同一评论区里哪些阵营被反复并提（碰撞对）；
2. **什么时候在打**——对抗型评论在时间上的爆发窗口。
"""
from __future__ import annotations

import collections
import datetime
import glob
import itertools
import json
import pathlib
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = pathlib.Path(__file__).resolve().parent.parent

GAME = ["原神", "崩铁", "鸣潮", "绝区零", "战双", "碧蓝", "幻塔", "三角洲", "逆水寒",
        "永劫", "王者", "英雄联盟", "明日方舟", "终末地", "方舟", "库洛", "鹰角",
        "米哈游", "腾讯", "叠纸", "深空", "大头儿子"]
GROUP = ["某些群体", "对面", "隔壁", "人家", "你们", "他们", "孝子", "结晶", "串子",
         "黑子", "水军", "开盒", "网暴", "原批", "米孝子", "粥批", "潮批", "仙家军",
         "带师姐", "岁月史书", "黑流", "战斗力", "组织度", "互撕", "对线", "爆破",
         "洗白", "辟谣", "留档", "低龄", "滑坡", "反串"]


def load(p):
    return [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]


def factions_of(t):
    return {g for g in GAME if g in t}


def is_conflict(t):
    return sum(1 for k in GROUP if k in t) >= 2 or len(factions_of(t)) >= 2


def main() -> int:
    files = [p for p in glob.glob(str(ROOT / "**/*.jsonl"), recursive=True)
             if "_archive" not in p and "_bert_preds" not in p
             and "_fusion" not in p and "_exe" not in p
             and not pathlib.Path(p).name.startswith("_all")]
    target = "BV1uFh86CEcV"      # 对抗型占比最高的那条
    rows = []
    for p in sorted(files):
        data = load(p)
        if data and data[0].get("bvid") == target:
            rows = data
    if not rows:
        print(f"未找到 {target}")
        return 1

    print(f"=== {target}：{len(rows)} 条 ===")
    pairs = collections.Counter()
    conflict_rows = []
    for r in rows:
        t = (r.get("content") or "").strip()
        if not t:
            continue
        fac = factions_of(t)
        for a, b in itertools.combinations(sorted(fac), 2):
            pairs[(a, b)] += 1
        if is_conflict(t):
            conflict_rows.append(r)

    print("\n--- 阵营碰撞对（被同一条评论并提）---")
    for (a, b), c in pairs.most_common(10):
        print(f"  {a} × {b}: {c} 条")

    print(f"\n--- 对抗爆发窗口（对抗型评论按小时聚合，共 {len(conflict_rows)} 条）---")
    hours = collections.Counter(
        datetime.datetime.fromtimestamp(r["ctime"]).strftime("%m-%d %H")
        for r in conflict_rows if r.get("ctime"))
    for h, c in hours.most_common(8):
        bar = "#" * min(40, c)
        print(f"  {h}  {c:>3} 条  {bar}")

    print("\n--- 爆发窗口内的原话（取对抗最集中的一小时）---")
    if hours:
        top_hour = hours.most_common(1)[0][0]
        picked = [r for r in conflict_rows
                  if r.get("ctime") and datetime.datetime.fromtimestamp(
                      r["ctime"]).strftime("%m-%d %H") == top_hour]
        picked.sort(key=lambda r: -(r.get("like") or 0))
        print(f"  〔{top_hour}〕")
        for r in picked[:8]:
            print(f"    👍{r.get('like', 0):<4} {(r.get('content') or '')[:66]}")

    # 节奏指数：对抗密度 × 阵营多样性 × 时间爆发
    n = len(rows)
    density = len(conflict_rows) / max(1, n)
    diversity = len({g for r in rows for g in factions_of(r.get("content") or "")})
    peak = (hours.most_common(1)[0][1] / max(1, n)) if hours else 0
    print("\n--- 节奏指数（对抗密度 × 阵营多样性 × 峰值爆发）---")
    print(f"  对抗密度 {density:.1%} × 阵营多样性 {diversity} × 峰值爆发 {peak:.1%}"
          f"  → 指数 {density * diversity * peak * 100:.3f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
