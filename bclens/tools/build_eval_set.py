"""构建一个小型人工标注评估集，用于客观衡量判定质量。

做法：从真实语料里分层抽样（按判定结果分层，避免只抽到中性），
输出成 TSV 供人工标注，并提供一个算准确率的脚本。

标注格式：在 `label` 列填 pos / neg / neu，留空表示跳过。
"""
from __future__ import annotations

import collections
import pathlib
import random
import sys

sys.stdout.reconfigure(encoding="utf-8")

# 允许从 tools/ 目录直接运行
_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bclens.analysis.pipeline import default_engine
from bclens.nlp.tokenizer import build_default_tokenizer
from bclens.store.corpus import load_corpus

OUT = pathlib.Path("data/eval_set.tsv")
SIZE = 60

comments = load_corpus("data/BV16io9YTEqH.jsonl")
engine = default_engine(tokenizer=build_default_tokenizer(use_jieba=False))

# 先跑一遍拿到引擎判定，据此分层抽样
scored = []
for c in comments:
    text = c.content.strip()
    if len(text) < 4:
        continue
    r = engine.analyze(text)
    scored.append((c, r))

# 分层：明确正、明确负、中性但有命中、完全无命中
buckets = {"pos": [], "neg": [], "neu_hit": [], "no_hit": [], "mixed": []}
for c, r in scored:
    if r.mixed:
        buckets["mixed"].append((c, r))
    elif r.label == "pos":
        buckets["pos"].append((c, r))
    elif r.label == "neg":
        buckets["neg"].append((c, r))
    elif r.hits:
        buckets["neu_hit"].append((c, r))
    else:
        buckets["no_hit"].append((c, r))

random.seed(20261009)
picked = []
plan = [("pos", 14), ("neg", 12), ("neu_hit", 18), ("no_hit", 12), ("mixed", 4)]
for name, n in plan:
    pool = buckets[name]
    take = min(n, len(pool))
    picked.extend(random.sample(pool, take))
    print("  %-9s 池 %4d 抽 %d" % (name, len(pool), take))

random.shuffle(picked)

lines = ["# 人工标注：在 label 列填 pos / neg / neu（留空=跳过）",
         "# 参考：pos=总体正面/喜欢/推荐  neg=总体负面/批评/失望  neu=无明显情绪或无褒贬",
         "label\tengine\tscore\ttext"]
for c, r in picked:
    text = c.content.replace("\t", " ").replace("\n", " ")[:120]
    lines.append("\t".join(["", r.label, "%.3f" % r.normalized, text]))

OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text("\n".join(lines), encoding="utf-8")
print(f"\n评估集已写出：{OUT}（{len(picked)} 条待标注）")
print("标注后运行：python tools/eval_accuracy.py data/eval_set.tsv")
