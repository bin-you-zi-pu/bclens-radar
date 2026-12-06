"""用外部大规模中文情感语料训练，检验能否迁移到二游社区语料。

思路
----
公开数据集（酒店/外卖评论）是**二分类**且每条都带情感；我们的语料是
**三分类**且 66% 是中性。两者不能直接互换，但可以这样用：

    外部数据学到的是「中文里哪些表达带情感、是正还是负」——
    这正是我们规则词典想手工穷举的东西。用一个在大规模数据上训练的
    正负判别器给出情感强度，再用阈值切出中性。

评估仍在**500 条独立标注**上（与规则、小模型同口径），这样才能回答
「换更大的数据是否真能提升」。

用法::

    python tools/train_external.py
    python tools/train_external.py --external-weight 1.0 --finetune
"""
from __future__ import annotations

import argparse
import csv
import glob
import math
import pathlib
import random
import sys
from typing import Dict, List, Sequence, Tuple

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bclens.ml.classifier import SoftmaxRegression
from bclens.ml.features import FeatureMap, featurize
from bclens.nlp.tokenizer import build_default_tokenizer

LAB = ("pos", "neg", "neu")
EXTERNAL = ["data/external/ChnSentiCorp_htl_all.csv",
            "data/external/waimai_10k.csv"]
GOLD_DIR = "data/ml_标注待办"


def load_external(limit_per_file: int = 0) -> List[Tuple[str, str]]:
    """读外部数据集。原始标签 1=正面、0=负面。"""
    rows: List[Tuple[str, str]] = []
    for rel in EXTERNAL:
        p = _ROOT / rel
        if not p.is_file():
            print(f"  跳过（不存在）: {rel}")
            continue
        with p.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f)
            next(reader, None)
            got = 0
            for r in reader:
                if len(r) < 2 or not r[1].strip():
                    continue
                rows.append(("pos" if r[0].strip() == "1" else "neg", r[1].strip()))
                got += 1
                if limit_per_file and got >= limit_per_file:
                    break
        print(f"  {rel}: {got} 条")
    return rows


def load_gold() -> List[Tuple[str, str]]:
    rows = []
    for p in sorted(glob.glob(str(_ROOT / GOLD_DIR / "*_labeled.tsv"))):
        for line in pathlib.Path(p).read_text(encoding="utf-8").splitlines():
            if not line.strip() or line.startswith("#") or line.startswith("id\t"):
                continue
            f = line.split("\t")
            if len(f) >= 5 and f[1].strip() in LAB:
                rows.append((f[1].strip(), f[2].strip()))
    return rows


def metrics(gold: Sequence[str], pred: Sequence[str]) -> Dict[str, float]:
    import collections
    m = collections.Counter(zip(gold, pred))
    f1s = []
    per = {}
    for lb in LAB:
        tp = m[(lb, lb)]
        fn = sum(m[(lb, x)] for x in LAB if x != lb)
        fp = sum(m[(x, lb)] for x in LAB if x != lb)
        pr = tp / (tp + fp) if tp + fp else 0.0
        rc = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * pr * rc / (pr + rc) if pr + rc else 0.0
        f1s.append(f1)
        per[lb] = f1
    acc = sum(1 for a, b in zip(gold, pred) if a == b) / max(1, len(gold))
    return {"acc": acc, "macro_f1": sum(f1s) / 3, **per}


