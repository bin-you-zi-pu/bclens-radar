"""用标注数据训练情感模型，并与规则引擎对比。

与 ``train_model.py`` 的区别
----------------------------
``train_model.py`` 用的是**规则弱标注**——实验证明那样训出来的模型只会复制规则
（准确率一模一样，top 特征全是规则输出）。

本脚本用的是**独立标注**（由语言模型逐条判断，不看规则结果），
因此可以真正回答「机器学习能否超过规则」。

数据划分
--------
* **训练集**：``data/ml_标注待办/*_labeled.tsv``（独立标注）
* **测试集**：``data/eval_set.tsv``（使用者人工标注，全程不参与训练）

测试集与训练集来源不同、且训练时完全不可见，所以对比结果可信。

用法::

    python tools/train_ml.py
    python tools/train_ml.py --folds 5      # 额外做交叉验证
    python tools/train_ml.py --save         # 训练后保存模型供 HybridEngine 使用
"""
from __future__ import annotations

import argparse
import glob
import json
import pathlib
import random
import sys
import time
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
from bclens.store.corpus import load_corpus

LABELS = [config.LABEL_POS, config.LABEL_NEG, config.LABEL_NEU]
# 训练数据目录（可多个）：只用蒸馏标注。
# **绝不能把 TEST_DIRS 放进来**——那样测试集就泄露进训练了，
# 之前写 ["data/distill_待标注", "data/ml_标注待办"] 时训练集读到了 500 条，
# 正是这个错误。
TRAIN_DIRS = ["data/distill_待标注"]
# 测试数据（**训练时绝不读取**）：使用者人工标注 + 之前那批独立标注
TEST_DIRS = ["data/ml_标注待办"]
GOLD = "data/eval_set.tsv"
CORPUS = "data/BV16io9YTEqH.jsonl"


def _read_labeled(dirs: Sequence[str]) -> List[Tuple[str, str]]:
    rows: List[Tuple[str, str]] = []
    for d in dirs:
        for path in sorted(glob.glob(str(_ROOT / d / "*_labeled.tsv"))):
            for line in pathlib.Path(path).read_text(encoding="utf-8").splitlines():
                if not line.strip() or line.startswith("#") or line.startswith("id\t"):
                    continue
                parts = line.split("\t")
                # 两种格式：distill 是 id/label/text；早期是 id/label/text/rule/score
                if len(parts) >= 3 and parts[1].strip() in LABELS:
                    rows.append((parts[1].strip(), parts[2].strip()))
    return rows


def load_annotations() -> List[Tuple[str, str]]:
    """读训练集（蒸馏标注）。"""
    return _read_labeled(TRAIN_DIRS)


def load_gold() -> List[Tuple[str, str]]:
    """读测试集：使用者人工标注 + 早前那批独立标注。

    两个来源都与训练集**不同**且训练时不可见，所以对比结果可信。
    """
    index: Dict[str, str] = {}
    path = _ROOT / CORPUS
    if path.is_file():
        for c in load_corpus(path):
            t = c.content.replace("\n", " ").strip()
            if t:
                index[t[:50]] = t
    rows = _read_labeled(TEST_DIRS)
    gp = _ROOT / GOLD
    if gp.is_file():
        for line in gp.read_text(encoding="utf-8").splitlines():
            if not line.strip() or line.startswith("#") or line.startswith("label"):
                continue
            parts = line.split("\t")
            if len(parts) >= 4 and parts[0].strip() in LABELS:
                snippet = parts[3].strip()
                rows.append((parts[0].strip(), index.get(snippet[:50], snippet)))
    # 去重（同一句可能在两处出现）
    seen: set = set()
    uniq: List[Tuple[str, str]] = []
    for lb, t in rows:
        k = t[:40]
        if k in seen:
            continue
        seen.add(k)
        uniq.append((lb, t))
    return uniq


def measure(engine, tokenizer, texts: Sequence[str]):
    return [(engine.analyze(t), tokenizer.cut_for_cloud(t)) for t in texts]


