"""准备机器学习用的标注集。

为什么需要这个
--------------
前面的实验证明了：**用规则引擎的标注训练模型 = 模型只会复制规则**
（两者准确率完全一致，模型 top 特征全是 `r.label.*`）。

要训练出有独立价值的模型，训练标签必须**独立于规则**。这里采用的办法是
让语言模型（而不是规则）来做标注——它的判断来自语义理解，与规则的显式
逻辑是不同来源。使用者的 68 条人工标注则留作**独立测试集**，不参与训练。

分层抽样
--------
不做随机抽样，而是按「规则不确定度 × 情绪类别 × 文本长度」分层，
保证训练集覆盖各种情况，尤其是规则容易出错的那部分。

输出
----
``data/ml_标注待办/*.tsv`` 分片文件，每片 100 条，便于并行标注。
"""
from __future__ import annotations

import argparse
import pathlib
import random
import sys
from typing import Any, Dict, List, Tuple

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bclens import config
from bclens.analysis.pipeline import default_engine
from bclens.store.corpus import load_corpus

SOURCES = ["data/BV16io9YTEqH.jsonl", "输出/BV1NCHf6eE6j.jsonl"]
OUT_DIR = "data/ml_标注待办"
LABELS = ("pos", "neg", "neu")


def uncertainty(result: Any) -> float:
    """规则对这条评论的「没把握程度」，0~1，越大越该标。"""
    score = 0.0
    norm = abs(getattr(result, "normalized", 0.0))
    thr = getattr(result, "threshold", config.NEUTRAL_THRESHOLD) or config.NEUTRAL_THRESHOLD
    margin = abs(norm - thr) / max(thr, 1e-6)
    if margin < 1.0:
        score = max(score, 1.0 - margin)              # 贴着判定边界
    if getattr(result, "mixed", False):
        score = max(score, 0.75 + 0.25 * float(getattr(result, "conflict", 0.0)))
    if getattr(result, "label", "") == config.LABEL_NEU \
            and getattr(result, "intensity", 0.0) >= 0.6:
        score = max(score, 0.7 + 0.3 * float(getattr(result, "intensity", 0.0)))
    irony = float(getattr(result, "irony_score", 0.0))
    if 0.25 <= irony <= 0.7:
        score = max(score, 0.6)
    return score


def main() -> int:
    ap = argparse.ArgumentParser(description="准备机器学习标注集")
    ap.add_argument("-n", type=int, default=500, help="总共要标多少条")
    ap.add_argument("--per-file", type=int, default=100, help="每片多少条")
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()

    rng = random.Random(args.seed)
    engine = default_engine()

    # 已由使用者标注过的正文（作为独立测试集，绝不进训练集）
    test_texts: set = set()
    gold = _ROOT / "data" / "eval_set.tsv"
    if gold.is_file():
        for line in gold.read_text(encoding="utf-8").splitlines():
            parts = line.split("\t")
            if len(parts) >= 4 and parts[0].strip() in LABELS:
                test_texts.add(parts[3].strip()[:40])

    pool: List[Tuple[float, str, Any, str]] = []
    seen: set = set()
    for rel in SOURCES:
        path = _ROOT / rel
        if not path.is_file():
            print(f"跳过（不存在）: {rel}")
            continue
        comments = load_corpus(path)
        print(f"载入 {rel}: {len(comments)} 条")
        for c in comments:
            text = c.content.replace("\n", " ").strip()
            key = text[:40]
            if len(text) < 4 or key in seen or key in test_texts:
                continue
            seen.add(key)
            r = engine.analyze(text)
            pool.append((uncertainty(r), text, r, rel))

    print(f"候选池 {len(pool)} 条")

    # 分层：一半取「规则最没把握的」，一半随机（保证覆盖常见情况）
    pool.sort(key=lambda x: -x[0])
    half = args.n // 2
    picked = pool[:half]
    rest = pool[half:]
    rng.shuffle(rest)
    picked += rest[:args.n - len(picked)]
    rng.shuffle(picked)

    out_dir = _ROOT / OUT_DIR
    if out_dir.exists():
        for f in out_dir.glob("*.tsv"):
            f.unlink()
    out_dir.mkdir(parents=True, exist_ok=True)

    rows: List[Dict[str, Any]] = []
    for i, (unc, text, r, src) in enumerate(picked, 1):
        rows.append({"id": i, "text": text[:300], "rule": r.label,
                     "score": r.normalized, "unc": unc, "src": src})

    per = args.per_file
    n_files = (len(rows) + per - 1) // per
    for fi in range(n_files):
        chunk = rows[fi * per:(fi + 1) * per]
        lines = ["# 请为每条评论判定情绪倾向：pos（正面）/ neg（负面）/ neu（中性）",
                 "# 只改 label 列，其余列不要动。判断依据是**评论者表达的态度**，",
                 "# 不是评论里描述的内容是什么情绪。",
                 "id\tlabel\ttext\trule_said\tscore"]
        for r in chunk:
            lines.append(f"{r['id']}\t\t{r['text']}\t{r['rule']}\t{r['score']:+.3f}")
        (out_dir / f"batch_{fi + 1:02d}.tsv").write_text("\n".join(lines) + "\n",
                                                         encoding="utf-8")

    print(f"\n已生成 {n_files} 个分片，共 {len(rows)} 条 → {OUT_DIR}/")
    print(f"  （已排除使用者标注过的 {len(test_texts)} 条，它们留作独立测试集）")
    print(f"  其中「规则最没把握」的 {half} 条 + 随机 {len(rows) - half} 条")
    return 0


if __name__ == "__main__":
    sys.exit(main())
