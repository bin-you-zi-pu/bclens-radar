"""主动学习采样：挑出「规则最判不准」的样本请人标注。

为什么不做随机抽样
------------------
随机抽 50 条，其中大部分是规则已经判对的简单样本——标了也不长知识。
主动学习挑的是**信息量最大**的那批：规则在它们身上犹豫、或者自相矛盾。
同样标 50 条，对模型的提升可能差好几倍。

采样依据（按优先级）
--------------------
1. **边界样本**：归一化得分最接近自适应阈值的——规则随时可能翻盘
2. **褒贬并存**：``mixed=True`` 的，正负两侧势均力敌
3. **自相矛盾**：高强度却判中性（强度满格却说没情绪）
4. **反讽不确定**：``irony_score`` 落在中间地带，翻不翻转都说得通

输出 ``data/主动学习待标注.tsv``，格式是「编号 \\t 评论 \\t 系统判定 \\t 空白列」，
空白列填 ``pos`` / ``neg`` / ``neu`` 即可，填完可直接喂给 ``train_model.py``。
"""
from __future__ import annotations

import argparse
import pathlib
import sys
from typing import Any, Dict, List, Tuple

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bclens import config
from bclens.analysis.pipeline import default_engine
from bclens.store.corpus import load_corpus

CORPUS = "data/BV16io9YTEqH.jsonl"
OUT = "data/主动学习待标注.tsv"


def uncertainty(result: Any, threshold: float = 0.15) -> Tuple[float, str]:
    """给一条评论的「不确定度」打分，返回 (分数, 原因)。

    分数越大越该请人标。四个信号各自独立，取最大者。
    """
    score = 0.0
    reason = ""
    norm = abs(getattr(result, "normalized", 0.0))
    margin = abs(norm - threshold)

    # 1) 贴着判定边界
    if margin < threshold * 0.35:
        s = 1.0 - margin / (threshold * 0.35)
        if s > score:
            score, reason = s, f"贴着边界({getattr(result, 'normalized', 0):+.3f})"

    # 2) 褒贬并存
    if getattr(result, "mixed", False):
        s = 0.6 + 0.4 * float(getattr(result, "conflict", 0.0))
        if s > score:
            score, reason = s, f"褒贬并存(冲突度{getattr(result, 'conflict', 0):.2f})"

    # 3) 高强度却判中性 —— 自相矛盾
    if getattr(result, "label", "") == config.LABEL_NEU \
            and getattr(result, "intensity", 0.0) >= 0.65:
        s = 0.55 + 0.45 * float(getattr(result, "intensity", 0.0))
        if s > score:
            score, reason = s, f"高强度却判中性(强度{getattr(result, 'intensity', 0):.2f})"

    # 4) 反讽不确定
    irony = float(getattr(result, "irony_score", 0.0))
    if 0.25 <= irony <= 0.7:
        s = 0.5 + 0.3 * (1.0 - abs(irony - 0.475) / 0.225)
        if s > score:
            score, reason = s, f"反讽不确定({irony:.2f})"

    return score, reason


def main() -> int:
    ap = argparse.ArgumentParser(description="主动学习采样")
    ap.add_argument("-n", type=int, default=40, help="抽多少条")
    ap.add_argument("--min-len", type=int, default=8, help="最短字符数")
    ap.add_argument("--exclude-labeled", action="store_true", default=True,
                    help="排除已标注过的样本")
    args = ap.parse_args()

    engine = default_engine()
    comments = load_corpus(_ROOT / CORPUS)

    # 已标注的正文，用于去重
    labeled: set = set()
    gold = _ROOT / "data" / "eval_set.tsv"
    if args.exclude_labeled and gold.is_file():
        for line in gold.read_text(encoding="utf-8").splitlines():
            parts = line.split("\t")
            if len(parts) >= 4 and parts[0].strip() in ("pos", "neg", "neu"):
                labeled.add(parts[3].strip()[:40])

    rows: List[Tuple[float, str, Any, str]] = []
    for c in comments:
        text = c.content.replace("\n", " ").strip()
        if len(text) < args.min_len or text[:40] in labeled:
            continue
        r = engine.analyze(text)
        s, why = uncertainty(r)
        if s > 0.3:
            rows.append((s, why, r, text))

    rows.sort(key=lambda x: (-x[0], -len(x[3])))
    picked = rows[:args.n]

    out = _ROOT / OUT
    lines = [
        "# 主动学习待标注：这些是系统最没把握的样本",
        "# 请在最后一列填 pos / neg / neu（中性），填完运行：",
        "#   python tools/train_model.py --from-labels data/主动学习待标注.tsv",
        "#",
        "label\tsystem\tscore\ttext\treason",
    ]
    for s, why, r, text in picked:
        lines.append(f"\t{r.label}\t{r.normalized:+.3f}\t{text[:200]}\t{why}")

    out.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print("=" * 74)
    print(f"已生成 {out.relative_to(_ROOT)}（{len(picked)} 条，候选池 {len(rows)} 条）")
    print("=" * 74)
    for i, (s, why, r, text) in enumerate(picked, 1):
        print(f"{i:>2}. [{r.label} {r.normalized:+.2f}] {text[:56]}")
        print(f"      ↑ {why}")
    print()
    print(f"请把判定填进 {pathlib.Path(OUT).name} 的 label 列（pos/neg/neu），"
          f"然后我可以用它重新训练。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
