# -*- coding: utf-8 -*-
"""无词表的「被讨论对象」抽取：新词发现 + 情感词剔除 + 格式证据。

思路（摆脱刻舟求剑）
--------------------
不维护任何领域实体表，而是三条通用信号取并集：

1. **新词发现**（``analysis/newword.py`` 的凝固度 + 左右熵）：反复出现的
   陌生字符串就是本语料的专名（角色、剧名、产品、人物…），无需事先知道；
2. **格式证据**：书名号《》、@提及、#话题#——跨领域的通用书写格式；
3. 剔除**情感词与功能词**（来自词典与停用词表），剩下的才是"对象"。

关键：抽不出来就留空，**不会硬塞一个错的**——这是它比领域词表可靠的地方。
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

from bclens.analysis.newword import mine_new_words, known_terms_of  # noqa: E402
from bclens.nlp.lexicon import load_default_lexicon                 # noqa: E402

#: 通用格式（先做 HTML 反转义，否则 &#34; 会污染结果）
FORMATS = [
    ("书名号", re.compile(r"《([^《》]{1,24})》")),
    ("话题", re.compile(r"#([^#\s]{1,24})#")),
    ("at", re.compile(r"@([\w\u4e00-\u9fa5\-]{2,24})")),
    ("引号", re.compile(r"[“『]([\u4e00-\u9fa5A-Za-z0-9·]{2,18})[”』]")),
]

#: 明显是语气/功能/泛化词，不是"被讨论对象"
FUNCTION_WORDS = set("""
一个 什么 怎么 这样 那样 就是 不是 可以 没有 自己 我们 你们 他们 这个 那个
现在 时候 东西 问题 事情 感觉 觉得 真的 确实 应该 可能 但是 因为 所以 如果
哈哈 呵呵 谢谢 感谢 一般 差不多 厉害 专业 兄弟 开头 结尾 视频 评论 弹幕
楼主 楼上 楼下 前排 沙发 表情 狗头 笑哭 支持 反对 同意 无语 直接 已经 还是
""".split())


def load(p):
    return [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]


def main() -> int:
    lex = load_default_lexicon()
    known = known_terms_of(lex)
    sentiment_like = {e.term for e in lex.entries
                      if abs(getattr(e, "polarity", 0) or 0) > 0}

    files = sorted(glob.glob(str(ROOT / "data/new/*.jsonl")))
    for p in files:
        rows = load(p)
        if not rows:
            continue
        bvid = rows[0].get("bvid", pathlib.Path(p).stem)
        # HTML 反转义很重要：B 站评论里的引号是 &#34; 形式
        texts = [html.unescape((r.get("content") or "").strip()) for r in rows]
        texts = [t for t in texts if t]

        print(f"\n{'=' * 80}")
        print(f"{bvid}  {len(texts)} 条")
        print(f"{'=' * 80}")

        # ---- 1) 新词发现 ----
        cands = mine_new_words(texts, known=known, top_k=400, min_freq=3,
                               min_entropy=0.8)
        keep = []
        for c in cands:
            w = c.word
            if w in FUNCTION_WORDS or w in sentiment_like:
                continue
            if not re.search(r"[\u4e00-\u9fa5A-Za-z]", w):
                continue
            if len(w) < 2:
                continue
            keep.append(c)
        print("  【新词发现】高频专名候选 Top 12（凝固度 + 左右熵，无词表）")
        for c in keep[:12]:
            print(f"    {c.word:<14}×{c.freq:<4} 凝固度 {c.cohesion:.1f} "
                  f"自由度 {c.freedom:.2f}")

        # ---- 2) 格式证据 ----
        fmt = collections.Counter()
        for t in texts:
            for name, rx in FORMATS:
                for m in rx.finditer(t):
                    v = m.group(1).strip()
                    if len(v) >= 2 and v not in FUNCTION_WORDS:
                        fmt[(name, v)] += 1
        print("  【格式证据】书名号 / 话题 / @提及 / 引号")
        for name, _rx in FORMATS:
            items = [(v, c) for (n, v), c in fmt.items() if n == name]
            items.sort(key=lambda x: -x[1])
            if items:
                print(f"    {name}: " + "、".join(f"{v}×{c}" for v, c in items[:8]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
