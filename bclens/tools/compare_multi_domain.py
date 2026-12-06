"""分领域对比：规则引擎 vs LLM。

四个领域各跑一遍，回答一个问题：
**规则引擎的「中性率」在它不熟悉的领域会不会虚高，而 LLM 不会？**
"""
from __future__ import annotations

import argparse
import collections
import json
import pathlib
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools.compare_on_hot import SYSTEM, judge, load_key, normalize  # noqa: E402

DOMAINS = [
    ("射击游戏（三角洲行动）", "data/hot_BV1NxnJ6SE4G.jsonl", 1200),
    ("美食（红糖糍粑）", "data/hot_BV1bwnF6eEYV.jsonl", 0),
    ("社会热点（中文已死）", "data/hot_BV1Xdnc6jEbL.jsonl", 900),
    ("二游黑泥（鸣潮）", "data/hot_BV1V1Jo6qEaP.jsonl", 0),
]


def load_texts(path: pathlib.Path, limit: int):
    from bclens.models import Comment
    rows = []
    for line in path.open(encoding="utf-8"):
        line = line.strip()
        if line:
            c = Comment.from_dict(json.loads(line))
            if (c.content or "").strip():
                rows.append(c)
    rows.sort(key=lambda c: -c.like)
    if limit:
        rows = rows[:limit]
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="Qwen/Qwen3-8B")
    ap.add_argument("--workers", type=int, default=16)
    args = ap.parse_args()
    key = load_key()

    from bclens.analysis.pipeline import default_engine
    eng = default_engine()

    summary = []
    detail = {}
    for title, rel, limit in DOMAINS:
        path = ROOT / rel
        if not path.is_file():
            print(f"跳过 {title}：缺少 {rel}")
            continue
        rows = load_texts(path, limit)
        texts = [(c.content or "").strip() for c in rows]
        rule, blind = [], []
        for t in texts:
            r = eng.analyze(t)
            rule.append(r.label)
            blind.append(not r.hits)

        t0 = time.time()
        preds = ["?"] * len(texts)
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = {pool.submit(judge, key, args.model, t): i
                    for i, t in enumerate(texts)}
            for fut in as_completed(futs):
                preds[futs[fut]] = fut.result()
        dt = time.time() - t0

        def d(xs):
            c = collections.Counter(xs)
            return {k: c.get(k, 0) / len(xs) for k in ("pos", "neg", "neu")}

        dr, dl = d(rule), d(preds)
        agree = sum(1 for a, b in zip(rule, preds) if a == b) / len(texts)
        zero_rate = sum(blind) / len(texts)
        print(f"\n{'='*66}\n{title}  {len(texts)} 条  （LLM {dt:.0f}s）")
        print(f"{'':<8}{'pos':>8}{'neg':>8}{'neu':>8}")
        print(f"{'规则':<8}{dr['pos']:>8.1%}{dr['neg']:>8.1%}{dr['neu']:>8.1%}")
        print(f"{'LLM':<8}{dl['pos']:>8.1%}{dl['neg']:>8.1%}{dl['neu']:>8.1%}")
        print(f"零命中率 {zero_rate:.1%}   一致率 {agree:.1%}")
        picked = sum(1 for i in range(len(texts))
                     if rule[i] == "neu" and preds[i] != "neu")
        print(f"规则判中性但 LLM 判有情绪：{picked} 条")

        summary.append({
            "domain": title, "n": len(texts), "zero_rate": zero_rate,
            "rule": dr, "llm": dl, "agree": agree, "picked": picked,
        })
        detail[title] = {"texts": texts, "rule": rule, "llm": preds,
                         "blind": blind}

    print(f"\n\n{'='*84}")
    print(f"{'领域':<24}{'条数':>6}{'零命中':>8}{'规则中性':>9}{'LLM中性':>9}{'一致率':>8}")
    print("-" * 84)
    for s in summary:
        print(f"{s['domain']:<24}{s['n']:>6}{s['zero_rate']:>8.1%}"
              f"{s['rule']['neu']:>9.1%}{s['llm']['neu']:>9.1%}{s['agree']:>8.1%}")
    print("=" * 84)

    out = ROOT / "tools" / "_multi_domain.json"
    out.write_text(json.dumps({"summary": summary, "detail": detail},
                              ensure_ascii=False), encoding="utf-8")
    print(f"\n明细 {out.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
