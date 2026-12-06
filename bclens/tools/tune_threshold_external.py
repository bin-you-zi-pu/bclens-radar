"""在**外部公开数据集**上扫正/负阈值，找更好的工作点。

为什么在外部数据上调
--------------------
项目自己的 500 条标注全是二游，词典也是为二游调的。在那上面调阈值等于
「用同一份数据既当考卷又当答案」。这里用两个公开集：

* **waimai_10k**（外卖评价 11987 条，正 4000 / 负 7987）——口语、短句，最接近评论区；
* **ChnSentiCorp**（酒店评论 7765 条，正 5322 / 负 2443）——书面语，用来检查稳定性。

评估口径
--------
公开集是纯二分类（没有中性），直接算三分类准确率会冤枉引擎。所以主口径是：

* **覆盖率**：引擎敢判正/负的比例；
* **极性准确率**：在敢判的那部分里对多少；
* **负/正 F1**：中性一律记为漏判。

同时把二游 500 条也带上，看调阈值会不会把原来的成绩弄坏。
"""
from __future__ import annotations

import csv
import pathlib
import sys
from typing import List, Sequence, Tuple

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def load_binary(path: pathlib.Path) -> List[Tuple[str, str]]:
    rows = []
    with path.open(encoding="utf-8-sig", newline="") as fh:
        for r in csv.DictReader(fh):
            lab = (r.get("label") or "").strip()
            txt = (r.get("review") or "").strip()
            if lab in ("0", "1") and txt:
                rows.append(("pos" if lab == "1" else "neg", txt))
    return rows


def load_multi() -> List[Tuple[str, str]]:
    """二游 500 条人工标注（三分类）。"""
    import glob
    out = []
    for f in sorted(glob.glob(str(ROOT / "data" / "ml_标注待办" / "batch_*_labeled.tsv"))):
        lines = [l for l in pathlib.Path(f).read_text(encoding="utf-8-sig").splitlines()
                 if l.strip() and not l.startswith("#")]
        for r in csv.DictReader(lines, delimiter="\t"):
            lab = (r.get("label") or "").strip()
            txt = (r.get("text") or "").strip()
            if lab in ("pos", "neg", "neu") and txt:
                out.append((lab, txt))
    return out


def score_all(eng, rows) -> Tuple[np.ndarray, np.ndarray]:
    norms, intens = [], []
    for _, text in rows:
        r = eng.analyze(text)
        norms.append(r.normalized)
        intens.append(r.intensity)
    return np.array(norms), np.array(intens)


def labels_at(norms, intens, pos_th: float, neg_th: float) -> np.ndarray:
    adaptive = 1.0 - 0.45 * intens
    out = np.full(len(norms), "neu", dtype=object)
    out[norms > pos_th * adaptive] = "pos"
    out[norms < -neg_th * adaptive] = "neg"
    return out


def binary_metrics(golds: np.ndarray, preds: np.ndarray) -> dict:
    n = len(golds)
    covered = preds != "neu"
    cov = covered.mean()
    acc_cov = (preds[covered] == golds[covered]).mean() if covered.any() else 0.0
    per = {}
    for lab in ("pos", "neg"):
        tp = int(((golds == lab) & (preds == lab)).sum())
        fp = int(((golds != lab) & (preds == lab)).sum())
        fn = int(((golds == lab) & (preds != lab)).sum())
        pr = tp / (tp + fp) if tp + fp else 0.0
        rc = tp / (tp + fn) if tp + fn else 0.0
        per[lab] = (pr, rc, 2 * pr * rc / (pr + rc) if pr + rc else 0.0)
    return {"cov": cov, "acc_cov": acc_cov, "per": per,
            "macro": (per["pos"][2] + per["neg"][2]) / 2,
            "strict": float((preds == golds).mean())}


def multi_metrics(golds: np.ndarray, preds: np.ndarray) -> dict:
    acc = float((preds == golds).mean())
    per = {}
    for lab in ("pos", "neg", "neu"):
        tp = int(((golds == lab) & (preds == lab)).sum())
        fp = int(((golds != lab) & (preds == lab)).sum())
        fn = int(((golds == lab) & (preds != lab)).sum())
        pr = tp / (tp + fp) if tp + fp else 0.0
        rc = tp / (tp + fn) if tp + fn else 0.0
        per[lab] = (pr, rc, 2 * pr * rc / (pr + rc) if pr + rc else 0.0)
    return {"strict": acc, "per": per,
            "macro": sum(v[2] for v in per.values()) / 3}


