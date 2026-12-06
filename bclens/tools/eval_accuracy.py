"""在人工标注评估集上评估**当前**判定引擎的准确率。

要点
----
* 评估集里存的是人工标注 + 文本片段（截断到 120 字符便于阅读）。
  本脚本会用片段回到原始语料里取出**完整文本**再判一次，
  否则长评论被截断后结果不可信。
* 因此每次改完引擎直接重跑本脚本即可看到效果，不需要重建评估集。

用法::

    python tools/eval_accuracy.py data/eval_set.tsv
    python tools/eval_accuracy.py data/eval_set.tsv --show-correct   # 也列出判对的
"""
from __future__ import annotations

import argparse
import collections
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
NAMES = {"pos": "正面", "neg": "负面", "neu": "中性"}


def load_gold(path: pathlib.Path):
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 4 or parts[0].strip().lower() == "label":
            continue
        gold = parts[0].strip().lower()
        if gold not in LABELS:
            continue
        rows.append((gold, parts[3].strip()))
    return rows


def build_fulltext_index(corpus_path: pathlib.Path, prefix_len: int = 50) -> dict:
    """用文本前缀 -> 完整正文，把评估集片段还原成完整评论。"""
    index = {}
    if not corpus_path.is_file():
        return index
    for comment in load_corpus(corpus_path):
        text = comment.content.replace("\n", " ").strip()
        if text:
            index[text[:prefix_len]] = text
    return index


def main() -> int:
    parser = argparse.ArgumentParser(description="评估情绪判定准确率")
    parser.add_argument("eval_file", nargs="?", default="data/eval_set.tsv")
    parser.add_argument("--corpus", default="data/BV16io9YTEqH.jsonl")
    parser.add_argument("--show-correct", action="store_true")
    args = parser.parse_args()

    path = pathlib.Path(args.eval_file)
    if not path.is_file():
        print("找不到评估集:", path)
        return 1

    gold_rows = load_gold(path)
    if not gold_rows:
        print("评估集里还没有人工标注（label 列需填 pos/neg/neu）")
        return 1

    index = build_fulltext_index(pathlib.Path(args.corpus))
    engine = default_engine(tokenizer=build_default_tokenizer(use_jieba=False))

    results = []
    restored = 0
    for gold, snippet in gold_rows:
        full = index.get(snippet[:50])
        if full:
            restored += 1
        text = full or snippet
        pred = engine.analyze(text).label
        results.append((gold, pred, text))

    total = len(results)
    correct = sum(1 for g, p, _ in results if g == p)
    print("=" * 66)
    print("评估结果（当前引擎，实时判定）")
    print("=" * 66)
    print(f"样本数        : {total}（其中 {restored} 条还原为完整正文）")
    print(f"整体准确率    : {correct}/{total} = {correct / total:.1%}")

    polar = [(g, p) for g, p, _ in results if g in ("pos", "neg")]
    if polar:
        pc = sum(1 for g, p in polar if g == p)
        print(f"正负样本准确率: {pc}/{len(polar)} = {pc / len(polar):.1%}")

    matrix = collections.Counter((g, p) for g, p, _ in results)
    print("\n混淆矩阵（行=人工标注，列=引擎判定）：")
    print("          " + "".join("%-8s" % NAMES[c] for c in LABELS))
    for g in LABELS:
        row = "".join("%-8d" % matrix.get((g, p), 0) for p in LABELS)
        print("  %-8s%s" % (NAMES[g], row))

    print("\n逐类指标：")
    f1s = []
    for lab in LABELS:
        tp = matrix.get((lab, lab), 0)
        gold_n = sum(matrix.get((lab, p), 0) for p in LABELS)
        pred_n = sum(matrix.get((g, lab), 0) for g in LABELS)
        precision = tp / pred_n if pred_n else 0.0
        recall = tp / gold_n if gold_n else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        f1s.append(f1)
        print("  %-4s 精确率 %.2f  召回率 %.2f  F1 %.2f  （人工标 %d 条，引擎判 %d 条）"
              % (NAMES[lab], precision, recall, f1, gold_n, pred_n))
    print("  宏平均 F1: %.3f" % (sum(f1s) / len(f1s)))

    wrong = [(g, p, t) for g, p, t in results if g != p]
    print(f"\n判错 {len(wrong)} 条：")
    for g, p, t in wrong:
        print("  人工%-4s 引擎%-4s | %s" % (NAMES[g], NAMES[p], t[:64]))

    if args.show_correct:
        print("\n判对：")
        for g, p, t in results:
            if g == p:
                print("  %-4s | %s" % (NAMES[g], t[:64]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
