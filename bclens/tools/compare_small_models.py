"""同一批数据上直接对比：规则 vs structbert vs Qwen。

只评「人工标了正/负」的那 169 条——三分类整体准确率会被 66% 的中性样本
稀释，看不出判别力差异。真正要比的是：**在有态度的那部分上，谁读得更准**。
"""
from __future__ import annotations

import csv
import glob
import json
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


def prf(golds, preds):
    out = {}
    for lab in ("pos", "neg"):
        tp = sum(1 for g, p in zip(golds, preds) if g == lab and p == lab)
        fp = sum(1 for g, p in zip(golds, preds) if g != lab and p == lab)
        fn = sum(1 for g, p in zip(golds, preds) if g == lab and p != lab)
        pr = tp / (tp + fp) if tp + fp else 0.0
        rc = tp / (tp + fn) if tp + fn else 0.0
        out[lab] = (pr, rc, 2 * pr * rc / (pr + rc) if pr + rc else 0.0)
    acc = sum(1 for g, p in zip(golds, preds) if g == p) / len(golds)
    return acc, out


def main() -> int:
    from bclens.analysis.pipeline import default_engine

    rows = load_labeled()
    polar = [(g, t) for g, t in rows if g in ("pos", "neg")]
    print(f"全部 {len(rows)} 条，其中有极性 {len(polar)} 条 "
          f"(pos {sum(1 for g,_ in polar if g=='pos')} / "
          f"neg {sum(1 for g,_ in polar if g=='neg')})\n")

    eng = default_engine()
    golds = [g for g, _ in polar]
    preds = [eng.analyze(t).label for _, t in polar]
    neu = sum(1 for p in preds if p == "neu")
    acc, per = prf(golds, preds)
    print(f"=== 规则引擎（{len(polar)} 条）===")
    print(f"  判对的准确率 {acc:.1%}   其中判成中性（等于放弃）{neu} 条 = {neu/len(polar):.1%}")
    for lab, (p, r, f) in per.items():
        print(f"  {lab}: P {p:.2f} R {r:.2f} F1 {f:.2f}")

    # structbert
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
        for i in range(0, len(polar), 16):
            batch = [t for _, t in polar[i:i+16]]
            enc = tok(batch, padding=True, truncation=True, max_length=128,
                      return_tensors="pt")
            probs.extend(torch.softmax(model(**enc).logits, -1)[:, 1].tolist())
    sp = [("pos" if p >= 0.5 else "neg") for p in probs]
    acc2, per2 = prf(golds, sp)
    print(f"\n=== structbert（{len(polar)} 条，二分类，不会弃权）===")
    print(f"  准确率 {acc2:.1%}")
    for lab, (p, r, f) in per2.items():
        print(f"  {lab}: P {p:.2f} R {r:.2f} F1 {f:.2f}")

    # 融合：规则有明确判断就用规则，规则弃权（中性）才看 structbert
    fused = []
    decided = 0
    for (g, t), p, (rl, sp1) in zip(polar, probs, zip(preds, sp)):
        if rl in ("pos", "neg"):
            fused.append(rl); decided += 1
        else:
            fused.append(sp1)
    acc3, per3 = prf(golds, fused)
    print(f"\n=== 融合（规则不弃权时用规则，弃权交 structbert）===")
    print(f"  准确率 {acc3:.1%}（其中规则独立决断 {decided} 条 = "
          f"{decided/len(polar):.1%}）")
    for lab, (p, r, f) in per3.items():
        print(f"  {lab}: P {p:.2f} R {r:.2f} F1 {f:.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
