"""深挖「有命中却判中性」的 2767 条——这是流程里最大的一块漏损。

三种可能：
A. 正负抵消（褒贬并存）→ 判中性本来就对，不是 bug；
B. 命中的是低权重词（「有点」「可能」这类程度词被误当情感词）→ 权重有问题；
C. 分数被压平（tanh 饱和尺度过大）→ 归一化有问题。

用数据区分，而不是猜。
"""
from __future__ import annotations

import collections
import json
import pathlib
import statistics
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def main() -> int:
    from bclens.models import Comment
    from bclens.nlp.lexicon import load_default_lexicon
    from bclens.nlp.sentiment import SentimentEngine
    from bclens.nlp.tokenizer import build_default_tokenizer

    rows = []
    for line in (ROOT / "_all_labeled.jsonl").open(encoding="utf-8"):
        line = line.strip()
        if line:
            rows.append(Comment.from_dict(json.loads(line)))

    tk = build_default_tokenizer()
    eng = SentimentEngine(lexicon=load_default_lexicon(), tokenizer=tk)
    res = []
    for c in rows:
        t = (c.content or "").strip()
        if t:
            res.append((c, eng.analyze(t)))

    hit_neu = [(c, r) for c, r in res if r.hits and r.label == "neu"]
    print(f"有命中却判中性：{len(hit_neu)} 条\n")

    # A. mixed 占比
    mixed = sum(1 for _, r in hit_neu if r.mixed)
    print("=== A) 是否正负抵消 ===")
    print(f"  mixed（褒贬并存）{mixed} 条 = {mixed/len(hit_neu):.1%}")
    print(f"  非 mixed {len(hit_neu)-mixed} 条 = {1-mixed/len(hit_neu):.1%}")

    # B. 命中词条的构成
    term_cnt = collections.Counter()
    for _, r in hit_neu:
        for h in r.hits:
            term_cnt[h.term] += 1
    print("\n=== B) 命中最多的词条（有命中却判中性的那些）===")
    for t, n in term_cnt.most_common(20):
        print(f"  {n:>4}  {t}")

    # C. 分数分布
    norms = [r.normalized for _, r in hit_neu]
    absn = [abs(x) for x in norms]
    print("\n=== C) 归一化分数 ===")
    print(f"  中位 |score| = {statistics.median(absn):.4f}")
    for th in (0.02, 0.05, 0.08, 0.105, 0.15):
        n = sum(1 for x in absn if x < th)
        print(f"  |score| < {th:.3f} 的占 {n/len(absn):.1%}")
    # 只靠一个词支撑的比例
    one = sum(1 for _, r in hit_neu if len(r.hits) == 1)
    print(f"\n  只命中 1 个词条的：{one} 条 = {one/len(hit_neu):.1%}")

    # D. 单个词条、且分很低的样本（最可疑：词条权重不足）
    weak = [(c, r) for c, r in hit_neu
            if len(r.hits) == 1 and abs(r.normalized) < 0.05]
    print(f"\n=== D) 只靠 1 个词且 |score|<0.05：{len(weak)} 条 "
          f"（{len(weak)/len(hit_neu):.1%}）===")
    for c, r in weak[:15]:
        h = r.hits[0]
        print(f"  [{h.term}] contrib={h.contribution:+.3f} "
              f"norm={r.normalized:+.3f}  {(c.content or '')[:44]}")

    # E. 这些评论如果强行按符号判，会变成什么
    if hit_neu:
        pos = sum(1 for _, r in hit_neu if r.normalized > 0.02)
        neg = sum(1 for _, r in hit_neu if r.normalized < -0.02)
        flat = len(hit_neu) - pos - neg
        print(f"\n=== E) 如果降低阈值到 0.02 ===")
        print(f"  会判正面 {pos} 条、负面 {neg} 条、仍中性 {flat} 条")
    return 0


if __name__ == "__main__":
    sys.exit(main())
