# -*- coding: utf-8 -*-
"""从 Ciron 的正/负例里**统计**出真正的反讽区分特征（而不是靠猜）。

背景
----
反讽模块此前只对着 NTU 语料（Plurk，集中在「很好+遭遇」句式）调参，
结果在 Ciron（微博）上召回只有 7.2%、Comment1000 上 2.5%——
典型的过拟合到单一数据集。

这个脚本做对照统计：把每个 2~4 字片段在正例/负例中的出现率算出来，
按「正例率 − 负例率」排序，得到**真正有区分度**的语言特征。
有了它再改判据，而不是又一次拍脑袋。
"""
from __future__ import annotations

import collections
import pathlib
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "irony_datasets"

#: 标点/表情/数字不参与统计
NOISE = re.compile(r"\[[^\]]{1,10}\]|[^\u4e00-\u9fa5A-Za-z]+")


def load_ciron():
    pos, neg = [], []
    for name in ("train.tsv", "dev.tsv", "test.tsv"):
        f = DATA / "ciron" / name
        if not f.is_file():
            continue
        for line in f.read_text(encoding="utf-8-sig").splitlines():
            parts = line.split("\t")
            if len(parts) < 2 or not parts[1].strip().isdigit():
                continue
            text, lab = parts[0].strip(), int(parts[1].strip())
            if lab == 1:
                neg.append(text)
            elif lab >= 4:
                pos.append(text)
    return pos, neg


def rate_table(pos, neg, n_range=(2, 3, 4)):
    """每个片段的「正例出现率 − 负例出现率」，按差值排序。"""
    pc = collections.Counter()
    nc = collections.Counter()
    for texts, counter in ((pos, pc), (neg, nc)):
        for t in texts:
            clean = NOISE.sub(" ", t)
            seen = set()
            for n in n_range:
                for i in range(len(clean) - n + 1):
                    g = clean[i:i + n].strip()
                    if len(g) == n and not g.isdigit():
                        seen.add(g)
            for g in seen:
                counter[g] += 1
    rows = []
    for g, c in pc.items():
        if c < max(4, len(pos) * 0.01):        # 太罕见不统计
            continue
        pr = c / len(pos)
        nr = nc.get(g, 0) / len(neg)
        rows.append((pr - nr, g, c, nc.get(g, 0)))
    rows.sort(reverse=True)
    return rows


def main() -> int:
    pos, neg = load_ciron()
    print(f"Ciron：正例 {len(pos)} 条、负例 {len(neg)} 条\n")
    rows = rate_table(pos, neg)
    print("=== 反讽倾向最强的片段（正例率 − 负例率）===")
    for diff, g, pc_, nc_ in rows[:25]:
        print(f"  {g:<8} 正例率 {pc_ / len(pos):>6.1%}  负例率 {nc_ / len(neg):>6.1%}"
              f"  差 {diff:>+7.1%}")
    print("\n=== 最『不反讽』的片段（负例率高，用来避免误伤）===")
    for diff, g, pc_, nc_ in rows[-15:]:
        print(f"  {g:<8} 正例率 {pc_ / len(pos):>6.1%}  负例率 {nc_ / len(neg):>6.1%}"
              f"  差 {diff:>+7.1%}")

    # 正例的典型长度与表情使用情况——判定是否该引入结构特征
    import statistics
    lp = [len(t) for t in pos]
    ln = [len(t) for t in neg]
    emoji = re.compile(r"\[[^\]]{1,10}\]|[\U0001F300-\U0001FAFF]")
    print(f"\n=== 结构特征 ===")
    print(f"  正例平均长度 {statistics.mean(lp):.1f} 字（中位 {statistics.median(lp):.0f}）")
    print(f"  负例平均长度 {statistics.mean(ln):.1f} 字（中位 {statistics.median(ln):.0f}）")
    print(f"  正例含表情/emoji 比例 {sum(1 for t in pos if emoji.search(t)) / len(pos):.1%}")
    print(f"  负例含表情/emoji 比例 {sum(1 for t in neg if emoji.search(t)) / len(neg):.1%}")
    print(f"  正例含问号比例 {sum(1 for t in pos if '？' in t or '?' in t) / len(pos):.1%}")
    print(f"  负例含问号比例 {sum(1 for t in neg if '？' in t or '?' in t) / len(neg):.1%}")
    print(f"  正例含引号比例 {sum(1 for t in pos if '“' in t or '”' in t) / len(pos):.1%}")
    print(f"  负例含引号比例 {sum(1 for t in neg if '“' in t or '”' in t) / len(neg):.1%}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