def main() -> int:
    from bclens import config
    from bclens.analysis.pipeline import default_engine

    eng = default_engine()
    print(f"分词后端：{getattr(eng.tokenizer, 'backend', '?')}\n")

    data = {}
    for name, path in (("waimai", ROOT / "data" / "external" / "waimai_10k.csv"),
                       ("chinsenti", ROOT / "data" / "external" / "ChnSentiCorp_htl_all.csv")):
        if path.is_file():
            rows = load_binary(path)
            print(f"载入 {name}: {len(rows)} 条，打分中…", flush=True)
            norms, intens = score_all(eng, rows)
            data[name] = (np.array([g for g, _ in rows]), norms, intens)
    rows3 = load_multi()
    if rows3:
        print(f"载入 二游标注: {len(rows3)} 条，打分中…", flush=True)
        norms, intens = score_all(eng, rows3)
        data["二游"] = (np.array([g for g, _ in rows3]), norms, intens)

    P0, N0 = config.POSITIVE_THRESHOLD, config.NEUTRAL_THRESHOLD
    print(f"\n当前阈值：正 {P0} / 负 {N0}\n")
    print(f"{'数据集':<10}{'严格准确':>9}{'覆盖率':>8}{'极性准确':>9}"
          f"{'负P':>7}{'负R':>7}{'负F1':>7}{'宏F1':>7}")
    print("-" * 68)
    base = {}
    for name, (golds, norms, intens) in data.items():
        preds = labels_at(norms, intens, P0, N0)
        m = (multi_metrics if name == "二游" else binary_metrics)(golds, preds)
        base[name] = m
        if name == "二游":
            print(f"{name:<10}{m['strict']:>9.1%}{'-':>8}{'-':>9}"
                  f"{m['per']['neg'][0]:>7.2f}{m['per']['neg'][1]:>7.2f}"
                  f"{m['per']['neg'][2]:>7.2f}{m['macro']:>7.3f}")
        else:
            print(f"{name:<10}{m['strict']:>9.1%}{m['cov']:>8.1%}{m['acc_cov']:>9.1%}"
                  f"{m['per']['neg'][0]:>7.2f}{m['per']['neg'][1]:>7.2f}"
                  f"{m['per']['neg'][2]:>7.2f}{m['macro']:>7.3f}")

    # ---- 网格扫描（只在外卖上找点，酒店上验证）----
    print("\n扫描中…", flush=True)
    golds_w, norms_w, intens_w = data["waimai"]
    results = []
    for pt in np.arange(0.03, 0.161, 0.01):
        for nt in np.arange(0.05, 0.201, 0.01):
            preds = labels_at(norms_w, intens_w, pt, nt)
            m = binary_metrics(golds_w, preds)
            results.append((float(pt), float(nt), m))

    def show(tag: str, cand: list) -> None:
        print(f"\n=== {tag} ===")
        print(f"{'正阈':>6}{'负阈':>6}{'严格准确':>9}{'覆盖':>7}{'极性准确':>9}"
              f"{'负P':>6}{'负R':>6}{'负F1':>6}{'宏F1':>7}")
        for pt, nt, m in cand:
            print(f"{pt:>6.2f}{nt:>6.2f}{m['strict']:>9.1%}{m['cov']:>7.1%}"
                  f"{m['acc_cov']:>9.1%}{m['per']['neg'][0]:>6.2f}"
                  f"{m['per']['neg'][1]:>6.2f}{m['per']['neg'][2]:>6.2f}"
                  f"{m['macro']:>7.3f}")

    by_macro = sorted(results, key=lambda x: -x[2]["macro"])[:5]
    show("外卖集：宏F1 最高的 5 组", by_macro)

    feas = [r for r in results
            if r[2]["per"]["neg"][1] >= 0.60 and r[2]["per"]["neg"][0] >= 0.75]
    feas.sort(key=lambda x: -x[2]["macro"])
    if feas:
        show("外卖集：负召回≥60% 且 负精确≥75% 的可行解（按宏F1）", feas[:5])
    else:
        print("\n（没有同时满足「负召回≥60% 且 负精确≥75%」的组合，说明这是个硬约束）")
        near = sorted(results, key=lambda x: -(x[2]["per"]["neg"][1] * 2 +
                                               x[2]["per"]["neg"][0]))[:5]
        show("外卖集：最接近约束的 5 组", near)

    if by_macro:
        pt, nt, _ = by_macro[0]
        print(f"\n=== 用最优组（正 {pt:.2f} / 负 {nt:.2f}）回测另外两个集 ===")
        for name, (golds, norms, intens) in data.items():
            preds = labels_at(norms, intens, pt, nt)
            m = (multi_metrics if name == "二游" else binary_metrics)(golds, preds)
            if name == "二游":
                print(f"  {name:<10} 严格 {m['strict']:.1%}  宏F1 {m['macro']:.3f}"
                      f"  neg F1 {m['per']['neg'][2]:.2f}")
            else:
                print(f"  {name:<10} 严格 {m['strict']:.1%}  覆盖 {m['cov']:.1%}"
                      f"  极性准确 {m['acc_cov']:.1%}  宏F1 {m['macro']:.3f}"
                      f"  negR {m['per']['neg'][1]:.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
