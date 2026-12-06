# -*- coding: utf-8 -*-
"""在同一批人工标注上对比四种判定策略：纯规则 / 纯模型 / 模型优先 / 加权融合。

为什么要这个脚本
----------------
``bclens`` 里现在同时存在规则引擎和微调好的预训练模型，但**哪个更好、融合
有没有用，不能靠感觉**。这个脚本用同一批独立人工标注、同一套指标口径，
把四种策略并列算一遍。

指标口径
--------
* 数据：``data/ml_标注待办/*_labeled.tsv``（人工标注，可信）；
* 指标：准确率、宏平均 F1、各类 P/R/F1；
* **多数类基线**一并报出——这 500 条里中性占多数，什么模型都不做全判中性
  也有约 66%，不报这个数的准确率没有意义；
* 负面 F1 单独强调：差评漏检是业务上最贵的错误。

用法::

    python tools/eval_fusion.py                    # 全部策略
    python tools/eval_fusion.py --only blend       # 只跑某个策略
    python tools/eval_fusion.py --detail           # 额外列出被改判的样例
"""
from __future__ import annotations

import argparse
import collections
import copy
import glob
import json
import pathlib
import sys
import time
from typing import Any, Dict, List, Sequence, Tuple

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

LABELS = ("pos", "neg", "neu")
LABEL_ZH = {"pos": "正面", "neg": "负面", "neu": "中性"}
PATTERN = "data/ml_标注待办/*_labeled.tsv"
ALL_STRATEGIES = ("rule", "bert", "bert_first", "by_class", "blend")


def load_rows() -> List[Tuple[str, str]]:
    rows: List[Tuple[str, str]] = []
    for p in sorted(glob.glob(str(_ROOT / PATTERN))):
        for line in pathlib.Path(p).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            f = line.split("\t")
            if len(f) >= 3 and f[1].strip() in LABELS and f[2].strip():
                rows.append((f[1].strip(), f[2].strip()))
    return rows


def metrics(gold: Sequence[str], pred: Sequence[str]) -> Dict[str, Any]:
    m = collections.Counter(zip(gold, pred))
    per: Dict[str, Dict[str, float]] = {}
    f1s = []
    for lab in LABELS:
        tp = m[(lab, lab)]
        pn = sum(m[(g, lab)] for g in LABELS)
        gn = sum(m[(lab, p)] for p in LABELS)
        prec = tp / pn if pn else 0.0
        rec = tp / gn if gn else 0.0
        f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
        per[lab] = {"precision": prec, "recall": rec, "f1": f1}
        f1s.append(f1)
    acc = sum(1 for g, p in zip(gold, pred) if g == p) / max(1, len(gold))
    return {"acc": acc, "macro_f1": sum(f1s) / len(f1s), "per": per,
            "confusion": {f"{g}->{p}": c for (g, p), c in m.items()}}


def majority_baseline(gold: Sequence[str]) -> float:
    top = collections.Counter(gold).most_common(1)[0]
    return top[1] / max(1, len(gold))


def oof_predictions(texts: Sequence[str], labels: Sequence[str], k: int,
                    epochs: int, freeze: int, model_name: str,
                    batch: int = 16) -> List[Any]:
    """K 折交叉验证的**折外**预测。

    为什么必须这样做
    ----------------
    如果先在全部 500 条上训练、又在这 500 条上评测，那是**自评**：
    模型见过答案，概率输出会被压平（实测所有预测置信度都在 40~50%，
    从没超过 0.80），融合策略拿不到任何有效信号，结论不可用。

    折外预测保证每条文本的判定都来自**没见过它**的模型，与
    ``tools/train_bert.py`` 的交叉验证口径一致。
    """
    import torch
    from torch.utils.data import DataLoader, TensorDataset
    from transformers import AutoConfig, AutoModelForSequenceClassification, AutoTokenizer

    from bclens.ml.bert_classifier import BertSentimentClassifier
    from tools.train_bert import (LABEL2ID, class_weights, freeze_encoder,
                                  stratified_folds, _seed_binary_head)

    rows = list(zip(labels, texts))
    folds = stratified_folds(rows, k, seed=42)
    tok = AutoTokenizer.from_pretrained(model_name)
    out: List[Any] = [None] * len(texts)          # type: ignore[list-item]
    for fi, test_idx in enumerate(folds):
        train_idx = [i for i in range(len(texts)) if i not in set(test_idx)]
        torch.manual_seed(42 + fi)
        cfg = AutoConfig.from_pretrained(model_name)
        src = dict(getattr(cfg, "id2label", None) or {})
        model = AutoModelForSequenceClassification.from_pretrained(
            model_name, num_labels=3, id2label={0: "pos", 1: "neg", 2: "neu"},
            label2id=LABEL2ID, ignore_mismatched_sizes=True)
        model.config._source_num_labels = len(src)
        model.config._source_neg_id = next(
            (i for i, s in src.items() if "neg" in str(s).lower()), 0)
        model.config._source_pos_id = next(
            (i for i, s in src.items() if "pos" in str(s).lower()), 1)
        model.config._source_neg_label = str(src.get(model.config._source_neg_id, ""))
        freeze_encoder(model, freeze)
        _seed_binary_head(model, model_name)

        tr_texts = [texts[i] for i in train_idx]
        tr_labels = [LABEL2ID[labels[i]] for i in train_idx]
        cw = class_weights(tr_labels)
        enc = tok(tr_texts, truncation=True, max_length=64, padding=True,
                  return_tensors="pt")
        ds = TensorDataset(enc["input_ids"], enc["attention_mask"],
                           torch.tensor(tr_labels))
        dl = DataLoader(ds, batch_size=batch, shuffle=True)
        opt = torch.optim.AdamW(model.parameters(), lr=2e-5)
        lossf = torch.nn.CrossEntropyLoss(weight=torch.tensor(cw, dtype=torch.float))
        model.train()
        for _ in range(epochs):
            for ids, mask, y in dl:
                loss = lossf(model(input_ids=ids, attention_mask=mask).logits, y)
                loss.backward()
                opt.step()
                opt.zero_grad()

        clf = BertSentimentClassifier.from_loaded(model, tok, device="cpu")
        preds = clf.predict([texts[i] for i in test_idx])
        for i, p in zip(test_idx, preds):
            out[i] = p
        got = [p for p in out if p is not None]
        hit = sum(1 for i in test_idx if p_of(out, i) == labels[i])
        print(f"  第 {fi + 1}/{len(folds)} 折完成（累计已判定 {len(got)} 条，"
              f"本折模型准确率 {hit / len(test_idx):.1%}）")
    return out


