"""蒸馏第二步：把 LLM 的判断教给 structbert（102M，CPU 可推理）。

为什么是 structbert
-------------------
* 它已经有中文语义能力（11 亿字预训练），缺的只是「三分类 + B 站黑话」这个任务；
* 只有 102M，CPU 推理 128 ms/条，比 Qwen2.5-0.5B 快 4 倍且不占显存；
* 它是**分类头**而不是生成模型——推理时只需一次前向，没有逐 token 生成的开销。

训练/验证严格隔离
-----------------
* 训练：`data/distill/train.jsonl`（LLM 标注，已剔除人工标注的 500 条）；
* 验证：500 条人工标注。**绝不参与训练**，否则分数是虚的。

用法
----
    python tools/finetune_structbert.py --epochs 3
"""
from __future__ import annotations

import argparse
import csv
import glob
import json
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

LAB2ID = {"pos": 0, "neg": 1, "neu": 2}
ID2LAB = {v: k for k, v in LAB2ID.items()}


def load_train(path: pathlib.Path) -> list[dict]:
    rows = []
    for line in path.open(encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        try:
            d = json.loads(line)
        except Exception:
            continue
        if d.get("label") in LAB2ID and (d.get("text") or "").strip():
            rows.append({"text": d["text"].strip(), "label": d["label"]})
    return rows


def load_val() -> list[dict]:
    out = []
    for f in sorted(glob.glob(str(ROOT / "data" / "ml_标注待办" / "batch_*_labeled.tsv"))):
        lines = [l for l in pathlib.Path(f).read_text(encoding="utf-8-sig").splitlines()
                 if l.strip() and not l.startswith("#")]
        for r in csv.DictReader(lines, delimiter="\t"):
            lab = (r.get("label") or "").strip()
            txt = (r.get("text") or "").strip()
            if lab in LAB2ID and txt:
                out.append({"text": txt, "label": lab})
    return out


def build_model(ckpt: pathlib.Path, num_labels: int = 3):
    """加载 structbert 并换成三分类头。

    checkpoint 的 backbone 前缀是 `encoder.*`（easynlp 约定），
    BertForSequenceClassification 期望 `bert.*`，必须重命名，
    否则 from_pretrained 会静默随机初始化整个 backbone。
    """
    import torch
    from transformers import BertForSequenceClassification

    model = BertForSequenceClassification.from_pretrained(
        str(ckpt), num_labels=num_labels, ignore_mismatched_sizes=True)
    raw = torch.load(str(ckpt / "pytorch_model.bin"), map_location="cpu",
                     weights_only=False)
    renamed = {}
    for k, v in raw.items():
        if k.startswith("classifier."):
            # 旧分类头是 2 类（负面/正面），新任务是 3 类，尺寸冲突必须跳过，
            # 否则 load_state_dict 会直接 raise（strict=False 挡不住 size mismatch）
            continue
        renamed[("bert." + k[len("encoder."):]) if k.startswith("encoder.") else k] = v
    missing, unexpected = model.load_state_dict(renamed, strict=False)
    real_missing = [m for m in missing if "position_ids" not in m
                    and not m.startswith("classifier")]
    print(f"  权重加载：backbone 缺失 {len(real_missing)} 个"
          f"（分类头按预期新建）")
    return model


def evaluate(model, tok, rows, batch: int = 32, max_len: int = 72):
    import torch
    device = next(model.parameters()).device
    model.eval()
    preds = []
    with torch.no_grad():
        for i in range(0, len(rows), batch):
            chunk = rows[i:i + batch]
            enc = tok([r["text"] for r in chunk], padding=True, truncation=True,
                      max_length=max_len, return_tensors="pt")
            enc = {k: v.to(device) for k, v in enc.items()}
            logits = model(**enc).logits.cpu()
            preds.extend(logits.argmax(-1).tolist())
    gold = [LAB2ID[r["label"]] for r in rows]
    acc = sum(1 for g, p in zip(gold, preds) if g == p) / len(gold)
    f1s = []
    detail = {}
    for lab, idx in LAB2ID.items():
        tp = sum(1 for g, p in zip(gold, preds) if g == idx and p == idx)
        fp = sum(1 for g, p in zip(gold, preds) if g != idx and p == idx)
        fn = sum(1 for g, p in zip(gold, preds) if g == idx and p != idx)
        pr = tp / (tp + fp) if tp + fp else 0.0
        rc = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * pr * rc / (pr + rc) if pr + rc else 0.0
        f1s.append(f1)
        detail[lab] = (pr, rc, f1)
    return acc, sum(f1s) / 3, detail


def main() -> int:
    import torch
    from torch.utils.data import DataLoader, Dataset
    from transformers import BertTokenizer, get_linear_schedule_with_warmup

    ap = argparse.ArgumentParser()
    ap.add_argument("--epochs", type=float, default=3.0)
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--lr", type=float, default=3e-5)
    ap.add_argument("--max-len", type=int, default=72)
    # 默认 4 线程：轻薄本全核满载会过热降频甚至死机，宁可慢也不能烧机器
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--limit-data", type=int, default=0,
                    help="只用前 N 条训练，0 表示全用")
    ap.add_argument("--pace", type=float, default=0.05,
                    help="每步结束后休眠秒数，给 CPU 喘口气")
    args = ap.parse_args()

    device = "cuda" if torch.cuda.is_available() else "cpu"
    if device == "cuda":
        print(f"设备 GPU：{torch.cuda.get_device_name(0)}"
              f"（{torch.cuda.get_device_properties(0).total_memory/1024**3:.1f} GB）")
        torch.backends.cudnn.benchmark = True
    else:
        import os
        nthread = args.threads or 4
        torch.set_num_threads(nthread)
        print(f"设备 CPU（{nthread} 线程）；有显卡时会自动改用 GPU")
    train_path = ROOT / "data" / "distill" / "train.jsonl"
    if not train_path.is_file():
        sys.exit(f"缺少训练数据：{train_path}\n先跑 tools/distill_label.py")
    train_rows = load_train(train_path)
    if args.limit_data:
        train_rows = train_rows[: args.limit_data]
    val_rows = load_val()
    print(f"训练 {len(train_rows)} 条  /  验证 {len(val_rows)} 条")
    if len(train_rows) < 200:
        sys.exit("训练数据太少，先多蒸馏一些")

    src = ROOT / "models" / "structbert"
    tok = BertTokenizer.from_pretrained(str(src))
    model = build_model(src)
    model.to(device)
    model.train()

    print("预编码中…", flush=True)
    t_enc = time.time()
    enc_all = tok([r["text"] for r in train_rows], truncation=True,
                  max_length=args.max_len, padding="max_length",
                  return_tensors="pt")
    labels_all = torch.tensor([LAB2ID[r["label"]] for r in train_rows])
    enc_all = {k: v.to(device) for k, v in enc_all.items()}
    labels_all = labels_all.to(device)
    print(f"  完成 {time.time()-t_enc:.0f}s  shape={tuple(enc_all['input_ids'].shape)}"
          f"  device={device}")

    class DS(Dataset):
        def __len__(self):
            return labels_all.shape[0]

        def __getitem__(self, i):
            return ({k: v[i] for k, v in enc_all.items()}, labels_all[i])

    ds = DS()
    dl = DataLoader(ds, batch_size=args.batch, shuffle=True, num_workers=0,
                    drop_last=True)
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=0.01)
    total = int(len(dl) * args.epochs)
    sched = get_linear_schedule_with_warmup(opt, int(total * 0.06), total)

    print(f"每 epoch {len(dl)} 步，共 {total} 步\n")
    best = -1.0
    best_dir = ROOT / "models" / "structbert_ft"
    t0 = time.time()
    step = 0
    for ep in range(1, int(args.epochs) + 1):
        model.train()
        run_loss = 0.0
        for batch in dl:
            enc, y = batch
            out = model(**enc, labels=y)
            loss = out.loss
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            sched.step()
            opt.zero_grad()
            run_loss += float(loss.detach())
            step += 1
            if args.pace and device == "cpu":
                time.sleep(args.pace)
            if step % 25 == 0:
                el = time.time() - t0
                print(f"  ep{ep} step {step}/{total}  loss {run_loss/50:.4f}  "
                      f"{el:.0f}s", flush=True)
                run_loss = 0.0

        acc, mf, det = evaluate(model, tok, val_rows, args.batch, args.max_len)
        el = time.time() - t0
        print(f"  [验证] ep{ep}: 准确率 {acc:.1%}  宏F1 {mf:.3f}  "
              f"(用时 {el:.0f}s)  "
              f"posF1 {det['pos'][2]:.2f} negF1 {det['neg'][2]:.2f} "
              f"neuF1 {det['neu'][2]:.2f}", flush=True)
        if mf > best:
            best = mf
            best_dir.mkdir(parents=True, exist_ok=True)
            model.save_pretrained(str(best_dir))
            tok.save_pretrained(str(best_dir))
            print(f"    → 已保存（宏F1 {mf:.3f}）")

    print(f"\n训练完成，最佳宏F1 {best:.3f}，模型在 {best_dir}")
    print(f"对照：规则 66.8% / 宏F1 0.539")
    return 0


if __name__ == "__main__":
    sys.exit(main())
