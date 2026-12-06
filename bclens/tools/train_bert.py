# -*- coding: utf-8 -*-
"""用人工标注微调中文预训练模型，做三分类情感判定。

背景
----
``bclens`` 原本是纯词典 + 规则的零依赖引擎。在 500 条独立人工标注上的实测：

========================  ========  ========  ========
方案                       准确率     宏F1      负面F1
========================  ========  ========  ========
规则（词典）                 67.6%     0.544     0.275
Softmax + 词袋（旧模型）      65.8%     0.504     0.160
========================  ========  ========  ========

负面 F1 只有 0.275，意味着大部分差评会被漏掉——这是词典+规则路线的天花板。
本脚本改用**中文预训练模型微调**（RoBERTa 系，非 LLM），目标是把宏 F1 抬到
可用区间。

评测口径
--------
与 ``tools/eval_hybrid.py`` **完全一致**：500 条独立标注、5 折交叉验证、
只报告未参与训练的折。这样三者的数字才可比。

用法::

    python tools/train_bert.py                    # 5 折交叉验证（默认）
    python tools/train_bert.py --folds 3
    python tools/train_bert.py --model uer/roberta-base-finetuned-dianping-chinese
    python tools/train_bert.py --save             # 额外在全量数据上训练并保存模型
"""
from __future__ import annotations

import argparse
import glob
import json
import math
import os
import pathlib
import random
import sys
import time
from collections import Counter
from typing import Dict, List, Sequence, Tuple

sys.stdout.reconfigure(encoding="utf-8")

# 本机 huggingface.co 不可达，必须走镜像才能下载未缓存的检查点。
# 必须在 import transformers 之前设置。
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

TRUSTED = "data/ml_标注待办/*_labeled.tsv"
LABELS = ("pos", "neg", "neu")
LABEL2ID = {l: i for i, l in enumerate(LABELS)}
ID2LABEL = {i: l for l, i in LABEL2ID.items()}
DEFAULT_MODEL = "hfl/chinese-roberta-wwm-ext"
SAVE_DIR = _ROOT / "bclens" / "ml" / "bert"
# 评论普遍很短，96 只是白白增加 CPU 计算量；64 已覆盖绝大多数评论
MAX_LEN = 64


# ---------------------------------------------------------------------------
# 数据
# ---------------------------------------------------------------------------
def load_rows(include_distill: bool = False) -> List[Tuple[str, str]]:
    """读取人工标注。``distill`` 那批是**前身项目的 AI 标注**，默认不用。"""
    dirs = [TRUSTED] + (["data/distill_待标注/*_labeled.tsv"] if include_distill else [])
    rows: List[Tuple[str, str]] = []
    for pattern in dirs:
        for p in sorted(glob.glob(str(_ROOT / pattern))):
            for line in pathlib.Path(p).read_text(encoding="utf-8").splitlines():
                if not line.strip() or line.startswith("#"):
                    continue
                f = line.split("\t")
                if len(f) >= 3 and f[1].strip() in LABELS and f[2].strip():
                    rows.append((f[1].strip(), f[2].strip()))
    return rows


def stratified_folds(rows: Sequence[Tuple[str, str]], k: int, seed: int = 42
                     ) -> List[List[int]]:
    """按类别分层切分，保证每折的正负中比例接近整体。"""
    rng = random.Random(seed)
    by_label: Dict[str, List[int]] = {l: [] for l in LABELS}
    for i, (lab, _) in enumerate(rows):
        by_label[lab].append(i)
    folds: List[List[int]] = [[] for _ in range(k)]
    for lab, idxs in by_label.items():
        rng.shuffle(idxs)
        for pos, idx in enumerate(idxs):
            folds[pos % k].append(idx)
    return folds


