"""训练情感分类模型。

用法::

    python tools/train_model.py                 # 训练并评估
    python tools/train_model.py --epochs 200    # 调整轮数
    python tools/train_model.py --no-bigram     # 只用 unigram

设计要点
--------
**训练集与测试集必须来自不同来源**，否则无法判断模型是否真的有用：

* **训练集** —— 语料全量由**规则引擎**自动标注（弱监督）。
  规则引擎在大规模语料上的判断整体可靠，可以当作噪声标签来源。
* **测试集** —— 人工逐条标注的那批（``data/eval_set.tsv``），**不参与训练**。

于是「模型准确率 vs 规则准确率」的比较才有意义：模型若只在拟合规则，
它不会超过规则；只有当它从文本特征里学到了规则没覆盖的模式，才会更高。

这本质上是**知识蒸馏 + 残差学习**：模型学的主要是「规则在哪些情况下会错」。
"""
from __future__ import annotations

import argparse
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

LABEL_ORDER = [config.LABEL_POS, config.LABEL_NEG, config.LABEL_NEU]
CORPUS = "data/BV16io9YTEqH.jsonl"
GOLD = "data/eval_set.tsv"


def load_gold() -> List[Tuple[str, str]]:
    """读人工标注集，返回 [(标签, 全文), ...]。"""
    rows: List[Tuple[str, str]] = []
    path = _ROOT / GOLD
    if not path.is_file():
        return rows
    # 语料前缀索引：标注文件里存的是截断文本，还原成完整正文
    index: Dict[str, str] = {}
    for c in load_corpus(_ROOT / CORPUS):
        t = c.content.replace("\n", " ").strip()
        if t:
            index[t[:50]] = t
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#") or line.startswith("label"):
            continue
        parts = line.split("\t")
        if len(parts) >= 4 and parts[0].strip() in LABEL_ORDER:
            snippet = parts[3].strip()
            rows.append((parts[0].strip(), index.get(snippet[:50], snippet)))
    return rows


def measure(engine, tokenizer, texts: Sequence[str]) -> List[Tuple[Any, List[str]]]:
    out = []
    for t in texts:
        r = engine.analyze(t)
        out.append((r, tokenizer.cut_for_cloud(t)))
    return out


def gold_cross_validation(engine, tokenizer, gold, folds: int = 5,
                          bigrams: bool = True, l2: float = 2e-3,
                          lr: float = 0.35, epochs: int = 150,
                          seed: int = 42, verbose: bool = False) -> Dict[str, Any]:
    """只在人工标注集上做 k-fold 交叉验证。

    **为什么必须单独做这件事**：如果把「规则弱标注」当训练集，模型学到的
    只是复制规则（实测准确率与规则一模一样，top 特征全是规则输出）。
    只有在**标签独立于规则**的数据上训练和评估，才能回答
    「文本特征 + 机器学习」本身有没有价值。

    代价是样本极少（68 条做 5 折，每折只训练 ~54 条），结论只是趋势性的。
    """
    rng = random.Random(seed)
    idx = list(range(len(gold)))
    rng.shuffle(idx)
    folds = max(2, min(folds, len(gold)))

    buckets: List[List[int]] = [[] for _ in range(folds)]
    for pos, i in enumerate(idx):
        buckets[pos % folds].append(i)

    model_hits = rule_hits = 0
    total = 0
    per_fold: List[Dict[str, Any]] = []
    for fi, test_idx in enumerate(buckets):
        train_idx = [i for j, b in enumerate(buckets) if j != fi for i in b]
        train_texts = [gold[i][1] for i in train_idx]
        train_lab = [gold[i][0] for i in train_idx]
        test_texts = [gold[i][1] for i in test_idx]
        test_lab = [gold[i][0] for i in test_idx]

        tr = measure(engine, tokenizer, train_texts)
        te = measure(engine, tokenizer, test_texts)

        fm = FeatureMap()
        X_tr = build_matrix([(r, tk, tx) for (r, tk), tx in zip(tr, train_texts)],
                            fm, bigrams=bigrams)
        y_tr = [LABEL_ORDER.index(lb) for lb in train_lab]
        X_te = [featurize(r, tk, tx, fm=fm, bigrams=bigrams)
                for (r, tk), tx in zip(te, test_texts)]

        m = SoftmaxRegression(n_classes=len(LABEL_ORDER), l2=l2, lr=lr,
                              epochs=epochs, seed=seed)
        m.fit(X_tr, y_tr, LABEL_ORDER, verbose=verbose)
        preds = [m.predict(x) for x in X_te]

        mh = sum(1 for p, lb in zip(preds, test_lab) if p == lb)
        rh = sum(1 for (r, _), lb in zip(te, test_lab) if r.label == lb)
        model_hits += mh
        rule_hits += rh
        total += len(test_lab)
        per_fold.append({"fold": fi, "n": len(test_lab),
                         "model": mh, "rule": rh, "features": len(fm)})

    return {"n": total, "model_hits": model_hits, "rule_hits": rule_hits,
            "model_acc": model_hits / max(1, total),
            "rule_acc": rule_hits / max(1, total),
            "per_fold": per_fold}


