"""完整三分类下测「规则 + structbert」融合。

上面只在 169 条有极性样本上比过（融合 82.8%），但那批数据里没有中性样本。
真实场景 66% 是中性，structbert 是二分类、永远不会弃权——直接接管会掉分。

所以测三种策略：
1. 规则优先，规则判中性就保留中性（纯规则，基线）；
2. 规则弃权才给 structbert，且 structbert 用概率带保留中性；
3. 只在「规则完全无有效证据」时给 structbert（最小侵入）。
"""
from __future__ import annotations

import csv
import glob
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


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
    f1s = []
    detail = {}
    for lab in ("pos", "neg", "neu"):
        tp = sum(1 for g, p in zip(golds, preds) if g == lab and p == lab)
        fp = sum(1 for g, p in zip(golds, preds) if g != lab and p == lab)
        fn = sum(1 for g, p in zip(golds, preds) if g == lab and p != lab)
        pr = tp / (tp + fp) if tp + fp else 0.0
        rc = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * pr * rc / (pr + rc) if pr + rc else 0.0
        f1s.append(f1)
        detail[lab] = (pr, rc, f1)
    return acc, sum(f1s) / 3, detail


def main() -> int:
    from bclens.analysis.pipeline import default_engine

    rows = load_labeled()
    golds = [g for g, _ in rows]
    texts = [t for _, t in rows]
    eng = default_engine()
    base_labels, strong = [], []
    for t in texts:
        r = eng.analyze(t)
        base_labels.append(r.label)
        strong.append(any(abs(h.contribution) > 1e-9 for h in r.hits))

    acc, mf, det = metrics(golds, base_labels)
    print(f"=== 纯规则（{len(rows)} 条三分类）===")
    print(f"  准确率 {acc:.1%}  宏F1 {mf:.3f}")
    for lab, (p, r, f) in det.items():
        print(f"  {lab}: P {p:.2f} R {r:.2f} F1 {f:.2f}")

    import torch
    from transformers import BertForSequenceClassification, BertTokenizer
    path = ROOT / "models" / "structbert"
    tok = BertTokenizer.from_pretrained(str(path))
    model = BertForSequenceClassification.from_pretrained(
        str(path), num_labels=2, ignore_mismatched_sizes=True)
    raw = torch.load(str(path / "pytorch_model.bin"), map_location="cpu",
                     weights_only=False)
    model.load_state_dict(
        {(("bert." + k[len("encoder."):]) if k.startswith("encoder.") else k): v
         for k, v in raw.items()}, strict=False)
    model.eval()
    probs = []
    with torch.no_grad():
        for i in range(0, len(texts), 16):
            enc = tok(texts[i:i+16], padding=True, truncation=True,
                      max_length=128, return_tensors="pt")
            probs.extend(torch.softmax(model(**enc).logits, -1)[:, 1].tolist())

    def fuse(margin: float, only_no_evidence: bool):
        out = []
        for lab, p, is_strong in zip(base_labels, probs, strong):
            if lab in ("pos", "neg"):
                out.append(lab)
            elif only_no_evidence and is_strong:
                out.append("neu")          # 规则有证据但判中性 → 尊重规则
            elif abs(p - 0.5) < margin:
                out.append("neu")          # structbert 也不确定 → 中性
            else:
                out.append("pos" if p > 0.5 else "neg")
        return out

    print(f"\n=== 策略 A：规则判中性就交给 structbert（含概率带）===")
    for m in (0.0, 0.05, 0.10, 0.15, 0.20, 0.25):
        a, m_, d = metrics(golds, fuse(m, False))
        print(f"  margin={m:.2f}: 准确率 {a:.1%}  宏F1 {m_:.3f}  "
              f"negR {d['neg'][1]:.2f}")

    print(f"\n=== 策略 B：只有「规则无有效证据」才交给 structbert ===")
    for m in (0.0, 0.05, 0.10, 0.15, 0.20, 0.25):
        a, m_, d = metrics(golds, fuse(m, True))
        print(f"  margin={m:.2f}: 准确率 {a:.1%}  宏F1 {m_:.3f}  "
              f"negR {d['neg'][1]:.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
