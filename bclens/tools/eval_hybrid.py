"""重新评估：规则 / 模型 / 融合，三者同口径对比。

背景
----
规则刚做过一次实质改进（正负非对称阈值），正面 F1 从 0.302 提到 0.562。
规则变强后，之前「模型只在规则不确定时介入」的融合策略是否还有价值，
必须重新算——不能沿用旧结论。

口径
----
* 规则不需要训练，直接在 500 条独立标注上全量评估。
* 模型必须交叉验证（否则它见过测试样本，对比不公平）。
* 融合也用交叉验证的模型输出，**只报告未参与训练的折**。

这样三者的数字才是可比的。
"""
from __future__ import annotations

import collections
import glob
import pathlib
import random
import sys
from typing import Any, Dict, List, Sequence, Tuple

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bclens import config
from bclens.analysis.pipeline import default_engine
from bclens.ml.classifier import SoftmaxRegression
from bclens.ml.features import FeatureMap, build_matrix, featurize
from bclens.nlp.tokenizer import build_default_tokenizer

LAB = ("pos", "neg", "neu")
FOLDS = 5


def load() -> List[Tuple[str, str]]:
    rows = []
    for p in sorted(glob.glob(str(_ROOT / "data/ml_标注待办/*_labeled.tsv"))):
        for line in pathlib.Path(p).read_text(encoding="utf-8").splitlines():
            if not line.strip() or line.startswith("#") or line.startswith("id\t"):
                continue
            f = line.split("\t")
            if len(f) >= 5 and f[1].strip() in LAB:
                rows.append((f[1].strip(), f[2].strip()))
    return rows


def metrics(gold: Sequence[str], pred: Sequence[str]) -> Dict[str, Any]:
    m = collections.Counter(zip(gold, pred))
    f1s, per = [], {}
    for lb in LAB:
        tp = m[(lb, lb)]
        fn = sum(m[(lb, x)] for x in LAB if x != lb)
        fp = sum(m[(x, lb)] for x in LAB if x != lb)
        pr = tp / (tp + fp) if tp + fp else 0.0
        rc = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * pr * rc / (pr + rc) if pr + rc else 0.0
        f1s.append(f1)
        per[lb] = {"precision": round(pr, 3), "recall": round(rc, 3),
                   "f1": round(f1, 3)}
    acc = sum(1 for g, p in zip(gold, pred) if g == p) / max(1, len(gold))
    return {"acc": acc, "macro_f1": sum(f1s) / 3, "per": per}


def rule_confident(r: Any, margin: float = 1.8) -> bool:
    """规则对这条是否有把握（与 HybridEngine 的判断一致）。"""
    pthr = getattr(r, "pos_threshold", 0) or config.POSITIVE_THRESHOLD
    nthr = getattr(r, "threshold", 0) or config.NEUTRAL_THRESHOLD
    if r.normalized > 0:
        if r.normalized < pthr * margin:
            return False
    else:
        if -r.normalized < nthr * margin:
            return False
    if getattr(r, "mixed", False):
        return False
    return not (0.25 <= float(getattr(r, "irony_score", 0.0)) <= 0.7)


