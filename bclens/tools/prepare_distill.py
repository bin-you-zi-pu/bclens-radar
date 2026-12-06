"""准备蒸馏用的待标注语料。

目标
----
用 LLM 给几千条**真实二游评论**打标注，再蒸馏成离线小模型。
关键前提是**同领域**——公开数据集（酒店/外卖）迁移过来只有 52%，
因为词袋模型学的就是词汇，跨领域几乎不重叠。

数据来源
--------
``data/BV16io9YTEqH.jsonl`` + ``输出/BV1NCHf6eE6j.jsonl``（都是真实抓取的
二游视频评论，合计约 6300 条）。

**必须排除已标注过的样本**，否则蒸馏出的模型在评估时会作弊：
* ``data/eval_set.tsv`` —— 使用者人工标注，是最重要的测试集
* ``data/ml_标注待办/*_labeled.tsv`` —— 之前那 500 条独立标注

分层策略
--------
不做纯随机：按「规则不确定度」分层抽一半，保证难例被覆盖；
另一半随机，保证常见情况不被漏掉。
"""
from __future__ import annotations

import argparse
import glob
import pathlib
import random
import re
import sys
from typing import Any, List, Set, Tuple

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bclens import config
from bclens.analysis.pipeline import default_engine
from bclens.store.corpus import load_corpus

SOURCES = ["data/BV16io9YTEqH.jsonl", "输出/BV1NCHf6eE6j.jsonl"]
OUT_DIR = "data/distill_待标注"
LABELS = ("pos", "neg", "neu")


def collected_texts() -> Set[str]:
    """所有已经标注过、不能进入训练集的正文前缀。"""
    seen: Set[str] = set()
    gold = _ROOT / "data/eval_set.tsv"
    if gold.is_file():
        for line in gold.read_text(encoding="utf-8").splitlines():
            parts = line.split("\t")
            if len(parts) >= 4 and parts[0].strip() in LABELS:
                seen.add(parts[3].strip()[:40])
    for p in glob.glob(str(_ROOT / "data/ml_标注待办/*_labeled.tsv")):
        for line in pathlib.Path(p).read_text(encoding="utf-8").splitlines():
            if not line.strip() or line.startswith("#") or line.startswith("id\t"):
                continue
            f = line.split("\t")
            if len(f) >= 3 and f[1].strip() in LABELS:
                seen.add(f[2].strip()[:40])
    return seen


def uncertainty(r: Any) -> float:
    """规则对这条的「没把握程度」（与 prepare_annotation 一致）。"""
    s = 0.0
    norm = abs(getattr(r, "normalized", 0.0))
    thr = getattr(r, "threshold", 0) or config.NEUTRAL_THRESHOLD
    margin = abs(norm - thr) / max(thr, 1e-6)
    if margin < 1.0:
        s = max(s, 1.0 - margin)
    if getattr(r, "mixed", False):
        s = max(s, 0.75 + 0.25 * float(getattr(r, "conflict", 0.0)))
    if getattr(r, "label", "") == config.LABEL_NEU and getattr(r, "intensity", 0.0) >= 0.6:
        s = max(s, 0.7 + 0.3 * float(getattr(r, "intensity", 0.0)))
    irony = float(getattr(r, "irony_score", 0.0))
    if 0.25 <= irony <= 0.7:
        s = max(s, 0.6)
    return s


def main() -> int:
    ap = argparse.ArgumentParser(description="准备蒸馏标注数据")
    ap.add_argument("-n", type=int, default=5000, help="总共标多少条")
    ap.add_argument("--per-file", type=int, default=250, help="每片多少条")
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--min-len", type=int, default=4)
    args = ap.parse_args()

    rng = random.Random(args.seed)
    engine = default_engine()
    exclude = collected_texts()
    print(f"已标注样本 {len(exclude)} 条将被排除（避免评估泄漏）")

    pool: List[Tuple[float, str, Any, str]] = []
    seen: Set[str] = set()
    for rel in SOURCES:
        path = _ROOT / rel
        if not path.is_file():
            print(f"  跳过（不存在）: {rel}")
            continue
        comments = load_corpus(path)
        kept = 0
        for c in comments:
            text = c.content.replace("\n", " ").strip()
            key = text[:40]
            if len(text) < args.min_len or key in seen or key in exclude:
                continue
            seen.add(key)
            r = engine.analyze(text)
            pool.append((uncertainty(r), text, r, rel))
            kept += 1
        print(f"  {rel}: 可用 {kept} 条")
    print(f"候选池 {len(pool)} 条")

    pool.sort(key=lambda x: -x[0])
    half = args.n // 2
    picked = pool[:half]
    rest = pool[half:]
    rng.shuffle(rest)
    picked += rest[:max(0, args.n - len(picked))]
    rng.shuffle(picked)

    out_dir = _ROOT / OUT_DIR
    if out_dir.exists():
        for f in out_dir.glob("*.tsv"):
            f.unlink()
    out_dir.mkdir(parents=True, exist_ok=True)

    per = args.per_file
    n_files = (len(picked) + per - 1) // per
    for fi in range(n_files):
        chunk = picked[fi * per:(fi + 1) * per]
        lines = [
            "# 请为每条评论判定情绪倾向：pos（正面）/ neg（负面）/ neu（中性）",
            "# 只改 label 列。判断依据是**评论者表达的态度**，不是内容描述了什么情绪。",
            "id\tlabel\ttext",
        ]
        for j, (unc, text, r, src) in enumerate(chunk, 1):
            lines.append(f"{fi * per + j}\t\t{text[:300]}")
        (out_dir / f"part_{fi + 1:02d}.tsv").write_text("\n".join(lines) + "\n",
                                                        encoding="utf-8")

    print(f"\n已生成 {n_files} 个分片，共 {len(picked)} 条 → {OUT_DIR}/")
    print(f"  其中「规则最没把握」{half} 条 + 随机 {len(picked) - half} 条")
    return 0


if __name__ == "__main__":
    sys.exit(main())
