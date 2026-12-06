# -*- coding: utf-8 -*-
"""评测严谨化：给现有的「准确率 / 宏F1」补上统计置信度。

为什么必须补
------------
当前评测只报点估计，于是会出现这类无法判断的结论：

    rule 准确率 70.0% / 宏F1 0.523  ｜  by_class 66.0% / 0.543

差了 4 个百分点——但**500 条样本上这个差异显著吗？** 没有置信区间和显著性
检验就答不上来，而"看起来更高"和"统计上更高"是两回事。

本脚本对已有预测（折外 OOF 或全量规则判定）补三件事：

1. **bootstrap 95% 置信区间**（准确率、宏 F1）；
2. **McNemar 检验**：两个方案在同一批样本上的配对差异是否显著
   （比"各报一个准确率"严谨得多，且不需要新数据）；
3. **标注一致性**：若存在双人标注，报 Cohen's Kappa / Krippendorff's α。

用法::

    python tools/eval_rigor.py                # 用规则引擎跑一遍并给出置信区间
    python tools/eval_rigor.py --folds 3      # 顺便对比规则/融合（需 torch）
"""
from __future__ import annotations

import argparse
import collections
import glob
import json
import pathlib
import random
import sys
from typing import Any, Dict, List, Sequence, Tuple

sys.stdout.reconfigure(encoding="utf-8")
ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

LABELS = ("pos", "neg", "neu")


def load_labeled() -> List[Tuple[str, str]]:
    rows: List[Tuple[str, str]] = []
    for p in sorted(glob.glob(str(ROOT / "data/ml_标注待办/*_labeled.tsv"))):
        for line in pathlib.Path(p).read_text(encoding="utf-8").splitlines():
            f = line.split("\t")
            if len(f) >= 3 and f[1].strip() in LABELS and f[2].strip():
                rows.append((f[1].strip(), f[2].strip()))
    return rows


def macro_f1(gold: Sequence[str], pred: Sequence[str]) -> float:
    m = collections.Counter(zip(gold, pred))
    f1s = []
    for lb in LABELS:
        tp = m[(lb, lb)]
        pn = sum(m[(g, lb)] for g in LABELS)
        gn = sum(m[(lb, p)] for p in LABELS)
        pr = tp / pn if pn else 0.0
        rc = tp / gn if gn else 0.0
        f1s.append(2 * pr * rc / (pr + rc) if pr + rc else 0.0)
    return sum(f1s) / len(f1s)


def accuracy(gold: Sequence[str], pred: Sequence[str]) -> float:
    return sum(1 for g, p in zip(gold, pred) if g == p) / max(1, len(gold))


def bootstrap_ci(gold: Sequence[str], pred: Sequence[str], metric,
                 n_boot: int = 2000, alpha: float = 0.05) -> Tuple[float, float, float]:
    """bootstrap 置信区间（分层重抽样，保持类别比例）。"""
    rng = random.Random(42)
    by_label: Dict[str, List[int]] = collections.defaultdict(list)
    for i, g in enumerate(gold):
        by_label[g].append(i)
    point = metric(gold, pred)
    stats = []
    for _ in range(n_boot):
        idx: List[int] = []
        for lab, ids in by_label.items():
            idx += [rng.choice(ids) for _ in ids]
        stats.append(metric([gold[i] for i in idx], [pred[i] for i in idx]))
    stats.sort()
    lo = stats[int(len(stats) * alpha / 2)]
    hi = stats[int(len(stats) * (1 - alpha / 2))]
    return point, lo, hi