def main() -> int:
    ap = argparse.ArgumentParser(description="用外部语料训练并检验迁移")
    ap.add_argument("--limit", type=int, default=0, help="每个文件最多用多少条")
    ap.add_argument("--epochs", type=int, default=60)
    ap.add_argument("--min-df", type=int, default=3,
                    help="词的最小文档频率（大规模数据下应调高以压缩特征）")
    ap.add_argument("--threshold", type=float, default=0.75,
                    help="判定中性的概率边界：正负概率都低于此值算中性")
    ap.add_argument("--finetune", action="store_true",
                    help="再用 500 条游戏标注微调一轮")
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    tk = build_default_tokenizer()

    print("载入外部中文情感语料…")
    ext = load_external(args.limit)
    if not ext:
        print("没有可用外部数据。请先下载到 data/external/。")
        return 1
    print(f"  合计 {len(ext)} 条")

    gold = load_gold()
    print(f"载入游戏社区标注 {len(gold)} 条（评估用，不参与训练）")

    # ---- 外部数据特征（只学中文情感的通用规律）----
    print("\n提取特征…")
    ext_tokens = [tk.cut_for_cloud(t) for _, t in ext]
    fm = FeatureMap()
    from collections import Counter
    df: Counter = Counter()
    for toks in ext_tokens:
        df.update(set(toks))
    for name, c in sorted(df.items()):
        if c >= args.min_df:
            fm.add(f"w.{name}")
    print(f"  外部数据特征维度 {len(fm)}")

    X_ext = []
    for (_, text), toks in zip(ext, ext_tokens):
        vec: Dict[int, float] = {}
        for t in toks:
            i = fm.name_to_idx.get(f"w.{t}")
            if i is not None:
                vec[i] = vec.get(i, 0.0) + 1.0
        X_ext.append(vec)
    # labels 的顺序必须与 y 的取值对齐：index 0 = "pos"、index 1 = "neg"。
    # 之前写成 `1 if pos` 而 labels 是 ["pos","neg"]，标签整体反了，
    # 导致模型在它自己的数据上只有 22% 准确率（低于随机猜测）。
    y_ext = [0 if lb == "pos" else 1 for lb, _ in ext]
    model = SoftmaxRegression(n_classes=2, l2=1e-4, lr=0.25,
                              epochs=args.epochs, seed=args.seed)
    model.fit(X_ext, y_ext, ["pos", "neg"], verbose=False)

    # ---- 在游戏标注上评估 ----
    def predict(text: str) -> Tuple[str, float, float]:
        toks = tk.cut_for_cloud(text)
        vec: Dict[int, float] = {}
        for t in toks:
            i = fm.name_to_idx.get(f"w.{t}")
            if i is not None:
                vec[i] = vec.get(i, 0.0) + 1.0
        probs = model.predict_proba(vec)
        p_pos, p_neg = probs[0], probs[1]
        if p_pos >= args.threshold and p_pos >= p_neg:
            return "pos", p_pos, p_neg
        if p_neg >= args.threshold and p_neg > p_pos:
            return "neg", p_pos, p_neg
        return "neu", p_pos, p_neg

    gold_texts = [t for _, t in gold]
    gold_labels = [g for g, _ in gold]

    # 扫阈值：二分类模型没有「中性」概念，靠概率边界切出来，
    # 这个边界对最终指标影响很大，必须扫一遍才知道迁移的真实上限。
    print(f"\n{'=' * 62}")
    print(f"{'方案':<22}{'准确率':>10}{'宏F1':>9}   {'pos':>6}{'neg':>6}{'neu':>6}")
    print("-" * 62)
    best = None
    for thr in (0.5, 0.6, 0.7, 0.8, 0.9, 0.95):
        preds = []
        for t in gold_texts:
            toks = tk.cut_for_cloud(t)
            vec: Dict[int, float] = {}
            for tok in toks:
                i = fm.name_to_idx.get(f"w.{tok}")
                if i is not None:
                    vec[i] = vec.get(i, 0.0) + 1.0
            probs = model.predict_proba(vec)
            pp, pn = probs[0], probs[1]
            if pp >= thr and pp >= pn:
                preds.append("pos")
            elif pn >= thr and pn > pp:
                preds.append("neg")
            else:
                preds.append("neu")
        mm = metrics(gold_labels, preds)
        mark = ""
        if best is None or mm["macro_f1"] > best[1]:
            best = (thr, mm["macro_f1"])
            mark = "  ←"
        print(f"{'外部迁移 thr=' + str(thr):<22}{mm['acc']:>9.1%}{mm['macro_f1']:>10.3f}   "
              f"{mm['pos']:>6.3f}{mm['neg']:>6.3f}{mm['neu']:>6.3f}{mark}")
    print("-" * 62)
    print(f"外部迁移最优阈值 {best[0]}，宏F1 {best[1]:.3f}")

    # 对照：仅用游戏标注训练（必须交叉验证，否则是训练集准确率，没有意义）
    if args.finetune:
        gold_tokens = [tk.cut_for_cloud(t) for t in gold_texts]
        rng = random.Random(args.seed)
        idx = list(range(len(gold)))
        rng.shuffle(idx)
        folds = 5
        buckets = [[] for _ in range(folds)]
        for p, i in enumerate(idx):
            buckets[p % folds].append(i)
        cv_pred: List[str | None] = [None] * len(gold)
        for fi, test_i in enumerate(buckets):
            train_i = [i for j, b in enumerate(buckets) if j != fi for i in b]
            f2 = FeatureMap()
            for i in train_i:
                for t in gold_tokens[i]:
                    f2.add(f"w.{t}")
            Xa = []
            for i in train_i:
                vec: Dict[int, float] = {}
                for t in gold_tokens[i]:
                    j = f2.name_to_idx[f"w.{t}"]
                    vec[j] = vec.get(j, 0.0) + 1.0
                Xa.append(vec)
            m2 = SoftmaxRegression(n_classes=3, l2=3e-4, lr=0.3, epochs=200,
                                   seed=args.seed)
            m2.fit(Xa, [LAB.index(gold_labels[i]) for i in train_i], list(LAB))
            for i in test_i:
                vec = {}
                for t in gold_tokens[i]:
                    j = f2.name_to_idx.get(f"w.{t}")
                    if j is not None:
                        vec[j] = vec.get(j, 0.0) + 1.0
                cv_pred[i] = m2.predict(vec)
        m_ft = metrics(gold_labels, [p or "neu" for p in cv_pred])
        print(f"{'仅游戏标注(5折CV)':<22}{m_ft['acc']:>9.1%}{m_ft['macro_f1']:>10.3f}   "
              f"{m_ft['pos']:>6.3f}{m_ft['neg']:>6.3f}{m_ft['neu']:>6.3f}")
    print("=" * 62)

    print("\n外部模型学到的 top 词（权重最大）：")
    names = {i: n.replace("w.", "") for i, n in fm.idx_to_name.items()}
    for label, name, w in model.top_features(names, k=20):
        print(f"  {label:<4} {name:<14} {w:+.3f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