def main() -> int:
    rows = load()
    engine = default_engine()
    tokenizer = build_default_tokenizer()
    print(f"载入 {len(rows)} 条独立标注")

    measured = [(g, engine.analyze(t), tokenizer.cut_for_cloud(t))
                for g, t in rows]
    gold = [g for g, _, _ in measured]

    # ---------- 规则（全量） ----------
    rule_pred = [r.label for _, r, _ in measured]
    rule_m = metrics(gold, rule_pred)

    # ---------- 模型：交叉验证 ----------
    rng = random.Random(42)
    idx = list(range(len(measured)))
    rng.shuffle(idx)
    buckets = [[] for _ in range(FOLDS)]
    for pos, i in enumerate(idx):
        buckets[pos % FOLDS].append(i)

    cv_pred: List[str | None] = [None] * len(measured)
    cv_probs: List[Dict[str, float] | None] = [None] * len(measured)
    for fi, test_i in enumerate(buckets):
        train_i = [i for j, b in enumerate(buckets) if j != fi for i in b]
        fm = FeatureMap()
        Xa = build_matrix([(measured[i][1], measured[i][2],
                            rows[i][1]) for i in train_i],
                          fm, bigrams=True, min_df=2)
        ya = [LAB.index(gold[i]) for i in train_i]
        m = SoftmaxRegression(n_classes=3, l2=3e-4, lr=0.3, epochs=200, seed=42)
        m.fit(Xa, ya, LAB)
        for i in test_i:
            r = measured[i][1]
            vec = featurize(r, measured[i][2], rows[i][1], fm=fm, bigrams=True)
            probs = m.predict_proba(vec)
            cv_probs[i] = {lb: p for lb, p in zip(LAB, probs)}
            cv_pred[i] = LAB[max(range(3), key=lambda k: probs[k])]

    model_m = metrics(gold, [p or "neu" for p in cv_pred])

    # ---------- 融合策略 ----------
    strategies: Dict[str, List[str]] = {}

    # A 规则为主，模型只在规则没把握时改判（原策略）
    A = []
    for i, (g, r, _) in enumerate(measured):
        if rule_confident(r) or cv_pred[i] is None:
            A.append(r.label)
        else:
            probs = cv_probs[i] or {}
            best = max(probs, key=lambda k: probs[k]) if probs else r.label
            A.append(best if probs.get(best, 0) >= 0.55 else r.label)
    strategies["A 规则主+模型补(原策略)"] = A

    # B 模型高置信才覆盖规则
    B = []
    for i, (g, r, _) in enumerate(measured):
        probs = cv_probs[i] or {}
        best = max(probs, key=lambda k: probs[k]) if probs else r.label
        B.append(best if probs.get(best, 0) >= 0.70 else r.label)
    strategies["B 模型高置信才覆盖"] = B

    # C 按类别分工：正面信模型，负面/中性信规则
    C = []
    for i, (g, r, _) in enumerate(measured):
        probs = cv_probs[i] or {}
        best = max(probs, key=lambda k: probs[k]) if probs else "neu"
        if best == "pos" and probs.get("pos", 0) >= 0.5:
            C.append("pos")
        else:
            C.append(r.label)
    strategies["C 正面信模型/其余信规则"] = C

    # D 规则与模型一致才采纳，冲突时按规则
    D = []
    for i, (g, r, _) in enumerate(measured):
        p = cv_pred[i] or "neu"
        probs = cv_probs[i] or {}
        if p == r.label:
            D.append(r.label)
        elif probs.get(p, 0) >= 0.6 and not rule_confident(r):
            D.append(p)
        else:
            D.append(r.label)
    strategies["D 冲突时看把握度"] = D

    # ---------- 报告 ----------
    print("\n" + "=" * 70)
    print(f"{'方案':<26}{'准确率':>9}{'宏F1':>9}   {'pos F1':>8}{'neg F1':>8}")
    print("-" * 70)
    for name, m in (("规则（全量）", rule_m),
                    ("模型（5折交叉验证）", model_m)):
        print(f"{name:<26}{m['acc']:>8.1%}{m['macro_f1']:>9.3f}   "
              f"{m['per']['pos']['f1']:>8.3f}{m['per']['neg']['f1']:>8.3f}")
    print("-" * 70)
    best_name, best_f1 = None, -1
    for name, preds in strategies.items():
        m = metrics(gold, preds)
        print(f"{name:<26}{m['acc']:>8.1%}{m['macro_f1']:>9.3f}   "
              f"{m['per']['pos']['f1']:>8.3f}{m['per']['neg']['f1']:>8.3f}")
        if m["macro_f1"] > best_f1:
            best_name, best_f1 = name, m["macro_f1"]
    print("=" * 70)

    gain = best_f1 - rule_m["macro_f1"]
    print(f"\n规则宏F1 {rule_m['macro_f1']:.3f}，最佳融合 {best_name} "
          f"{best_f1:.3f}（{gain:+.3f}）")
    if gain > 0.02:
        print("→ 融合有实质价值，建议默认启用。")
    elif gain > 0.005:
        print("→ 融合略有提升，可作为可选项保留。")
    else:
        print("→ 融合无实质提升。规则改进后，模型的边际价值已经很小，")
        print("  建议不默认启用，把精力放在继续修规则上。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
