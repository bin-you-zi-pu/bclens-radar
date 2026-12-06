"""中性阈值扫描：用一半数据调参、另一半验证。

动机
----
在 500 条独立标注上，规则的错误里 **91 条是「正面被漏判成中性」**，
占全部错误近一半——说明中性带太宽，把弱正面表达吞掉了。

但不能直接在全部 500 条上挑最优阈值（那又是过拟合）。所以：
**A 半调参 → B 半验证**，只报告 B 半的结果。若两半结论一致，调整才可信。
"""
from __future__ import annotations

import collections
import glob
import pathlib
import random
import sys
from typing import Dict, List, Tuple

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bclens import config
from bclens.analysis.pipeline import default_engine

LAB = ("pos", "neg", "neu")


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


def score_at(samples, threshold: float, base: float,
             neg_threshold: float | None = None) -> Dict[str, float]:
    """按给定中性阈值重新判定，返回指标。

    引擎的自适应阈值是 ``base * (1 - 0.45 * intensity)``，
    这里按比例同步缩放 base。

    ``neg_threshold`` 给出时用**非对称阈值**：正面用 ``threshold``、
    负面用 ``neg_threshold``。之所以可能要非对称——中文的正面表达普遍更含蓄
    （「感觉可以当c了」「超级美味」），而负面表达更直白，用同一个阈值会
    要么漏掉正面、要么误抓负面。
    """
    ratio_p = threshold / base
    ratio_n = (neg_threshold if neg_threshold is not None else threshold) / base
    hit = 0
    m = {g: {p: 0 for p in LAB} for g in LAB}
    for gold, r in samples:
        base_thr = r.threshold or base
        tp = base_thr * ratio_p
        tn = base_thr * ratio_n
        if r.normalized > tp:
            pred = "pos"
        elif r.normalized < -tn:
            pred = "neg"
        else:
            pred = "neu"
        m[gold][pred] += 1
        if pred == gold:
            hit += 1
    f1s = []
    for lb in LAB:
        tp = m[lb][lb]
        fn = sum(m[lb][p] for p in LAB if p != lb)
        fp = sum(m[g][lb] for g in LAB if g != lb)
        pr = tp / (tp + fp) if tp + fp else 0.0
        rc = tp / (tp + fn) if tp + fn else 0.0
        f1s.append(2 * pr * rc / (pr + rc) if pr + rc else 0.0)
    return {"acc": hit / max(1, len(samples)), "macro_f1": sum(f1s) / 3,
            "pos_f1": f1s[0], "neg_f1": f1s[1], "neu_f1": f1s[2]}


def main() -> int:
    rows = load()
    engine = default_engine()
    print(f"载入 {len(rows)} 条独立标注，正在用当前规则引擎打分…")
    samples = [(g, engine.analyze(t)) for g, t in rows]

    rng = random.Random(42)
    idx = list(range(len(samples)))
    rng.shuffle(idx)
    half = len(idx) // 2
    A = [samples[i] for i in idx[:half]]        # 调参
    B = [samples[i] for i in idx[half:]]        # 验证

    base = config.NEUTRAL_THRESHOLD

    # ---- 第一轮：对称阈值 ----
    grid = [round(base * k, 3) for k in (1.4, 1.2, 1.0, 0.85, 0.7, 0.6, 0.5, 0.4)]
    print(f"\n【对称阈值】当前 {base}；网格 {grid}")
    print(f"{'阈值':>7}  {'A半 acc':>8} {'A半 mF1':>8}  |  {'B半 acc':>8} {'B半 mF1':>8}")
    print("-" * 58)
    best = None
    for thr in grid:
        a = score_at(A, thr, base)
        b = score_at(B, thr, base)
        if best is None or a["macro_f1"] > best[2]:
            best = (thr, thr, a["macro_f1"])
        print(f"{thr:>7.3f}  {a['acc']:>7.1%} {a['macro_f1']:>8.3f}  |  "
              f"{b['acc']:>7.1%} {b['macro_f1']:>8.3f}")

    # ---- 第二轮：非对称阈值 ----
    pos_grid = [round(base * k, 3) for k in (1.0, 0.85, 0.7, 0.6, 0.5)]
    neg_grid = [round(base * k, 3) for k in (1.4, 1.2, 1.0, 0.85, 0.7)]
    print(f"\n【非对称阈值】正面 {pos_grid} × 负面 {neg_grid}")
    print(f"{'正/负':>14}  {'A半 mF1':>8}  |  {'B半 acc':>8} {'B半 mF1':>8}")
    print("-" * 58)
    best_asym = None
    for pt in pos_grid:
        for nt in neg_grid:
            a = score_at(A, pt, base, nt)
            b = score_at(B, pt, base, nt)
            if best_asym is None or a["macro_f1"] > best_asym[2]:
                best_asym = (pt, nt, a["macro_f1"], b)
            print(f"{pt:>6.3f}/{nt:<6.3f}  {a['macro_f1']:>8.3f}  |  "
                  f"{b['acc']:>7.1%} {b['macro_f1']:>8.3f}")

    cur_b = score_at(B, base, base)
    print("\n" + "=" * 58)
    print(f"B 半（未参与调参）基线：准确率 {cur_b['acc']:.1%}  宏F1 {cur_b['macro_f1']:.3f}")
    for name, cfg in (("对称最优", best), ("非对称最优", best_asym)):
        if cfg is None:
            continue
        if name == "对称最优":
            b = score_at(B, cfg[0], base)
            print(f"{name}（正{cfg[0]} 负{cfg[1]}）：宏F1 {b['macro_f1']:.3f}  "
                  f"（{b['macro_f1'] - cur_b['macro_f1']:+.3f}）")
        else:
            b = cfg[3]
            print(f"{name}（正{cfg[0]} 负{cfg[1]}）：宏F1 {b['macro_f1']:.3f}  "
                  f"（{b['macro_f1'] - cur_b['macro_f1']:+.3f}）")
            print(f"    各类别 F1：pos {b['pos_f1']:.3f}  neg {b['neg_f1']:.3f}  "
                  f"neu {b['neu_f1']:.3f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
