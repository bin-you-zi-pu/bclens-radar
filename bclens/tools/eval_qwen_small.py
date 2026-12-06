"""测 Qwen2.5-0.5B-Instruct 能不能做三分类情感判定。

它是生成式模型，**能输出「中性」这个词**——这一点和 structbert 本质不同：
后者是二分类头，物理上无法表达「没有态度」，于是把 66% 的中性样本全判成
有极性，三分类准确率反而从 66.8% 掉到 46.8%。

对 0.5B 这种小模型，prompt 要尽量短、输出约束要尽量死：
只让它吐一个词，并用 logits 直接比较三个候选词的概率，避免自由生成跑偏。
"""
from __future__ import annotations

import csv
import glob
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

LABELS = ("正面", "负面", "中性")
SYS = "你是评论情绪分类器。只输出一个词：正面、负面或中性。"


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
    f1s, detail = [], {}
    for lab in ("pos", "neg", "neu"):
        tp = sum(1 for g, p in zip(golds, preds) if g == lab and p == lab)
        fp = sum(1 for g, p in zip(golds, preds) if g != lab and p == lab)
        fn = sum(1 for g, p in zip(golds, preds) if g == lab and p != lab)
        pr = tp / (tp + fp) if tp + fp else 0.0
        rc = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * pr * rc / (pr + rc) if pr + rc else 0.0
        f1s.append(f1); detail[lab] = (pr, rc, f1)
    return acc, sum(f1s) / 3, detail


def main() -> int:
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    rows = load_labeled()
    if limit:
        rows = rows[:limit]
    print(f"样本 {len(rows)} 条")

    quant = "--quant" in sys.argv
    path = ROOT / "models" / "qwen05"
    tok = AutoTokenizer.from_pretrained(str(path))
    model = AutoModelForCausalLM.from_pretrained(str(path), dtype=torch.float32)
    if quant:
        # CPU 动态量化：Linear 层权重压到 int8（Q8），推理时再反量化。
        # 只省内存/提速，不改变模型能力——准确率应当基本不变。
        t0q = time.time()
        model = torch.quantization.quantize_dynamic(
            model, {torch.nn.Linear}, dtype=torch.qint8)
        print(f"Q8 动态量化用时 {time.time()-t0q:.1f}s")
    model.eval()
    print(f"参数量 {sum(p.numel() for p in model.parameters())/1e6:.0f}M"
          f"{'  [Q8]' if quant else '  [fp32]'}")

    # 三个候选词的首 token id（中文词在 Qwen 里通常是一个 token）
    cand = {}
    for w in LABELS:
        ids = tok.encode(w, add_special_tokens=False)
        cand[w] = ids[0]
    print(f"候选词首 token: {[(w, i) for w, i in cand.items()]}\n")

    golds, preds = [], []
    t0 = time.time()
    with torch.no_grad():
        for k, (g, text) in enumerate(rows):
            msgs = [{"role": "system", "content": SYS},
                    {"role": "user", "content": f"评论：{text}\n情绪："}]
            prompt = tok.apply_chat_template(msgs, tokenize=False,
                                             add_generation_prompt=True)
            enc = tok(prompt, return_tensors="pt", truncation=True, max_length=512)
            out = model(**enc)
            # 只比较最后一个位置上三个候选词的概率
            logits = out.logits[0, -1]
            best = max(cand, key=lambda w: float(logits[cand[w]]))
            golds.append(g)
            preds.append({"正面": "pos", "负面": "neg", "中性": "neu"}[best])
            if (k + 1) % 50 == 0:
                el = time.time() - t0
                acc = sum(1 for a, b in zip(golds, preds) if a == b) / len(golds)
                print(f"  {k+1}/{len(rows)}  {el:.0f}s  "
                      f"({el/(k+1)*1000:.0f} ms/条)  当前准确率 {acc:.1%}",
                      flush=True)

    dt = time.time() - t0
    acc, mf, det = metrics(golds, preds)
    print(f"\n=== Qwen2.5-0.5B（{len(rows)} 条三分类）===")
    print(f"  耗时 {dt:.0f}s（{dt/len(rows)*1000:.0f} ms/条）")
    print(f"  准确率 {acc:.1%}  宏F1 {mf:.3f}")
    for lab, (p, r, f) in det.items():
        print(f"  {lab}: P {p:.2f} R {r:.2f} F1 {f:.2f}")
    print(f"\n对照：规则 66.8% / 宏F1 0.539")
    return 0


if __name__ == "__main__":
    sys.exit(main())
