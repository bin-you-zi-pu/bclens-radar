# -*- coding: utf-8 -*-
"""被讨论对象（实体）抽取 v3：词边界统计 + 评价语境加权。

为什么前面两版都失败
--------------------
* v1 正则（书名号 / @ / 身份后缀）：这些语料里**几乎没有书名号**，
  实体是裸写的（「远光84」「此间少年」）；「XX党/XX组」又切错边界
  （「那制作组最少」→ 抽出「那制作」）。
* v2 新词发现：能找出高频短语，但分不出「游戏/系统/申请/录取」这类
  普通名词与真正的专名，排序也不对。

v3 的判据
---------
1. **词边界统计**：真专名的左右邻接词是**多样**的（「远光84」左可接
   「玩/骂/改」，右可接「的/又/在」），而切错的片段邻接词单一；
2. **评价语境加权**：被讨论对象才是评论的攻击/赞美目标，所以候选词
   所在句子里有情感词的比例更高。「系统」「申请」这类泛化词不具备；
3. 剔除情感词、功能词，且**抽不出来就留空**——不硬塞。
"""
from __future__ import annotations

import collections
import glob
import html
import json
import pathlib
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bclens.analysis.pipeline import default_engine  # noqa: E402
from bclens.nlp.lexicon import load_default_lexicon   # noqa: E402

MIN_FREQ = 4          # 至少出现这么多次才有统计意义
MIN_NEIGHBOR = 6      # 左右邻接词种类数下限（多样 = 像专名）
MIN_EVAL_RATIO = 0.35  # 出现在「有情感词句子」里的比例下限


def load(p):
    return [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]


def candidates(texts, known, sentiment_terms):
    """滑窗统计 2~6 字片段的频次、邻接多样性与评价语境占比。"""
    freq = collections.Counter()
    left = collections.defaultdict(set)
    right = collections.defaultdict(set)
    eval_hit = collections.Counter()
    stem_hit = collections.Counter()

    for t in texts:
        has_sentiment = any(w in t for w in sentiment_terms)
        for n in range(2, 7):
            for i in range(len(t) - n + 1):
                g = t[i:i + n]
                if not re.fullmatch(r"[\u4e00-\u9fa5A-Za-z0-9]+", g):
                    continue
                if g[0].isdigit() or g[-1].isdigit():
                    continue
                freq[g] += 1
                if i:
                    left[g].add(t[i - 1])
                if i + n < len(t):
                    right[g].add(t[i + n])
                if has_sentiment:
                    eval_hit[g] += 1

    out = []
    for g, f in freq.items():
        if f < MIN_FREQ or g in known or len(g) < 2:
            continue
        nb = len(left[g]) + len(right[g])
        if nb < MIN_NEIGHBOR:
            continue
        ratio = eval_hit[g] / f
        if ratio < MIN_EVAL_RATIO:
            continue
        # 得分：频次 × 邻接多样性 × 评价语境占比，长度轻微加成
        score = f * (nb ** 0.5) * ratio * (1 + 0.1 * (len(g) - 2))
        out.append((score, g, f, nb, ratio))
    out.sort(reverse=True)
    # 去重：若长串包含已选短串且频次接近，只保留长的
    picked, seen = [], []
    for score, g, f, nb, ratio in out:
        if any(g in s and freq[s] >= f * 0.8 for s in seen):
            continue
        picked.append((score, g, f, nb, ratio))
        seen.append(g)
    return picked


def main() -> int:
    lex = load_default_lexicon()
    known = {e.term for e in lex.entries}
    known |= {v for e in lex.entries for v in getattr(e, "variants", []) or []}
    sentiment_terms = {e.term for e in lex.entries
                       if abs(getattr(e, "polarity", 0) or 0) > 0}

    for p in sorted(glob.glob(str(ROOT / "data/new/*.jsonl"))):
        rows = load(p)
        if not rows:
            continue
        bvid = rows[0].get("bvid", pathlib.Path(p).stem)
        texts = [html.unescape((r.get("content") or "").strip()) for r in rows]
        texts = [t for t in texts if t]

        picked = candidates(texts, known, sentiment_terms)
        print(f"\n{'=' * 82}")
        print(f"{bvid}  {len(texts)} 条  →  被讨论对象候选 Top 15（无领域词表）")
        print(f"{'=' * 82}")
        print(f"  {'候选':<16}{'频次':>5}{'邻接多样性':>11}{'评价语境':>10}   样例行")
        for score, g, f, nb, ratio in picked[:15]:
            sample = next((t for t in texts if g in t), "")[:40]
            print(f"  {g:<16}{f:>5}{nb:>11}{ratio:>10.0%}   {sample}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
