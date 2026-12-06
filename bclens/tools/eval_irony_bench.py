# -*- coding: utf-8 -*-
"""反讽识别的双基准评测：覆盖率和误伤率一起量。

为什么此前只有单边指标
----------------------
NTU Irony Corpus 是**纯正例**（1005 条全部确认是反讽），只能量"认得多少"，
量不出"错杀多少"。于是反讽模块长期处于"覆盖 41%、但不知道误伤多少"的状态。

Ciron（微博 8766 条、5 级标注）与 Comment1000（17028 条、含 emoji 版）
带来了**负例**，所以现在可以报一组成对的指标：

* recall（正例里认出多少）
* specificity（负例里没误判多少）
* balanced accuracy = (recall + specificity) / 2

对照组：SnowNLP —— 报告里给的是现成基线，正好用来判断"我们的规则到底值不值"。
"""
from __future__ import annotations

import collections
import json
import pathlib
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DATA = ROOT / "data" / "irony_datasets"


def load_ciron():
    """Ciron 是 5 级标注：1=不反讽 … 5=强反讽。取 1 为负、4/5 为正。"""
    pos, neg = [], []
    for name in ("train.tsv", "dev.tsv", "test.tsv"):
        f = DATA / "ciron" / name
        if not f.is_file():
            continue
        for line in f.read_text(encoding="utf-8-sig").splitlines():
            parts = line.split("\t")
            if len(parts) < 2 or not parts[1].strip().isdigit():
                continue
            text, lab = parts[0].strip(), int(parts[1].strip())
            if lab == 1:
                neg.append(text)
            elif lab >= 4:
                pos.append(text)
    return pos, neg


def load_comment1000():
    """Comment1000：irony 列是 2 分类人工标注；纯文本与 emoji 两版都取。"""
    pos, neg = [], []
    for name in ("1000_for_test.csv", "puretext_comments.csv", "emoji_comments.csv"):
        f = DATA / "comment1000" / name
        if not f.is_file():
            continue
        lines = f.read_text(encoding="utf-8-sig").splitlines()
        for line in lines[1:]:                    # 跳表头
            parts = line.split(",")
            if len(parts) < 2:
                continue
            text, lab = parts[0].strip(), parts[1].strip()
            if not text or lab not in ("0", "1"):
                continue
            (pos if lab == "1" else neg).append(text)
    return pos, neg


def main() -> int:
    from bclens.analysis.pipeline import default_engine
    eng = default_engine()

    for name, loader in (("Ciron", load_ciron), ("Comment1000", load_comment1000)):
        pos, neg = loader()
        if not pos or not neg:
            print(f"\n=== {name}：数据不足（正 {len(pos)} / 负 {len(neg)}）===")
            continue
        # 控制规模，负例远多于正例时按比例抽样，避免评测过慢
        cap = 400
        pos_s = pos[:cap]
        neg_s = neg[:cap]
        bclens_pos = sum(1 for t in pos_s if eng.analyze(t).irony_score >= 0.5)
        bclens_neg = sum(1 for t in neg_s if eng.analyze(t).irony_score >= 0.5)
        rec = bclens_pos / len(pos_s)
        spec = 1 - bclens_neg / len(neg_s)
        # SnowNLP 基线：分越低越可能是反讽（它会把反讽判成正/中性）
        try:
            from snownlp import SnowNLP
            sn_pos = sum(1 for t in pos_s if SnowNLP(t).sentiments < 0.5)
            sn_neg = sum(1 for t in neg_s if SnowNLP(t).sentiments < 0.5)
            sn_rec = sn_pos / len(pos_s)
            sn_spec = 1 - sn_neg / len(neg_s)
        except Exception:
            sn_rec = sn_spec = float("nan")
        print(f"\n{'=' * 72}")
        print(f"{name}  正例 {len(pos)} 条 / 负例 {len(neg)} 条"
              f"（各抽取 {len(pos_s)}/{len(neg_s)} 评测）")
        print(f"{'=' * 72}")
        print(f"  {'方案':<14}{'召回(正例)':>11}{'特异度(负例)':>13}{'平衡准确率':>12}")
        print(f"  {'bclens 规则':<14}{rec:>10.1%}{spec:>13.1%}"
              f"{(rec + spec) / 2:>12.1%}")
        if sn_rec == sn_rec:      # 非 NaN
            print(f"  {'SnowNLP':<14}{sn_rec:>10.1%}{sn_spec:>13.1%}"
                  f"{(sn_rec + sn_spec) / 2:>12.1%}")
        # 误伤样例
        fp = [t for t in neg_s if eng.analyze(t).irony_score >= 0.5][:5]
        if fp:
            print(f"  误伤样例（被判反讽但实为正常）：")
            for t in fp:
                print(f"    · {t[:60]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