def p_of(preds: Sequence[Any], i: int) -> str:
    p = preds[i]
    return p.label if p is not None else "neu"


def main() -> int:
    ap = argparse.ArgumentParser(description="对比规则 / 模型 / 融合策略")
    ap.add_argument("--only", default="", help="只跑某个策略，逗号分隔")
    ap.add_argument("--detail", action="store_true", help="列出被模型改判的样例")
    ap.add_argument("--dump", default="", help="把逐条结果写成 JSONL")
    ap.add_argument("--folds", type=int, default=3,
                    help="折外（OOF）评测的折数，默认 3")
    ap.add_argument("--epochs", type=int, default=2, help="每折训练轮数，默认 2")
    ap.add_argument("--freeze-layers", type=int, default=8, help="冻结底层层数")
    ap.add_argument("--model", default="uer/roberta-base-finetuned-dianping-chinese")
    ap.add_argument("--skip-oof", type=str, default="",
                    help="跳过 OOF 训练，直接读已有 OOF JSON 结果")
    args = ap.parse_args()

    wanted = [s.strip() for s in args.only.split(",") if s.strip()] or list(ALL_STRATEGIES)
    for s in wanted:
        if s not in ALL_STRATEGIES:
            print(f"未知策略 {s!r}，可选：{ALL_STRATEGIES}")
            return 2

    rows = load_rows()
    if len(rows) < 60:
        print(f"标注数据只有 {len(rows)} 条，太少，无法评测。")
        return 1
    gold = [g for g, _ in rows]
    texts = [t for _, t in rows]
    print(f"人工标注 {len(rows)} 条，分布 {dict(collections.Counter(gold))}")
    base = majority_baseline(gold)
    print(f"多数类基线（全判「{collections.Counter(gold).most_common(1)[0][0]}」）"
          f"准确率 = {base:.1%}  ← 任何准确率都必须和它比\n")

    from bclens.ml.bert_classifier import BertSentimentClassifier, BertPrediction
    from bclens.ml.hybrid import HybridEngine

    bert = None
    if args.skip_oof and pathlib.Path(args.skip_oof).exists():
        raw = json.loads(pathlib.Path(args.skip_oof).read_text(encoding="utf-8"))
        preds = [BertPrediction(label=d["label"], confidence=d["confidence"],
                                polarity=d["polarity"], probs=d.get("probs", {}))
                 for d in raw]
        print(f"已读取折外预测 {len(preds)} 条（{args.skip_oof}）")
    else:
        print(f"折外（OOF）评测：{args.folds} 折 × {args.epochs} 轮，"
              f"冻结 {args.freeze_layers} 层；每条文本都由没见过它的模型判定")
        t0 = time.time()
        preds = oof_predictions(texts, gold, args.folds, args.epochs,
                                args.freeze_layers, args.model)
        print(f"折外预测完成（{time.time() - t0:.0f}s）")
        if args.dump:
            pathlib.Path(args.dump).with_suffix(".oof.json").write_text(
                json.dumps([p.to_dict() for p in preds], ensure_ascii=False,
                           indent=1), encoding="utf-8")

    conf = [p.confidence for p in preds if p is not None]
    if conf:
        import statistics
        print(f"模型置信度：均值 {statistics.mean(conf):.2f}，"
              f"中位 {statistics.median(conf):.2f}，最高 {max(conf):.2f}")
        for thr in (0.60, 0.70, 0.80):
            n = sum(1 for c in conf if c >= thr)
            print(f"  ≥{thr:.2f} 的样本：{n} 条（{n / len(conf):.1%}）")
    print()

    # 规则结果只算一次，各策略复用副本 → 口径完全一致
    t0 = time.time()
    engine = HybridEngine(strategy="rule")
    rule_results = engine.rules.analyze_batch(texts)
    print(f"规则判定完成（{time.time() - t0:.1f}s）\n")

    summary: Dict[str, Dict[str, Any]] = {}
    dumps: List[Dict[str, Any]] = []
    for strategy in wanted:
        eng = HybridEngine(strategy=strategy)
        out_labels: List[str] = []
        for idx, (text, gold_label) in enumerate(zip(texts, gold)):
            # 规则只算一次（rule_results），每个策略在副本上融合，
            # 避免策略之间互相污染，也避免重复计算。
            fresh = copy.deepcopy(rule_results[idx])
            if not preds:
                out_labels.append(fresh.label)
                continue
            fused = eng._apply(text, fresh, preds[idx], track=True)
            out_labels.append(fused.label)
            if args.dump:
                dumps.append({
                    "strategy": strategy, "text": text, "gold": gold_label,
                    "chosen": fused.label, "rule": getattr(fused, "rule_label", ""),
                    "bert": getattr(fused, "bert_label", ""),
                    "bert_conf": getattr(fused, "bert_confidence", 0.0),
                    "by": getattr(fused, "chosen_by", ""),
                    "note": getattr(fused, "note", ""),
                })
        m = metrics(gold, out_labels)
        summary[strategy] = m
        st = eng.stats_dict()
        m["stats"] = {k: st.get(k) for k in
                      ("by_rule", "by_model", "agree", "conflict",
                       "model_override_ratio")}

    # ---- 报表 ----
    print("=" * 86)
    print(f"{'策略':<12}{'准确率':>9}{'宏F1':>8}{'正面F1':>9}{'负面F1':>9}"
          f"{'中性F1':>9}{'模型改判':>10}")
    print("-" * 86)
    for strategy in wanted:
        m = summary.get(strategy)
        if not m:
            continue
        st = m["stats"]
        print(f"{strategy:<12}{m['acc']:>8.1%}{m['macro_f1']:>9.3f}"
              f"{m['per']['pos']['f1']:>9.3f}{m['per']['neg']['f1']:>9.3f}"
              f"{m['per']['neu']['f1']:>9.3f}"
              f"{st.get('model_override_ratio', 0):>9.1%}")
    print("=" * 86)
    print(f"多数类基线   {base:>8.1%}\n")

    # ---- 各类召回（差评漏检是重点）----
    print("各类召回率：")
    for strategy in wanted:
        m = summary.get(strategy)
        if not m:
            continue
        print(f"  {strategy:<12} 正面 {m['per']['pos']['recall']:.1%}  "
              f"负面 {m['per']['neg']['recall']:.1%}  "
              f"中性 {m['per']['neu']['recall']:.1%}")

    if summary.get("blend") and summary.get("rule"):
        b, r = summary["blend"], summary["rule"]
        print(f"\n融合相对规则的增量：宏F1 {b['macro_f1'] - r['macro_f1']:+.3f}，"
              f"负面F1 {b['per']['neg']['f1'] - r['per']['neg']['f1']:+.3f}，"
              f"准确率 {b['acc'] - r['acc']:+.1%}")

    if args.detail:
        eng = HybridEngine(strategy="blend")
        shown = 0
        print("\n被模型改判的样例（blend）：")
        for text, pred, g in zip(texts, preds, gold):
            fresh = eng.rules.analyze(text)
            if pred.label == fresh.label:
                continue
            fused = eng._apply(text, fresh, pred, track=True)
            if getattr(fused, "chosen_by", "") != "model":
                continue
            shown += 1
            if shown > 15:
                break
            flag = "✓" if fused.label == g else "✗"
            print(f"  {flag} 人工 {g} | 规则 {fresh.label} → 模型 {pred.label}"
                  f"（{pred.confidence:.0%}）| {text[:44]}")

    if args.dump and dumps:
        out = pathlib.Path(args.dump)
        if not out.is_absolute():
            out = _ROOT / out
        with out.open("w", encoding="utf-8") as fh:
            for d in dumps:
                fh.write(json.dumps(d, ensure_ascii=False) + "\n")
        print(f"\n逐条结果 -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