def main() -> int:
    ap = argparse.ArgumentParser(description="训练情感分类模型")
    ap.add_argument("--epochs", type=int, default=150)
    ap.add_argument("--lr", type=float, default=0.35)
    ap.add_argument("--l2", type=float, default=2e-3)
    ap.add_argument("--no-bigram", action="store_true")
    ap.add_argument("--min-df", type=int, default=1, help="词的最小文档频率")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--gold-cv", type=int, default=0, metavar="K",
                    help="只用人标注做 K 折交叉验证（标签独立于规则，"
                         "用于判断机器学习是否有独立价值）")
    args = ap.parse_args()

    bigrams = not args.no_bigram
    t0 = time.time()
    engine = default_engine()
    tokenizer = build_default_tokenizer()

    # ---------------- 训练集：规则弱标注 ----------------
    corpus = load_corpus(_ROOT / CORPUS)
    texts = [c.content.replace("\n", " ").strip() for c in corpus]
    texts = [t for t in texts if t]
    print(f"语料 {len(texts)} 条，正在用规则引擎打弱标签…")
    measured = measure(engine, tokenizer, texts)
    train_samples = [(r, tk, tx) for (r, tk), tx in zip(measured, texts)]
    y_train = [LABEL_ORDER.index(r.label) for r, _, _ in train_samples]
    print(f"  弱标签分布: " + "  ".join(
        f"{lb} {y_train.count(i)}" for i, lb in enumerate(LABEL_ORDER)))

    # ---------------- 测试集：人工标注 ----------------
    gold = load_gold()
    print(f"人工标注 {len(gold)} 条（不参与训练）")
    gold_measured = measure(engine, tokenizer, [t for _, t in gold])
    y_gold = [LABEL_ORDER.index(lb) for lb, _ in gold]

    # ---- 模式：只用人标注做交叉验证 ----
    if args.gold_cv:
        print(f"\n{'=' * 56}")
        print(f"人工标注集交叉验证（{args.gold_cv} 折，标签独立于规则）")
        print("=" * 56)
        r = gold_cross_validation(engine, tokenizer, gold, folds=args.gold_cv,
                                  bigrams=bigrams, l2=args.l2, lr=args.lr,
                                  epochs=args.epochs, seed=args.seed,
                                  verbose=False)
        for f in r["per_fold"]:
            print(f"  第{f['fold'] + 1}折  n={f['n']:<3}  "
                  f"模型 {f['model']}/{f['n']}  规则 {f['rule']}/{f['n']}  "
                  f"特征 {f['features']}")
        print("-" * 56)
        print(f"合计  模型 {r['model_hits']}/{r['n']} = {r['model_acc']:.1%}"
              f"   规则 {r['rule_hits']}/{r['n']} = {r['rule_acc']:.1%}")
        d = r["model_acc"] - r["rule_acc"]
        print(f"差值  {d:+.1%}  "
              f"（{'模型有独立价值' if d > 0.02 else '无显著优势' if d > -0.02 else '模型更差'}）")
        if r["model_acc"] <= r["rule_acc"] + 0.02:
            print("\n结论：在当前标注量下，机器学习没有超越规则。")
            print("      原因是样本太少（每次训练仅 ~50 条），模型无法从文本特征里")
            print("      学到稳定模式——它只能要么复制规则、要么噪声拟合。")
            print("      要让它发挥作用，需要先把人工标注扩到 300~500 条。")
        return 0

    # 规则引擎在人工标注集上的准确率（基线）
    rule_hit = sum(1 for (lb, _), (r, _) in zip(gold, gold_measured)
                   if r.label == lb)
    rule_acc = rule_hit / max(1, len(gold))
    print(f"\n规则引擎基线准确率: {rule_hit}/{len(gold)} = {rule_acc:.1%}")

    # ---------------- 特征 ----------------
    fm = FeatureMap()
    X_train = build_matrix(train_samples, fm, bigrams=bigrams,
                           min_df=args.min_df)
    X_test = [featurize(r, tk, tx, fm=fm, bigrams=bigrams)
              for (r, tk), (_, tx) in zip(gold_measured, gold)]
    print(f"特征维度: {len(fm)}")

    # ---------------- 训练 ----------------
    print(f"\n训练 softmax 回归（epochs={args.epochs} lr={args.lr} "
          f"l2={args.l2}）…")
    model = SoftmaxRegression(n_classes=len(LABEL_ORDER), l2=args.l2,
                              lr=args.lr, epochs=args.epochs, seed=args.seed)
    model.fit(X_train, y_train, LABEL_ORDER, verbose=True)

    # ---------------- 评估 ----------------
    preds = [model.predict(x) for x in X_test]
    model_hit = sum(1 for p, (lb, _) in zip(preds, gold) if p == lb)
    model_acc = model_hit / max(1, len(gold))
    print(f"\n{'=' * 56}")
    print(f"规则引擎: {rule_hit}/{len(gold)} = {rule_acc:.1%}")
    print(f"机器学习: {model_hit}/{len(gold)} = {model_acc:.1%}")
    delta = model_acc - rule_acc
    print(f"差值    : {delta:+.1%}  "
          f"（{'模型更好' if delta > 0.01 else '模型没优势' if delta > -0.01 else '模型更差'}）")
    print("=" * 56)

    # 逐条对比，看模型改对了哪些、改错了哪些
    changed = [(lb, tx, r.label, p) for (lb, tx), (r, _), p
               in zip(gold, gold_measured, preds) if r.label != p]
    if changed:
        print(f"\n模型与规则判定不同的 {len(changed)} 条：")
        for lb, tx, rl, p in changed[:16]:
            mark = "✓" if p == lb else "✗"
            print(f"  {mark} 人工{lb} 规则{rl} → 模型{p} ｜ {tx[:44]}")

    # ---------------- 保存 ----------------
    out_dir = _ROOT / "bclens" / "ml" / "data"
    model.save(out_dir / "sentiment_model.json")
    fm.save(out_dir / "feature_map.json")
    meta = {
        "trained_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "train_size": len(train_samples),
        "test_size": len(gold),
        "features": len(fm),
        "bigrams": bigrams,
        "rule_acc": round(rule_acc, 4),
        "model_acc": round(model_acc, 4),
        "labels": LABEL_ORDER,
        "args": vars(args),
    }
    (out_dir / "model_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n模型已保存: {out_dir}")
    print(f"耗时 {time.time() - t0:.1f}s")

    names = {i: n for i, n in fm.idx_to_name.items()}
    print("\n模型学到的 top 特征（绝对值最大的权重）：")
    for label, name, w in model.top_features(names, k=18):
        print(f"  {label:<4} {name:<26} {w:+.3f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
