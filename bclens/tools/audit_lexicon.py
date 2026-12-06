"""词典体检：为什么「有命中」的评论贡献是 0？

上面看到 hit 记录里有 `[思考]` `[吃瓜]` `[doge]` `应该是` `[满潜]` `[抽卡]`
这类**根本不是情感词**的东西，而且 contrib=0.000。

查三件事：
1. 这些词在词典里的 polarity / weight；
2. 全词典有多少条「极性≈0」的死词条（占着命中名额却不贡献分数）；
3. 表情类词条的极性分布——如果表情被当情感词，是否给了合理的值。
"""
from __future__ import annotations

import collections
import sys
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def main() -> int:
    from bclens.nlp.lexicon import load_default_lexicon

    lex = load_default_lexicon()
    entries = lex.entries
    by_term = {}
    for e in entries:
        by_term.setdefault(e.term, e)
        for fm in getattr(e, "forms", ()) or ():
            by_term.setdefault(fm, e)
    print(f"词典词条 {len(entries)} 条，词形总数 "
          f"{sum(len(getattr(e, 'forms', ()) or ()) for e in entries)}\n")

    suspects = ["[思考]", "[吃瓜]", "[doge]", "应该是", "[满潜]", "忍不住",
                "[单抽]", "[明显]", "[一定]", "[来了]", "[抽卡]", "[福利]"]
    print("=== 1) 可疑词条 ===")
    for w in suspects:
        e = by_term.get(w)
        if e is None:
            print(f"  {w:<10} （不在词典）")
        else:
            print(f"  {w:<10} term={e.term!r} polarity={e.polarity:+.3f} "
                  f"weight={e.weight:.2f} cat={e.category!r} irony={e.irony}")

    # 2) 死词条：极性为 0（不贡献任何方向）
    dead = [e for e in entries if abs(float(e.polarity)) < 1e-9]
    print(f"\n=== 2) 死词条（polarity=0）===")
    print(f"  {len(dead)} / {len(entries)} = {len(dead)/len(entries):.1%}")
    print(f"  例（前 25）：")
    for e in dead[:25]:
        print(f"    {e.term!r:<14} weight={e.weight:.2f} cat={e.category!r}")

    # 3) 表情类词条
    emo = [e for e in entries if e.term.startswith("[") and e.term.endswith("]")]
    print(f"\n=== 3) 表情类词条 ===")
    print(f"  {len(emo)} 条")
    if emo:
        pc = collections.Counter(round(float(e.polarity), 2) for e in emo)
        print(f"  极性分布：{dict(list(pc.most_common(8)))}")
        for e in emo[:15]:
            print(f"    {e.term!r:<14} polarity={e.polarity:+.2f} weight={e.weight:.2f}")

    # 4) 真正有用的词条（|polarity| 明显）
    strong = [e for e in entries if abs(float(e.polarity)) >= 0.3]
    print(f"\n=== 4) 有效词条（|polarity| >= 0.3）===")
    print(f"  {len(strong)} / {len(entries)} = {len(strong)/len(entries):.1%}")
    cats = collections.Counter(e.category or "未分类" for e in strong)
    print(f"  分类分布：{dict(cats.most_common(10))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
