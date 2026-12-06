# -*- coding: utf-8 -*-
"""被讨论对象抽取 v4：**词性过滤 + 词边界统计 + 评价语境加权**（零领域词表）。

前三版失败的原因
----------------
* v1 正则（书名号/@/身份后缀）：语料里几乎不写书名号，实体是裸写的；
  身份后缀又切错边界（「那制作组最少」→「那制作」）。
* v2 新词发现：找得到高频短语，但分不出普通名词（系统/申请/录取）与专名。
* v3 任意片段统计：频次与邻接多样性够了，但把功能词、语气词也算进来
  （「就是」「一个」「直接」「啊啊啊啊」），因为没有词性约束。

v4 的做法
---------
1. **词性过滤**：只留名词性词（n/nr/ns/nt/nz/nw/vn），动词、副词、语气词
   自然出局；
2. **词边界多样性**：真专名的左右邻接词多样，切错的片段邻接单一；
3. **评价语境占比**：被讨论对象是评论攻击/赞美的目标，其所在句子含情感
   词的比例更高；
4. 合并相邻名词短语（「生」「鸡蛋」→「生鸡蛋」）；
5. 抽不出来就留空，**不硬塞**——这是它比领域实体表可靠的地方。
"""
from __future__ import annotations

import collections
import glob
import html
import json
import pathlib
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bclens.analysis.pipeline import default_engine  # noqa: E402
from bclens.nlp.lexicon import load_default_lexicon   # noqa: E402

#: 允许的词性（名词性）
NOUN_POS = ("n", "nr", "ns", "nt", "nz", "nw", "vn", "j", "l")
MIN_FREQ = 4
MIN_NEIGHBOR = 5
MIN_EVAL_RATIO = 0.30


def load(p):
    return [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]


def tokenize(texts):
    """按词性过滤后的名词序列（同时给出评语句子标记）。"""
    import jieba.posseg as pseg

    docs = []
    for t in texts:
        toks = [(w, f) for w, f in pseg.cut(t) if f in NOUN_POS and len(w) >= 2]
        docs.append(toks)
    return docs


def analyze_corpus(texts, known, sentiment_terms):
    docs = tokenize(texts)
    freq = collections.Counter()
    left = collections.defaultdict(set)
    right = collections.defaultdict(set)
    eval_hit = collections.Counter()

    for t, toks in zip(texts, docs):
        has_sent = any(w in t for w in sentiment_terms)
        # 单个名词 + 相邻名词合并成短语（「生」+「鸡蛋」）
        seq = [w for w, _ in toks]
        grams = list(seq)
        for i in range(len(seq) - 1):
            grams.append(seq[i] + seq[i + 1])
        for i in range(len(seq) - 2):
            grams.append(seq[i] + seq[i + 1] + seq[i + 2])
        for g in set(grams):
            if len(g) < 2 or g in known:
                continue
            freq[g] += 1
            if has_sent:
                eval_hit[g] += 1
        # 邻接：取短语在原句中的前后字符
        for g in set(grams):
            idx = t.find(g)
            if idx > 0:
                left[g].add(t[idx - 1])
            if idx >= 0 and idx + len(g) < len(t):
                right[g].add(t[idx + len(g)])

    rows = []
    for g, f in freq.items():
        if f < MIN_FREQ:
            continue
        nb = len(left[g]) + len(right[g])
        if nb < MIN_NEIGHBOR:
            continue
        ratio = eval_hit[g] / f
        if ratio < MIN_EVAL_RATIO:
            continue
        score = f * (nb ** 0.5) * ratio * (1 + 0.15 * (len(g) - 2))
        rows.append((score, g, f, nb, ratio))
    rows.sort(reverse=True)

    picked, seen = [], []
    for row in rows:
        g = row[1]
        if any(g in s for s in seen):      # 长短语优先，短的重叠项丢掉
            continue
        picked.append(row)
        seen.append(g)
    return picked


def main() -> int:
    lex = load_default_lexicon()
    known = {e.term for e in lex.entries}
    known |= {v for e in lex.entries for v in (getattr(e, "variants", None) or [])}
    sentiment_terms = {e.term for e in lex.entries
                       if abs(getattr(e, "polarity", 0) or 0) > 0}

    for p in sorted(glob.glob(str(ROOT / "data/new/*.jsonl"))):
        rows = load(p)
        if not rows:
            continue
        bvid = rows[0].get("bvid", pathlib.Path(p).stem)
        texts = [html.unescape((r.get("content") or "").strip()) for r in rows]
        texts = [t for t in texts if t]
        picked = analyze_corpus(texts, known, sentiment_terms)
        print(f"\n{'=' * 84}")
        print(f"{bvid}  {len(texts)} 条  →  被讨论对象 Top 15（零领域词表）")
        print(f"{'=' * 84}")
        print(f"  {'对象':<16}{'频次':>5}{'邻接多样性':>11}{'评价语境':>10}   样例行")
        print("  " + "-" * 80)
        for score, g, f, nb, ratio in picked[:15]:
            sample = next((t for t in texts if g in t), "")[:38]
            print(f"  {g:<16}{f:>5}{nb:>11}{ratio:>10.0%}   {sample}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