# ---------------------------------------------------------------------------
# 指标（不依赖 sklearn）
# ---------------------------------------------------------------------------
def metrics(gold: Sequence[str], pred: Sequence[str]) -> Dict[str, float]:
    m = Counter(zip(gold, pred))
    out: Dict[str, float] = {}
    f1s = []
    for lab in LABELS:
        tp = m[(lab, lab)]
        gn = sum(m[(lab, p)] for p in LABELS)
        pn = sum(m[(g, lab)] for g in LABELS)
        prec = tp / pn if pn else 0.0
        rec = tp / gn if gn else 0.0
        f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
        out[f"{lab}_p"], out[f"{lab}_r"], out[f"{lab}_f1"] = prec, rec, f1
        f1s.append(f1)
    out["acc"] = sum(1 for g, p in zip(gold, pred) if g == p) / max(1, len(gold))
    out["macro_f1"] = sum(f1s) / len(f1s)
    return out


# ---------------------------------------------------------------------------
# 训练
# ---------------------------------------------------------------------------
def class_weights(labels: Sequence[int]) -> List[float]:
    """按类别频率的倒数给权重。

    为什么必须加权：这 400 条里负面只有 33 条（8%），不加权时模型只要
    「全判中性」就能拿到 66% 准确率，负面会被彻底忽略——规则引擎的
    负面 F1 只有 0.275，正是这个分布下的典型病症。
    """
    n = len(labels)
    cnt = Counter(labels)
    return [n / (len(LABELS) * max(1, cnt.get(i, 1))) for i in range(len(LABELS))]


def freeze_encoder(model, n_layers: int) -> int:
    """冻结底层 ``n_layers`` 层（负值 = 全部冻结，只训分类头）。

    CPU 上 110M 模型全量反传很慢，而 400 条样本也不足以扰动底层权重，
    冻结底层既提速又能抑制小样本过拟合。
    """
    if not n_layers:
        return 0
    frozen = 0
    layers = getattr(getattr(model, "bert", None), "encoder", None)
    total = len(layers.layer) if layers is not None else 0
    n = total if n_layers < 0 else min(n_layers, total)
    for name, param in model.named_parameters():
        if "classifier" in name or "pooler" in name:
            continue
        if name.startswith("bert.embeddings") or any(
                f"bert.encoder.layer.{i}." in name for i in range(n)):
            param.requires_grad = False
            frozen += param.numel()
    return frozen


def _seed_binary_head(model, model_name: str) -> bool:
    """把二分类情感检查点的分类头迁移到三分类头（pos / neg / neu）。

    ``uer/roberta-base-finetuned-dianping-chinese`` 这类检查点已经在海量中文
    评论上微调成「负面 = 1~3 星 / 正面 = 4~5 星」，若直接用随机分类头覆盖，
    等于把最有价值的情感判别参数扔掉。这里把它的负类权重搬到 ``neg``、
    正类搬到 ``pos``，``neu`` 保持随机初始化。
    """
    import torch

    head = getattr(model, "classifier", None)
    if head is None or getattr(head, "out_features", 0) != len(LABELS):
        return False
    src = getattr(model.config, "_source_num_labels", None)
    if src != 2:
        return False
    # 只有当源检查点真的带情感语义标签时才搬（hfl 那类是 LABEL_0/LABEL_1，
    # 属于「未标注的通用底座」，搬过去毫无意义）
    if (getattr(model.config, "_source_neg_label", "") or "").lower().find("neg") < 0:
        return False
    src_neg = getattr(model.config, "_source_neg_id", 0)
    src_pos = getattr(model.config, "_source_pos_id", 1)
    with torch.no_grad():
        head.weight[LABEL2ID["neg"]].copy_(head.weight[src_neg])
        head.bias[LABEL2ID["neg"]].copy_(head.bias[src_neg])
        head.weight[LABEL2ID["pos"]].copy_(head.weight[src_pos])
        head.bias[LABEL2ID["pos"]].copy_(head.bias[src_pos])
    print(f"  已迁移二分类情感头：源 neg(id={src_neg}) -> neg，"
          f"源 pos(id={src_pos}) -> pos（neu 随机初始化）")
    return True