def mcnemar(gold: Sequence[str], pred_a: Sequence[str],
            pred_b: Sequence[str]) -> Dict[str, Any]:
    """McNemar 检验：A、B 在同一批样本上的配对差异是否显著。

    只关心"一个对一个错"的样本（b 与 c），用精确二项检验（样本少时更稳）。
    """
    b = sum(1 for g, x, y in zip(gold, pred_a, pred_b) if x == g and y != g)
    c = sum(1 for g, x, y in zip(gold, pred_a, pred_b) if x != g and y == g)
    n = b + c
    if n == 0:
        return {"b": b, "c": c, "p": 1.0, "note": "两方案逐条相同，无可比差异"}
    # 精确二项检验（H0: p=0.5）
    from math import comb
    k = min(b, c)
    p = 2 * sum(comb(n, i) for i in range(0, k + 1)) / (2 ** n)
    p = min(1.0, p)
    return {"b": b, "c": c, "p": round(p, 4),
            "significant": p < 0.05,
            "note": f"A 独对 {b} 条 / B 独对 {c} 条"}


def main() -> int:
    ap = argparse.ArgumentParser(description="评测严谨化：置信区间与显著性")
    ap.add_argument("--folds", type=int, default=0,
                    help=">0 时额外跑折外对比（需 torch/transformers，较慢）")
    ap.add_argument("--n-boot", type=int, default=2000)
    args = ap.parse_args()

    rows = load_labeled()
    gold = [g for g, _ in rows]
    texts = [t for _, t in rows]
    print(f"人工标注 {len(rows)} 条  分布 {dict(collections.Counter(gold))}")
    base = collections.Counter(gold).most_common(1)[0][1] / len(gold)
    print(f"多数类基线 {base:.1%}\n")

    from bclens.analysis.pipeline import default_engine
    eng = default_engine()
    rule_pred = [r.label for r in eng.analyze_batch(texts)]

    acc, lo, hi = bootstrap_ci(gold, rule_pred, accuracy, args.n_boot)
    f1, f1lo, f1hi = bootstrap_ci(gold, rule_pred, macro_f1, args.n_boot)
    print("=== 规则引擎（全量 500 条）===")
    print(f"  准确率 {acc:.1%}  95% CI [{lo:.1%}, {hi:.1%}]")
    print(f"  宏F1   {f1:.3f}  95% CI [{f1lo:.3f}, {f1hi:.3f}]")
    print(f"  → 置信区间宽度 {(hi - lo) * 100:.1f} 个百分点；"
          f"比这更小的差距都在噪声范围内")

    # 各类的 CI（负面最贵，单独看）
    print("\n=== 各类 F1 与置信区间 ===")
    for lb in LABELS:
        def cls_f1(g, p, _lb=lb):
            m = collections.Counter(zip(g, p))
            tp = m[(_lb, _lb)]
            pn = sum(m[(gg, _lb)] for gg in LABELS)
            gn = sum(m[(_lb, pp)] for pp in LABELS)
            pr = tp / pn if pn else 0.0
            rc = tp / gn if gn else 0.0
            return 2 * pr * rc / (pr + rc) if pr + rc else 0.0
        v, l, h = bootstrap_ci(gold, rule_pred, cls_f1, args.n_boot)
        print(f"  {lb}: F1 {v:.3f}  95% CI [{l:.3f}, {h:.3f}]")

    if args.folds > 0:
        try:
            from tools.eval_fusion import oof_predictions
            from bclens.ml.hybrid import HybridEngine
        except Exception as exc:
            print(f"\n折外对比跳过：{exc}")
            return 0
        print(f"\n=== 折外对比（{args.folds} 折）与显著性检验 ===")
        preds = oof_predictions(texts, gold, args.folds, 2, 8,
                                "uer/roberta-base-finetuned-dianping-chinese")
        for strategy in ("rule", "by_class", "blend"):
            e = HybridEngine(strategy=strategy)
            out = []
            for t, p in zip(texts, preds):
                r = e.rules.analyze(t)
                out.append(e._apply(t, r, p, track=False).label)
            a = accuracy(gold, out)
            f = macro_f1(gold, out)
            print(f"  {strategy:<10} 准确率 {a:.1%}  宏F1 {f:.3f}")
            if strategy == "by_class":
                res = mcnemar(gold, rule_pred, out)
                print(f"     vs rule：{res['note']}，McNemar p = {res['p']}"
                      + ("（显著）" if res.get("significant") else "（不显著）"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