def confusion(gold: Sequence[str], pred: Sequence[str]) -> Dict[str, Any]:
    m: Dict[str, Dict[str, int]] = {g: {p: 0 for p in LABELS} for g in LABELS}
    for g, p in zip(gold, pred):
        m[g][p] += 1
    f1s = []
    per = {}
    for lb in LABELS:
        tp = m[lb][lb]
        fn = sum(m[lb][p] for p in LABELS if p != lb)
        fp = sum(m[g][lb] for g in LABELS if g != lb)
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
        f1s.append(f1)
        per[lb] = {"precision": round(prec, 3), "recall": round(rec, 3),
                   "f1": round(f1, 3)}
    return {"matrix": m, "per_label": per,
            "macro_f1": round(sum(f1s) / len(f1s), 4)}


def main() -> int:
    ap = argparse.ArgumentParser(description="用独立标注训练模型")
    ap.add_argument("--epochs", type=int, default=200)
    ap.add_argument("--lr", type=float, default=0.3)
    ap.add_argument("--l2", type=float, default=3e-4)
    ap.add_argument("--no-bigram", action="store_true")
    ap.add_argument("--min-df", type=int, default=2)
    ap.add_argument("--folds", type=int, default=0, help="额外做 K 折交叉验证")
    ap.add_argument("--save", action="store_true", help="保存模型")
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()
    bigrams = not args.no_bigram

    t0 = time.time()
    engine = default_engine()
    tokenizer = build_default_tokenizer()

    train = load_annotations()
    gold = load_gold()
    if not train:
        print(f"没有找到标注文件：{ANNO_DIR}/*_labeled.tsv")
        print("请先运行 tools/prepare_annotation.py 并完成标注。")
        return 1
    print(f"训练集 {len(train)} 条（独立标注）")
    print(f"测试集 {len(gold)} 条（使用者人工标注，训练时不可见）")
    from collections import Counter
    print("  训练集分布:", dict(Counter(lb for lb, _ in train)))
    print("  测试集分布:", dict(Counter(lb for lb, _ in gold)))

    tr = measure(engine, tokenizer, [t for _, t in train])
    te = measure(engine, tokenizer, [t for _, t in gold])

    fm = FeatureMap()
    X_tr = build_matrix([(r, tk, tx) for (r, tk), (_, tx) in zip(tr, train)],
                        fm, bigrams=bigrams, min_df=args.min_df)
    y_tr = [LABELS.index(lb) for lb, _ in train]
    X_te = [featurize(r, tk, tx, fm=fm, bigrams=bigrams)
            for (r, tk), (_, tx) in zip(te, gold)]
    y_te = [LABELS.index(lb) for lb, _ in gold]
    print(f"特征维度 {len(fm)}")

    # 规则基线
    rule_pred = [r.label for r, _ in te]
    rule_acc = sum(1 for p, (lb, _) in zip(rule_pred, gold) if p == lb) / max(1, len(gold))
    rule_cm = confusion([lb for lb, _ in gold], rule_pred)

    print(f"\n训练中（epochs={args.epochs} lr={args.lr} l2={args.l2}）…")
    model = SoftmaxRegression(n_classes=len(LABELS), l2=args.l2, lr=args.lr,
                              epochs=args.epochs, seed=args.seed)
    model.fit(X_tr, y_tr, LABELS, verbose=False)

    model_pred = [model.predict(x) for x in X_te]
    model_acc = sum(1 for p, (lb, _) in zip(model_pred, gold) if p == lb) / max(1, len(gold))
    model_cm = confusion([lb for lb, _ in gold], model_pred)

    # 训练集内准确率（看有没有欠拟合）
    train_pred = [model.predict(x) for x in X_tr]
    train_acc = sum(1 for p, y in zip(train_pred, y_tr) if LABELS.index(p) == y) / len(y_tr)

    print("\n" + "=" * 62)
    print(f"{'':<10}{'准确率':>10}{'宏F1':>10}")
    print("-" * 62)
    print(f"{'规则引擎':<10}{rule_acc:>9.1%}{rule_cm['macro_f1']:>10.3f}")
    print(f"{'机器学习':<10}{model_acc:>9.1%}{model_cm['macro_f1']:>10.3f}")
    print(f"（模型在训练集上的准确率 {train_acc:.1%}，"
          f"{'欠拟合' if train_acc < 0.9 else '已拟合'}）")
    d = model_acc - rule_acc
    print(f"\n差值 {d:+.1%}  "
          f"（{'机器学习有独立价值' if d > 0.02 else '无显著优势' if d > -0.02 else '不如规则'}）")
    print("=" * 62)

    print("\n各类别 F1：")
    for lb in LABELS:
        print(f"  {lb:<4} 规则 {rule_cm['per_label'][lb]['f1']:.3f}   "
              f"模型 {model_cm['per_label'][lb]['f1']:.3f}")

    # 模型改对了/改错了哪些
    fixed, broke = [], []
    for (lb, tx), rp, mp in zip(gold, rule_pred, model_pred):
        if rp == mp:
            continue
        (fixed if mp == lb else broke).append((lb, tx, rp, mp))
    print(f"\n模型改动 {len(fixed) + len(broke)} 条：改对 {len(fixed)}，改错 {len(broke)}")
    for title, items in (("改对了", fixed), ("改错了", broke)):
        if not items:
            continue
        print(f"\n  【{title}】")
        for lb, tx, rp, mp in items[:12]:
            print(f"    人工{lb} 规则{rp} → 模型{mp} ｜ {tx[:46]}")

    # 交叉验证（可选）
    if args.folds >= 2 and len(train) >= args.folds * 5:
        print(f"\n{args.folds} 折交叉验证（仅训练集内部，与规则同口径对比）…")
        rng = random.Random(args.seed)
        idx = list(range(len(train)))
        rng.shuffle(idx)
        buckets = [[] for _ in range(args.folds)]
        for pos, i in enumerate(idx):
            buckets[pos % args.folds].append(i)
        hits = 0
        total = 0
        cv_gold: List[str] = []
        cv_pred: List[str] = []
        for fi, test_i in enumerate(buckets):
            train_i = [i for j, b in enumerate(buckets) if j != fi for i in b]
            f2 = FeatureMap()
            Xa = build_matrix([(tr[i][0], tr[i][1], train[i][1]) for i in train_i],
                              f2, bigrams=bigrams, min_df=args.min_df)
            ya = [LABELS.index(train[i][0]) for i in train_i]
            Xb = [featurize(tr[i][0], tr[i][1], train[i][1], fm=f2, bigrams=bigrams)
                  for i in test_i]
            m = SoftmaxRegression(n_classes=len(LABELS), l2=args.l2, lr=args.lr,
                                  epochs=args.epochs, seed=args.seed)
            m.fit(Xa, ya, LABELS)
            for i, x in zip(test_i, Xb):
                p = m.predict(x)
                cv_gold.append(train[i][0])
                cv_pred.append(p)
                if p == train[i][0]:
                    hits += 1
            total += len(test_i)
        cv_cm = confusion(cv_gold, cv_pred)
        # 同口径的规则表现：规则无需训练，直接在这 500 条上看
        rule_pred_all = [r.label for r, _ in tr]
        rule_gold_all = [lb for lb, _ in train]
        rule_cm_all = confusion(rule_gold_all, rule_pred_all)
        rule_hit_all = sum(1 for a, b in zip(rule_gold_all, rule_pred_all) if a == b)
        print(f"  规则   准确率 {rule_hit_all / len(train):.1%}   "
              f"宏F1 {rule_cm_all['macro_f1']:.3f}")
        print(f"  模型   准确率 {hits / max(1, total):.1%}   "
              f"宏F1 {cv_cm['macro_f1']:.3f}")
        print("  （两者都在同一批数据上，规则无需训练故为全量结果）")
        print("\n  各类别 F1 对比：")
        for lb in LABELS:
            print(f"    {lb:<4} 规则 {rule_cm_all['per_label'][lb]['f1']:.3f}   "
                  f"模型 {cv_cm['per_label'][lb]['f1']:.3f}")

    if args.save:
        out = _ROOT / "bclens" / "ml" / "data"
        model.save(out / "sentiment_model.json")
        fm.save(out / "feature_map.json")
        meta = {
            "trained_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "train_size": len(train), "test_size": len(gold),
            "features": len(fm), "bigrams": bigrams,
            "labels": LABELS,
            "train_acc": round(train_acc, 4),
            "rule_acc": round(rule_acc, 4), "model_acc": round(model_acc, 4),
            "rule_macro_f1": rule_cm["macro_f1"],
            "model_macro_f1": model_cm["macro_f1"],
            "args": vars(args),
        }
        (out / "model_meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n模型已保存到 {out}")
    print(f"耗时 {time.time() - t0:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
