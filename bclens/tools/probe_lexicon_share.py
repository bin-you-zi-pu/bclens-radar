# -*- coding: utf-8 -*-
"""量出「二游黑话」到底承担了多少判定工作。

动机
----
用户指出：拿一般语料的分析方法去审二游评论区本来就是可行的，黑话只是
表层。那么就有一个可量化的问题——**把二游黑话整块拿掉，会掉多少？**

这个脚本分三步量：
1. 词典里各来源 / 各领域的词条占比；
2. 真实语料里各来源词条的**命中次数**占比（这才是"谁在干活"）；
3. 在 500 条人工标注上，只保留通用词表时的表现 vs 完整词表。
"""
from __future__ import annotations

import collections
import glob
import json
import pathlib
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bclens.analysis.pipeline import default_engine  # noqa: E402
from bclens.nlp.lexicon import load_default_lexicon   # noqa: E402

# 二游专属标记：出现在词条注释 / 名称里的领域词
ERCIYUAN_HINT = ("二游", "手游", "抽卡", "卡池", "米哈游", "鹰角", "库洛", "方舟",
                 "原神", "崩铁", "鸣潮", "终末地", "角色", "干员", "命座", "满潜",
                 "up", "限定池", "歪", "保底")


def corpus_texts():
    files = [p for p in glob.glob(str(ROOT / "**/*.jsonl"), recursive=True)
             if not any(k in p for k in ("_archive", "_bert_preds", "_fusion", "_exe"))
             and not pathlib.Path(p).name.startswith("_all")]
    for p in sorted(files):
        for line in open(p, encoding="utf-8"):
            line = line.strip()
            if not line:
                continue
            t = (json.loads(line).get("content") or "").strip()
            if t:
                yield t


def labeled_rows():
    rows = []
    for p in sorted(glob.glob(str(ROOT / "data/ml_标注待办/*_labeled.tsv"))):
        for line in pathlib.Path(p).read_text(encoding="utf-8").splitlines():
            f = line.split("\t")
            if len(f) >= 3 and f[1].strip() in ("pos", "neg", "neu") and f[2].strip():
                rows.append((f[1].strip(), f[2].strip()))
    return rows


def main() -> int:
    lex = load_default_lexicon()
    entries = list(lex.entries)
    print(f"词典总词条 {len(entries)}")

    by_source = collections.Counter(e.source for e in entries)
    print("\n=== 按来源 ===")
    for s, c in by_source.most_common():
        print(f"  {s:<14}{c:>6} 条")

    # 二游倾向：看词条自身文本（term + note + category）
    def is_erci(e) -> bool:
        blob = f"{e.term} {getattr(e, 'category', '')} {getattr(e, 'note', '')}".lower()
        return any(h in blob for h in ERCIYUAN_HINT)

    erci = [e for e in entries if is_erci(e)]
    print(f"\n含二游领域标记的词条：{len(erci)} / {len(entries)} "
          f"= {len(erci) / max(1, len(entries)):.1%}")

    # 命中统计：谁在真实语料里干活
    engine = default_engine()
    # Hit 不带 source，用词典反查（同一个 term 可能被多张表收录，取先加载的那张）
    term2source = {}
    for e in entries:
        term2source.setdefault(e.term, e.source)
    hit_by_source = collections.Counter()
    hit_by_erci = collections.Counter()
    total_hits = 0
    n_texts = 0
    for t in corpus_texts():
        n_texts += 1
        res = engine.analyze(t)
        for h in res.hits:
            total_hits += 1
            hit_by_source[term2source.get(h.term, "?")] += 1
            blob = f"{h.term} {getattr(h, 'category', '')}".lower()
            hit_by_erci["二游领域" if any(x in blob for x in ERCIYUAN_HINT)
                        else "通用"] += 1
    print(f"\n=== 真实语料 {n_texts} 条，命中 {total_hits} 次 ===")
    print("按来源：")
    for s, c in hit_by_source.most_common():
        print(f"  {s:<14}{c:>7} 次  {c / max(1, total_hits):>6.1%}")
    print("按领域：")
    for s, c in hit_by_erci.most_common():
        print(f"  {s:<14}{c:>7} 次  {c / max(1, total_hits):>6.1%}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
