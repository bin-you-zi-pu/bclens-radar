"""量化：「中性梗」这批复用词条，如果补上极性，能救回多少评论？

背景
----
词典 2432 条里有 796 条 polarity=0 且 irony=False，分类集中在「中性梗」：
`麻了` `草` `卧槽` `离谱` `抽象` `xswl` `233` `doge` `滑稽` `啊这` …

它们现在**占着命中名额但贡献 0 分**——这就是「有命中却判中性」的最大来源。
本篇只测量潜力，不改任何判定逻辑。
"""
from __future__ import annotations

import collections
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def main() -> int:
    from bclens.models import Comment
    from bclens.nlp.lexicon import load_default_lexicon
    from bclens.nlp.sentiment import SentimentEngine
    from bclens.nlp.tokenizer import build_default_tokenizer

    lex = load_default_lexicon()
    dead = [e for e in lex.entries
            if abs(float(e.polarity)) < 1e-9 and not e.irony]

    cat = collections.Counter(e.category or "未分类" for e in dead)
    print(f"polarity=0 且非反讽的词条：{len(dead)} 条")
    print("按分类统计：")
    for c, n in cat.most_common(12):
        print(f"  {n:>4}  {c}")

    # 只关心「本来就有情绪、只是没标」的那几类
    MOOD_CATS = {"中性梗", "情绪-唤醒", "认知-确定", "称呼", "期待催更"}
    mood = [e for e in dead if (e.category or "") in MOOD_CATS]
    print(f"\n其中可能携带情绪的分类：{len(mood)} 条")

    # 语料里这些词实际出现多少
    rows = []
    for line in (ROOT / "_all_labeled.jsonl").open(encoding="utf-8"):
        line = line.strip()
        if line:
            rows.append(Comment.from_dict(json.loads(line)))

    terms = {e.term for e in mood}
    # 长词优先匹配，避免「草」吃掉「草莓」
    pat = re.compile("|".join(sorted((re.escape(t) for t in terms), key=len,
                                     reverse=True)))
    hit_rows = [c for c in rows if pat.search(c.content or "")]
    print(f"\n在 {len(rows)} 条语料里，含这类词的评论：{len(hit_rows)} 条 "
          f"= {len(hit_rows)/len(rows):.1%}")

    # 这些评论现在判成什么
    tk = build_default_tokenizer()
    eng = SentimentEngine(lexicon=lex, tokenizer=tk)
    labels = collections.Counter()
    zero_hit = 0
    for c in hit_rows:
        t = (c.content or "").strip()
        if not t:
            continue
        r = eng.analyze(t)
        labels[r.label] += 1
        if not r.hits:
            zero_hit += 1
    print(f"  目前判定分布：{dict(labels)}")
    print(f"  其中完全零命中：{zero_hit} 条 "
          f"（{zero_hit/max(1,len(hit_rows)):.1%}）")

    # 单看「零命中」里这批词能救多少
    all_rows = [c for c in rows if (c.content or "").strip()]
    zero_all = []
    for c in all_rows:
        if not eng.analyze(c.content.strip()).hits:
            zero_all.append(c)
    rescue = [c for c in zero_all if pat.search(c.content or "")]
    print(f"\n全语料零命中 {len(zero_all)} 条，其中含这类词 {len(rescue)} 条 "
          f"= {len(rescue)/max(1,len(zero_all)):.1%}")
    print(f"  → 补极性最多能把零命中率从 "
          f"{len(zero_all)/len(all_rows):.1%} 降到 "
          f"{(len(zero_all)-len(rescue))/len(all_rows):.1%}")

    print("\n出现最多的 25 个（含当前 polarity）：")
    cnt = collections.Counter()
    for c in hit_rows:
        for m in pat.finditer(c.content or ""):
            cnt[m.group()] += 1
    for w, n in cnt.most_common(25):
        e = next((x for x in mood if x.term == w), None)
        print(f"  {n:>4}  {w:<10} cat={e.category if e else '?'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