def train_model(model_name: str, texts: Sequence[str], labels: Sequence[int],
                tokenizer, batch: int, epochs: int, lr: float, seed: int,
                weights: Sequence[float] | None = None,
                freeze_layers: int = 0):
    """自写训练循环：不依赖 ``accelerate``，并且支持类别加权与主干冻结。

    （transformers 的 ``Trainer`` 需要额外装 accelerate；这里用几十行循环
    换掉它，既少一个依赖，也方便把类别权重加进去。）
    """
    import torch
    from torch.utils.data import DataLoader, TensorDataset
    from transformers import AutoConfig, AutoModelForSequenceClassification

    torch.manual_seed(seed)
    # 必须先从 config 读出**源检查点**的标签体系：一旦调用 from_pretrained
    # 传入 num_labels=3，id2label 就被改写成三分类的了，源信息再也拿不到。
    src_labels: Dict[int, str] = {}
    try:
        cfg = AutoConfig.from_pretrained(model_name)
        src_labels = dict(getattr(cfg, "id2label", None) or {})
    except Exception:  # 离线/取不到 config 时不阻断训练
        pass
    model = AutoModelForSequenceClassification.from_pretrained(
        model_name, num_labels=len(LABELS),
        id2label=ID2LABEL, label2id=LABEL2ID,
        ignore_mismatched_sizes=True)
    # 记录源标签体系，供 _seed_binary_head 决定怎么搬权重
    model.config._source_num_labels = len(src_labels)
    model.config._source_neg_id = next(
        (i for i, name in src_labels.items() if "neg" in str(name).lower()), 0)
    model.config._source_pos_id = next(
        (i for i, name in src_labels.items() if "pos" in str(name).lower()), 1)
    model.config._source_neg_label = str(src_labels.get(
        model.config._source_neg_id, ""))
    freeze_encoder(model, freeze_layers)
    _seed_binary_head(model, model_name)
    model.train()

    enc = tokenizer(list(texts), truncation=True, max_length=MAX_LEN,
                    padding=True, return_tensors="pt")
    ds = TensorDataset(enc["input_ids"], enc["attention_mask"],
                       torch.tensor(list(labels)))
    dl = DataLoader(ds, batch_size=batch, shuffle=True)
    opt = torch.optim.AdamW(model.parameters(), lr=lr)
    lossf = torch.nn.CrossEntropyLoss(
        weight=None if weights is None else torch.tensor(weights, dtype=torch.float))

    for _ in range(epochs):
        for ids, mask, y in dl:
            loss = lossf(model(input_ids=ids, attention_mask=mask).logits, y)
            loss.backward()
            opt.step()
            opt.zero_grad()
    return model


