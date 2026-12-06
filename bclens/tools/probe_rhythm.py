# -*- coding: utf-8 -*-
"""把「节奏」变成可测量的数字：对抗型表达密度 × 阵营分布。

思路
----
情绪判定的瓶颈是标注量（37 条负面），这条路走不通。但"节奏"不是单条评论
的情绪，而是**集体对抗行为**，它的信号不在语义极性里，而在：

1. **对抗型表达密度**——群体指称词（某些群体 / 对面 / 孝子 / 串子…）
   与冲突标记（开盒 / 网暴 / 爆破 / 对对线…）的共现；
2. **阵营分布**——一条评论区里同时被提到的游戏/厂商集合；
3. **时间聚集度**——对抗型评论在时间上的密度峰值。

这三者都**不依赖情感标注**，所以不受 500 条标注的瓶颈限制。
"""
from __future__ import annotations

import collections
import datetime
import glob
import json
import pathlib
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = pathlib.Path(__file__).resolve().parent.parent

GROUP = ["某些群体", "对面", "隔壁", "人家", "你们", "他们", "孝子", "结晶", "串子",
         "黑子", "水军", "开盒", "网暴", "原批", "米孝子", "粥批", "潮批", "仙家军",
         "带师姐", "岁月史书", "黑流", "战斗力", "组织度", "互撕", "对线", "爆破",
         "洗白", "辟谣", "留档", "低龄", "滑坡", "反串", "串麻了"]
GAME = ["原神", "崩坏星穹铁道", "崩铁", "鸣潮", "绝区零", "战双", "碧蓝", "少女前线",
        "幻塔", "三角洲", "第五人格", "逆水寒", "永劫", "王者", "英雄联盟", "明日方舟",
        "终末地", "方舟", "库洛", "鹰角", "米哈游", "腾讯", "叠纸", "深空",
        "大头儿子", "前苏联"]


def load(p: str):
    return [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]


def signal(t: str):
    groups = sum(1 for k in GROUP if k in t)
    factions = {g for g in GAME if g in t}
    # 对抗需要「群体指称」或「同时提到两个阵营」——单提一个游戏名是正常讨论
    return groups + (2 if len(factions) >= 2 else 0), factions


def main() -> int:
    files = [p for p in glob.glob(str(ROOT / "**/*.jsonl"), recursive=True)
             if "_archive" not in p and "_bert_preds" not in p
             and "_fusion" not in p and "_exe" not in p
             and not pathlib.Path(p).name.startswith("_all")]
    rows_out = []
    for p in sorted(files):
        rows = load(p)
        if not rows:
            continue
        bvid = rows[0].get("bvid", "?")
        conflict, factions = [], collections.Counter()
        hours = collections.Counter()
        for r in rows:
            t = (r.get("content") or "").strip()
            if not t:
                continue
            sc, fac = signal(t)
            if sc >= 2:
                conflict.append(r)
            factions.update(fac)
            ts = r.get("ctime")
            if ts:
                hours[datetime.datetime.fromtimestamp(ts).strftime("%m-%d %H")] += 1
        n = len(rows)
        peak_ratio, peak_time = 0.0, "-"
        if hours and conflict:
            peak_time = hours.most_common(1)[0][0]
            ch = collections.Counter(
                datetime.datetime.fromtimestamp(r["ctime"]).strftime("%m-%d %H")
                for r in conflict if r.get("ctime"))
            peak_ratio = ch.get(peak_time, 0) / max(1, hours[peak_time])
        rows_out.append((bvid, n, len(conflict), peak_ratio, peak_time, factions))

    print(f"{'视频':<14}{'条数':>6}{'对抗型':>7}{'占比':>8}{'阵营数':>7}"
          f"{'峰值h对抗占比':>13}   峰值时刻")
    print("-" * 80)
    for bvid, n, c, pr, pt, fa in sorted(rows_out, key=lambda x: -x[2] / max(1, x[1])):
        print(f"{bvid:<14}{n:>6}{c:>7}{c / n:>8.1%}{len(fa):>7}{pr:>13.1%}   {pt}")

    print("\n=== 阵营分布（Top 4 视频）===")
    for bvid, n, c, pr, pt, fa in sorted(rows_out,
                                         key=lambda x: -x[2] / max(1, x[1]))[:4]:
        top = "、".join(f"{k}x{v}" for k, v in fa.most_common(6))
        print(f"  {bvid}: {top}")

    # 对抗型评论的高赞样例：节奏的"火力点"
    print("\n=== 对抗型评论高赞 Top 10（跨全部语料）===")
    pool = []
    for p in sorted(files):
        for r in load(p):
            t = (r.get("content") or "").strip()
            if not t:
                continue
            sc, _ = signal(t)
            if sc >= 2:
                pool.append((r.get("like", 0), r.get("bvid"), t))
    pool.sort(key=lambda x: -x[0])
    for i, (lk, bvid, t) in enumerate(pool[:10], 1):
        print(f"  {i:>2}. 👍{lk:<5}[{bvid}] {t[:62]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
