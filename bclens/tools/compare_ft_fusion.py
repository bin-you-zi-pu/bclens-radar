"""规则 + 微调模型，怎么合最好？

微调后的 structbert 三分类能到 70.8% / 宏F1 0.605（纯规则 66.8% / 0.539）。
两者错的样本不完全重叠，所以融合通常还能再涨一点。

测五种策略：
A. 纯规则
B. 纯微调模型
C. 规则有有效证据时用规则，否则用模型
D. 反过来：模型置信度低时用规则
E. 加权投票（按各自置信度）
"""
from __future__ import annotations

import csv
import glob
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

LAB = ["pos", "neg", "neu"]


def load_labeled():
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


def metrics(golds, preds):
    acc = sum(1 for g, p in zip(golds, preds) if g == p) / len(golds)
    f1s, det = [], {}
    for lab in LAB:
        tp = sum(1 for g, p in zip(golds, preds) if g == lab and p == lab)
        fp = sum(1 for g, p in zip(golds, preds) if g != lab and p == lab)
        fn = sum(1 for g, p in zip(golds, preds) if g == lab and p != lab)
        pr = tp / (tp + fp) if tp + fp else 0.0
        rc = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * pr * rc / (pr + rc) if pr + rc else 0.0
        f1s.append(f1); det[lab] = (pr, rc, f1)
    return acc, sum(f1s) / 3, det


def show(name, golds, preds):
    acc, mf, det = metrics(golds, preds)
    print(f"  {name:<34} {acc:>6.1%}  {mf:>6.3f}   "
          f"posF1 {det['pos'][2]:.2f} negF1 {det['neg'][2]:.2f} "
          f"neuF1 {det['neu'][2]:.2f}")
    return acc, mf


def main() -> int:
    import torch
    from transformers import BertForSequenceClassification, BertTokenizer
    from bclens.analysis.pipeline import default_engine

    rows = load_labeled()
    golds = [g for g, _ in rows]
    texts = [t for _, t in rows]
    print(f"验证集 {len(rows)} 条\n")

    # 规则
    eng = default_engine()
    rule_lab, strong = [], []
    for t in texts:
        r = eng.analyze(t)
        rule_lab.append(r.label)
        strong.append(any(abs(h.contribution) > 1e-9 for h in r.hits))

    # 微调模型
    path = ROOT / "models" / "structbert_ft"
    if not path.is_dir():
        sys.exit("缺少微调模型，先跑 tools/finetune_structbert.py")
    tok = BertTokenizer.from_pretrained(str(path))
    model = BertForSequenceClassification.from_pretrained(str(path), num_labels=3)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    model.to(device).eval()
    order = ["pos", "neg", "neu"]      # 与 LAB2ID 一致
    probs = []
    with torch.no_grad():
        for i in range(0, len(texts), 64):
            enc = tok(texts[i:i + 64], padding=True, truncation=True,
                      max_length=64, return_tensors="pt")
            enc = {k: v.to(device) for k, v in enc.items()}
            p = torch.softmax(model(**enc).logits, -1).cpu()
            probs.extend(p.tolist())
    model_lab = [order[max(range(3), key=lambda j: p[j])] for p in probs]
    model_conf = [max(p) for p in probs]

    print("=== 单独 ===")
    show("A. 纯规则", golds, rule_lab)
    show("B. 纯微调模型", golds, model_lab)

    print("\n=== 融合 ===")
    # C：规则有证据用规则
    c = [r if s else m for r, s, m in zip(rule_lab, strong, model_lab)]
    show("C. 规则有证据→规则，否则→模型", golds, c)

    # D：模型不自信时用规则（规则有证据才算）
    best = None
    for th in (0.5, 0.6, 0.7, 0.8, 0.9):
        d = [r if (cf < th and s) else m
             for r, m, cf, s in zip(rule_lab, model_lab, model_conf, strong)]
        acc, mf = show(f"D. 模型置信<{th:.1f} 且有证据→规则", golds, d)
        if best is None or mf > best[0]:
            best = (mf, th, acc)

    # E：模型很自信就听模型，否则有证据听规则，都没就走模型
    print("\n=== 结论 ===")
    print(f"  最优融合策略：置信阈值 {best[1]:.1f}，宏F1 {best[0]:.3f}（准确率 {best[2]:.1%}）")
    print(f"  纯规则宏F1 0.539 / 纯模型 0.605")
    return 0


if __name__ == "__main__":
    sys.exit(main())
