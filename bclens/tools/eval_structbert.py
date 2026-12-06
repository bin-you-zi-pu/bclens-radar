"""测 structbert 中文情感分类器在 B 站评论上的表现。

它是**专用分类头**（不是生成模型），CPU 上应该快一到两个数量级。
二分类（负面/正面），没有中性；所以分两种口径评：

1. **三分类严格**：给它一个阈值，概率接近 0.5 的判中性，硬凑三分类；
2. **只评非中性**：在人工标了 pos/neg 的样本上测判别力——这才公平。

对照组是规则引擎在同一批数据上的成绩。
"""
from __future__ import annotations

import csv
import glob
import pathlib
import sys
import time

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


def main() -> int:
    import torch
    from transformers import AutoModelForSequenceClassification, AutoTokenizer

    rows = load_labeled()
    print(f"标注样本 {len(rows)} 条")
    path = ROOT / "models" / "structbert"

    # transformers 5.x 默认要求 fast tokenizer，structbert 只有 vocab.txt，
    # 直接指定慢速 BertTokenizer 即可（纯 Python 实现，不需要 sentencepiece）
    from transformers import BertTokenizer
    tok = BertTokenizer.from_pretrained(str(path))

    # structbert 的 checkpoint 用 `encoder.*` 作 backbone 前缀（easynlp 约定），
    # 而 BertForSequenceClassification 期望 `bert.*`。不重命名的话
    # from_pretrained 会静默地随机初始化整个 backbone——参数全是噪声。
    from transformers import BertForSequenceClassification
    model = BertForSequenceClassification.from_pretrained(str(path), num_labels=2,
                                                          ignore_mismatched_sizes=True)
    raw = torch.load(str(path / "pytorch_model.bin"), map_location="cpu",
                     weights_only=False)
    renamed = {}
    for k, v in raw.items():
        renamed[("bert." + k[len("encoder."):]) if k.startswith("encoder.") else k] = v
    missing, unexpected = model.load_state_dict(renamed, strict=False)
    real_missing = [m for m in missing if "position_ids" not in m]
    print(f"权重加载：缺失 {len(real_missing)} 个，多余 {len(unexpected)} 个")
    if real_missing:
        print(f"  ⚠ 仍缺失：{real_missing[:3]}")
    model.eval()
    print(f"参数量 {sum(p.numel() for p in model.parameters())/1e6:.0f}M")

    t0 = time.time()
    probs = []
    with torch.no_grad():
        for i in range(0, len(rows), 16):
            batch = [t for _, t in rows[i:i+16]]
            enc = tok(batch, padding=True, truncation=True, max_length=128,
                      return_tensors="pt")
            logits = model(**enc).logits
            probs.extend(torch.softmax(logits, dim=-1)[:, 1].tolist())
    dt = time.time() - t0
    print(f"推理 {dt:.1f}s，{dt/len(rows)*1000:.1f} ms/条\n")

    golds = [g for g, _ in rows]
    # 只在有极性的样本上评
    polar = [(g, p) for (g, _), p in zip(rows, probs) if g in ("pos", "neg")]
    pred = [("pos" if p >= 0.5 else "neg") for g, p in polar]
    acc = sum(1 for (g, _), q in zip(polar, pred) if g == q) / len(polar)
    print(f"=== 只评非中性（{len(polar)} 条）===")
    print(f"  二分类准确率 {acc:.1%}")
    for lab in ("pos", "neg"):
        tp = sum(1 for (g, _), q in zip(polar, pred) if g == lab and q == lab)
        fp = sum(1 for (g, _), q in zip(polar, pred) if g != lab and q == lab)
        fn = sum(1 for (g, _), q in zip(polar, pred) if g == lab and q != lab)
        pr = tp / (tp + fp) if tp + fp else 0
        rc = tp / (tp + fn) if tp + fn else 0
        f1 = 2 * pr * rc / (pr + rc) if pr + rc else 0
        print(f"  {lab}: P {pr:.2f} R {rc:.2f} F1 {f1:.2f}")

    # 三分类：用概率带 |p-0.5| < margin 判中性
    print(f"\n=== 三分类（用概率带判中性，{len(rows)} 条）===")
    for margin in (0.05, 0.10, 0.15, 0.20):
        pred3 = []
        for (g, _), p in zip(rows, probs):
            if abs(p - 0.5) < margin:
                pred3.append("neu")
            else:
                pred3.append("pos" if p > 0.5 else "neg")
        acc3 = sum(1 for (g, _), q in zip(rows, pred3) if g == q) / len(rows)
        f1s = []
        for lab in ("pos", "neg", "neu"):
            tp = sum(1 for (g, _), q in zip(rows, pred3) if g == lab and q == lab)
            fp = sum(1 for (g, _), q in zip(rows, pred3) if g != lab and q == lab)
            fn = sum(1 for (g, _), q in zip(rows, pred3) if g == lab and q != lab)
            pr = tp / (tp + fp) if tp + fp else 0
            rc = tp / (tp + fn) if tp + fn else 0
            f1s.append(2 * pr * rc / (pr + rc) if pr + rc else 0)
        print(f"  margin={margin:.2f}: 准确率 {acc3:.1%}  宏F1 {sum(f1s)/3:.3f}")

    print(f"\n对照：规则引擎在同一批 500 条上 66.8% / 宏F1 0.539")
    return 0


if __name__ == "__main__":
    sys.exit(main())
