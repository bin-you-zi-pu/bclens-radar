# -*- coding: utf-8 -*-
"""从已有语料里提炼**结论**（而不是功能清单）。

用户的问题：拿这套东西能得到什么结论？
这个脚本就用真实数据回答——对每条视频算出可执行的判断，
并按「能回答的问题」组织输出。
"""
from __future__ import annotations

import glob
import json
import pathlib
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bclens.analysis.pipeline import default_engine, default_engine  # noqa: F401
from bclens.analysis.entities import extract_entities
from bclens.analysis.rhythm import analyze_rhythm
from bclens.nlp.lexicon import load_default_lexicon
from bclens.store.corpus import load_corpus


def main() -> int:
    files = []
    for pat in ("data/new/*.jsonl", "dist/输出/*.jsonl", "输出/*.jsonl",
                "data/*.jsonl"):
        files += glob.glob(str(ROOT / pat))
    files = sorted(set(files))

    lex = load_default_lexicon()
    known = {e.term for e in lex.entries}
    known |= {v for e in lex.entries
              for v in (getattr(e, "variants", None) or [])}
    sent_terms = {e.term for e in lex.entries
                  if abs(getattr(e, "polarity", 0) or 0) > 0}
    eng = default_engine()

    rows = []
    for p in files:
        try:
            comments = load_corpus(p)
        except Exception:
            continue
        if len(comments) < 60:
            continue
        bv = getattr(comments[0], "bvid", pathlib.Path(p).stem)
        results = eng.analyze_batch([c.content for c in comments])
        n = len(results)
        pos = sum(1 for r in results if r.label == "pos")
        neg = sum(1 for r in results if r.label == "neg")
        neu = n - pos - neg
        extreme = sum(1 for r in results if r.level == "extreme")
        irony = sum(1 for r in results if r.irony_score >= 0.5)
        # 点赞加权的负面（更接近"多数人看到的不满"）
        neg_like = sum(c.like for c, r in zip(comments, results) if r.label == "neg")
        all_like = sum(c.like for c in comments) or 1
        # 被讨论对象
        ents = extract_entities([c.content for c in comments], known=known,
                                sentiment_terms=sent_terms, top_k=8)
        # 节奏
        rp = analyze_rhythm(comments)
        # 高赞负面（真正被看见的差评）
        top_neg = sorted(
            ((c.like, c.content) for c, r in zip(comments, results)
             if r.label == "neg"),
            key=lambda x: -x[0])[:3]
        rows.append({
            "bv": bv, "n": n, "pos": pos, "neg": neg, "neu": neu,
            "extreme": extreme, "irony": irony,
            "neg_like_share": neg_like / all_like,
            "ents": [e.name for e in ents[:6]],
            "rhythm": rp.index, "rhythm_level": rp.level,
            "burst": rp.burst_hours[0]["hour"] if rp.burst_hours else "",
            "top_neg": top_neg,
        })

    rows.sort(key=lambda r: -r["n"])
    print(f"共 {len(rows)} 条语料\n")

    print("=" * 96)
    print("能回答的问题 1：这些视频的评论区情绪什么水平？")
    print("=" * 96)
    print(f"{'视频':<14}{'条数':>6}{'正面':>7}{'负面':>7}{'中性':>7}"
          f"{'极端':>6}{'反讽':>6}{'负面赞占':>9}")
    print("-" * 96)
    for r in rows:
        print(f"{r['bv']:<14}{r['n']:>6}{r['pos']/r['n']:>7.1%}{r['neg']/r['n']:>7.1%}"
              f"{r['neu']/r['n']:>7.1%}{r['extreme']:>6}{r['irony']:>6}"
              f"{r['neg_like_share']:>9.1%}")
    print("\n注：「负面赞占」= 负面评论拿到的点赞 / 全部点赞——比条数更能反映"
          "「多少人看见了不满」")

    print("\n" + "=" * 96)
    print("能回答的问题 2：观众到底在聊什么？（零词表自动抽取）")
    print("=" * 96)
    for r in rows[:8]:
        print(f"  {r['bv']:<14}{'、'.join(r['ents']) or '（未抽出）'}")

    print("\n" + "=" * 96)
    print("能回答的问题 3：有没有被带节奏？什么时候？")
    print("=" * 96)
    for r in sorted(rows, key=lambda x: -x["rhythm"])[:5]:
        tag = f"爆发于 {r['burst']}" if r["burst"] else ""
        print(f"  {r['bv']:<14}节奏指数 {r['rhythm']:>5.2f}  {r['rhythm_level']:<8}{tag}")

    print("\n" + "=" * 96)
    print("能回答的问题 4：最该处理的差评是哪几条？（高赞负面 = 被最多人看见的不满）")
    print("=" * 96)
    for r in sorted(rows, key=lambda x: -x["neg_like_share"])[:4]:
        print(f"\n  【{r['bv']}】负面赞占 {r['neg_like_share']:.1%}")
        for like, text in r["top_neg"]:
            print(f"    👍{like:<5}{text[:64]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
