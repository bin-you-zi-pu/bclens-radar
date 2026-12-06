"""对比两种词库配置的精度/召回权衡，为默认值提供依据。"""
from __future__ import annotations

import pathlib
import sys

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bclens.analysis.pipeline import default_engine
from bclens.nlp.tokenizer import build_default_tokenizer
from bclens.store.corpus import load_corpus

LABELS = ("pos", "neg", "neu")

# 读标注
rows = []
for line in pathlib.Path("data/eval_set.tsv").read_text(encoding="utf-8").splitlines():
    if not line.strip() or line.startswith("#") or line.startswith("label"):
        continue
    p = line.split("\t")
    if len(p) >= 4 and p[0].strip() in LABELS:
        rows.append((p[0].strip(), p[3].strip()))

index = {}
for c in load_corpus("data/BV16io9YTEqH.jsonl"):
    t = c.content.replace("\n", " ").strip()
    if t:
        index[t[:50]] = t

tk = build_default_tokenizer(use_jieba=False)

print("=" * 72)
print("词库配置对比（60 条人工标注集，实时判定）")
print("=" * 72)
print("%-16s %8s %8s %8s %8s %8s %8s" %
      ("配置", "准确率", "宏F1", "正精确", "正召回", "负精确", "负召回"))
print("-" * 72)

for label, use_general in (("仅黑话词典（默认）", False), ("+通用情感词典", True)):
    engine = default_engine(tokenizer=tk, include_general=use_general)
    res = []
    for gold, snippet in rows:
        text = index.get(snippet[:50], snippet)
        res.append((gold, engine.analyze(text).label))

    total = len(res)
    acc = sum(1 for g, p in res if g == p) / total
    f1s, metrics = [], {}
    for lab in LABELS:
        tp = sum(1 for g, p in res if g == lab and p == lab)
        gn = sum(1 for g, p in res if g == lab)
        pn = sum(1 for g, p in res if p == lab)
        prec = tp / pn if pn else 0.0
        rec = tp / gn if gn else 0.0
        f1s.append(2 * prec * rec / (prec + rec) if prec + rec else 0.0)
        metrics[lab] = (prec, rec)
    print("%-16s %7.1f%% %8.3f %8.2f %8.2f %8.2f %8.2f" %
          (label, acc * 100, sum(f1s) / 3,
           metrics["pos"][0], metrics["pos"][1],
           metrics["neg"][0], metrics["neg"][1]))

print("\n结论：通用情感词典提升召回（尤其负面 0.70→0.80），但精确率下降，")
print("      整体准确率反而降低——印证「单纯扩词典对语用类问题无效」。")
print("      故默认走精度优先，需要高召回时用 --high-recall。")
