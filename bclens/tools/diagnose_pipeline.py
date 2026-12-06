"""诊断：判定能力到底卡在哪一步？

不看单个特征，只看流程上的漏损：
1. 有多少评论**零词典命中**（引擎拿不到任何证据）；
2. 楼中楼里，父评论有证据而子评论没有的比例（上下文能不能补）；
3. 父子情绪的一致率（上下文值不值得用）；
4. 有命中但判中性的比例（阈值问题，还是真没情绪）。
"""
from __future__ import annotations

import collections
import json
import pathlib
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
    print(f"语料 {len(rows)} 条")

    tk = build_default_tokenizer()
    eng = SentimentEngine(lexicon=load_default_lexicon(), tokenizer=tk)
    res = {}
    for c in rows:
        t = (c.content or "").strip()
        if t:
            res[c.rpid] = eng.analyze(t)

    n = len(res)
    zero = sum(1 for r in res.values() if not r.hits)
    print(f"\n=== 1) 零命中 ===")
    print(f"  {zero}/{n} = {zero/n:.1%} 拿不到任何词典证据")

    # 2) 有命中但判中性
    hit_neu = sum(1 for r in res.values() if r.hits and r.label == "neu")
    hit_all = n - zero
    print(f"\n=== 2) 有命中却判中性 ===")
    print(f"  {hit_neu}/{hit_all} = {hit_neu/max(1,hit_all):.1%} 有证据但落在中性带")

    # 3) 楼中楼：父有证据、子没有
    by_rpid = {c.rpid: c for c in rows}
    pairs = []
    for c in rows:
        if c.parent and c.parent in by_rpid:
            p = res.get(c.parent)
            s = res.get(c.rpid)
            if p is not None and s is not None:
                pairs.append((p, s))
    print(f"\n=== 3) 楼中楼父子对 ===")
    print(f"  可配对 {len(pairs)} 组（父评论在语料内）")
    if pairs:
        p_hit = sum(1 for p, s in pairs if p.hits)
        both = sum(1 for p, s in pairs if p.hits and s.hits)
        only_s = sum(1 for p, s in pairs if not p.hits and s.hits)
        neither = sum(1 for p, s in pairs if not p.hits and not s.hits)
        print(f"  父有证据 {p_hit/len(pairs):.1%}  父有子无 {both and (p_hit-both)/max(1,p_hit):.1%}")
        print(f"  仅子有证据 {only_s/len(pairs):.1%}  父子都无 {neither/len(pairs):.1%}")

        # 父子标签一致率（都有证据时）
        both_pairs = [(p, s) for p, s in pairs if p.hits and s.hits]
        if both_pairs:
            same = sum(1 for p, s in both_pairs if p.label == s.label)
            print(f"\n  父子都有证据 {len(both_pairs)} 组，标签一致率 "
                  f"{same/len(both_pairs):.1%}")
            # 父中性 → 子会不会非中性
            p_neu = [(p, s) for p, s in both_pairs if p.label == "neu"]
            if p_neu:
                s_notneu = sum(1 for p, s in p_neu if s.label != "neu")
                print(f"  父中性 {len(p_neu)} 组，其中子非中性 {s_notneu/len(p_neu):.1%}")

        # 关键：子评论零命中时，父评论能提供什么
        s_zero = [(p, s) for p, s in pairs if not s.hits]
        if s_zero:
            p_hit_in = sum(1 for p, s in s_zero if p.hits)
            print(f"\n  子评论零命中 {len(s_zero)} 组，其中父评论有证据 "
                  f"{p_hit_in/len(s_zero):.1%}")

    # 4) 零命中评论的长度特征
    lens = sorted(len((c.content or "").strip()) for c in rows
                  if c.rpid in res and not res[c.rpid].hits)
    if lens:
        print(f"\n=== 4) 零命中评论长度 ===")
        print(f"  中位 {lens[len(lens)//2]} 字，≤5 字 {sum(1 for x in lens if x<=5)/len(lens):.1%}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
