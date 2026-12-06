# -*- coding: utf-8 -*-
"""从人工标注数据生成 ``learned.json``（有监督的词极性词典）。

**这一步就是「让训练数据参与正负判断」的落地**：此前那批标注只训了一个
默认不加载的模型，对判定零影响；现在它直接产出词条，进入判定链路。

数据来源与可信度
----------------
* ``data/ml_标注待办/*_labeled.tsv``（约 500 条）—— 带 ``rule_said``/``score``
  列，是「规则说了什么 + 人工判定」，**可信，默认使用**。
* ``data/distill_待标注/*_labeled.tsv``（约 5000 条）—— 目录名含「蒸馏」，
  标注来源需人工确认，**默认不用**，确认无误后可加 ``--include-distill``。

用法::

    python tools/build_learned.py                  # 只用可信标注
    python tools/build_learned.py --dry-run        # 只统计不写盘
    python tools/build_learned.py --include-distill
"""
from __future__ import annotations

import argparse
import glob
import pathlib
import sys

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bclens.analysis.pipeline import default_engine          # noqa: E402
from bclens.nlp.supervised import (                          # noqa: E402
    learn_from_labels, load_labeled_rows, write_lexicon)

TRUSTED = "data/ml_标注待办/*_labeled.tsv"
DISTILL = "data/distill_待标注/*_labeled.tsv"
TARGET = _ROOT / "bclens" / "nlp" / "data" / "learned.json"


def main() -> int:
    ap = argparse.ArgumentParser(description="从人工标注生成词极性词典")
    ap.add_argument("--include-distill", action="store_true",
                    help="同时使用 distill_待标注（标注来源需自行确认）")
    ap.add_argument("--dry-run", action="store_true", help="只统计，不写盘")
    ap.add_argument("--out", default=str(TARGET))
    args = ap.parse_args()

    paths = sorted(glob.glob(str(_ROOT / TRUSTED)))
    if args.include_distill:
        paths += sorted(glob.glob(str(_ROOT / DISTILL)))
    rows = load_labeled_rows(paths)
    print(f"读取标注 {len(rows)} 条（{len(paths)} 个文件）")
    if not rows:
        print("没有读到标注数据，检查路径：", TRUSTED)
        return 1

    # 生成时必须基于**不含 learned.json 的干净词典**：否则上一次生成的结果
    # 已经进入词典，这些词会被判成「已收录且同号」而跳过，于是每重新生成
    # 一次就丢掉一批之前补的词（实测 5 条 → 2 条）。这里临时挪开它。
    target = pathlib.Path(args.out)
    stash = target.with_name(target.name + ".stash")
    if target.is_file():
        target.rename(stash)
    try:
        engine = default_engine()
        entries = learn_from_labels(rows, engine.lexicon, engine.tokenizer)
    finally:
        if stash.is_file():
            stash.rename(target)
    added = [e for e in entries if "补充" in e["note"]]
    fixed = [e for e in entries if "纠错" in e["note"]]
    print(f"学得 {len(entries)} 条：补充 {len(added)} / 纠错 {len(fixed)}")
    for e in entries[:18]:
        kind = "补充" if "补充" in e["note"] else "纠错"
        print("   [%s] %-8s %+.2f   %s" % (kind, e["term"],
              e["polarity"] * e["weight"], e["note"][:64]))

    if args.dry_run:
        return 0
    n = write_lexicon(entries, args.out)
    print(f"\n已写入 {args.out}（{n} 条）")
    print("下次 analyze 会自动加载它——训练数据自此参与正负判断。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