def predict(model, texts: Sequence[str], tokenizer, batch: int = 32) -> List[str]:
    import torch
    model.eval()
    out: List[str] = []
    with torch.no_grad():
        for i in range(0, len(texts), batch):
            enc = tokenizer(list(texts[i:i + batch]), truncation=True,
                            max_length=MAX_LEN, padding=True, return_tensors="pt")
            logits = model(**enc).logits
            out += [ID2LABEL[int(x)] for x in logits.argmax(-1)]
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="微调中文预训练模型做三分类情感判定")
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--folds", type=int, default=5)
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--batch", type=int, default=16)
    ap.add_argument("--lr", type=float, default=2e-5)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--include-distill", action="store_true",
                    help="把前身项目的 AI 标注也拿来训练（默认不用）")
    ap.add_argument("--no-class-weight", action="store_true",
                    help="关闭类别加权（用于对比：不加权时负面几乎学不到）")
    ap.add_argument("--freeze-layers", type=int, default=0,
                    help="冻结底层 N 层；-1 = 全部冻结只训分类头（CPU 提速用）")
    ap.add_argument("--dump-preds", default="",
                    help="把逐条预测写成 JSONL，便于诊断误判（如负例被判成中性）")
    ap.add_argument("--save", action="store_true", help="在全量数据上训练并保存模型")
    args = ap.parse_args()

    try:
        import torch  # noqa: F401
        from transformers import AutoTokenizer
    except ImportError as exc:
        print(f"缺少依赖：{exc}\n请先执行：python -m pip install torch transformers")
        return 1

    rows = load_rows(args.include_distill)
    print(f"标注数据 {len(rows)} 条，分布 "
          f"{dict(Counter(l for l, _ in rows))}")
    if len(rows) < 60:
        print("样本太少，无法交叉验证。")
        return 1

    tokenizer = AutoTokenizer.from_pretrained(args.model)
    texts = [t for _, t in rows]
    gold = [l for l, _ in rows]

    folds = stratified_folds(rows, args.folds, args.seed)
    gold_id = [LABEL2ID[l] for l in gold]
    cw = None if args.no_class_weight else class_weights(gold_id)
    if cw:
        print("类别权重（对抗不平衡）: pos %.2f / neg %.2f / neu %.2f"
              % (cw[0], cw[1], cw[2]))
    if args.freeze_layers:
        print(f"主干冻结：{'全部（只训分类头）' if args.freeze_layers < 0 else args.freeze_layers}"
              f" 层；模型 {args.model}")
    else:
        print(f"主干全量微调；模型 {args.model}")
    all_pred: List[str] = [""] * len(rows)
    t0 = time.time()
    for fi, test_idx in enumerate(folds):
        train_idx = [i for i in range(len(rows)) if i not in set(test_idx)]
        tr_texts = [texts[i] for i in train_idx]
        tr_labels = [LABEL2ID[gold[i]] for i in train_idx]
        te_texts = [texts[i] for i in test_idx]
        model = train_model(args.model, tr_texts, tr_labels, tokenizer,
                            args.batch, args.epochs, args.lr, args.seed + fi,
                            weights=cw, freeze_layers=args.freeze_layers)
        preds = predict(model, te_texts, tokenizer)
        for i, p in zip(test_idx, preds):
            all_pred[i] = p
        m = metrics([gold[i] for i in test_idx], preds)
        print(f"  第 {fi + 1}/{len(folds)} 折：acc {m['acc']:.3f}  "
              f"macroF1 {m['macro_f1']:.3f}  负F1 {m['neg_f1']:.3f} "
              f"(用时 {time.time() - t0:.0f}s)")

    m = metrics(gold, all_pred)
    print("\n" + "=" * 66)
    print(f"预训练模型微调（{args.model}，{args.folds} 折交叉验证）")
    print("=" * 66)
    if args.dump_preds:
        out = pathlib.Path(args.dump_preds)
        if not out.is_absolute():
            out = _ROOT / out
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", encoding="utf-8") as fh:
            for (lab, text), pred in zip(rows, all_pred):
                fh.write(json.dumps({"gold": lab, "pred": pred, "text": text},
                                    ensure_ascii=False) + "\n")
        print(f"逐条预测已写出 -> {out}")
    print(f"  准确率   : {m['acc']:.4f}")
    print(f"  宏平均F1 : {m['macro_f1']:.4f}")
    for lab, name in (("pos", "正面"), ("neg", "负面"), ("neu", "中性")):
        print(f"  {name}     : 精确 {m[f'{lab}_p']:.3f}  召回 {m[f'{lab}_r']:.3f}"
              f"  F1 {m[f'{lab}_f1']:.3f}")
    print("\n对照（同一批 500 条、同口径）：")
    print("  规则（词典）     : 准确率 0.676  宏F1 0.544  负面F1 0.275")
    print(f"  本模型           : 准确率 {m['acc']:.3f}  宏F1 {m['macro_f1']:.3f}"
          f"  负面F1 {m['neg_f1']:.3f}")
    print(f"\n总用时 {time.time() - t0:.0f} 秒")

    if args.save:
        print("\n在全量数据上训练并保存…")
        model = train_model(args.model, texts, gold_id, tokenizer,
                            args.batch, args.epochs, args.lr, args.seed,
                            weights=cw, freeze_layers=args.freeze_layers)
        SAVE_DIR.mkdir(parents=True, exist_ok=True)
        model.save_pretrained(str(SAVE_DIR))
        tokenizer.save_pretrained(str(SAVE_DIR))
        print(f"已保存到 {SAVE_DIR}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
