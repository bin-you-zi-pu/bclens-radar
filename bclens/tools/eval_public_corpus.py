"""跨域验证：把规则引擎丢到公开中文情感数据集上跑一遍。

为什么必须做
------------
之前所有成绩（66.8%）都来自项目自己的 500 条二游标注，而词典就是为二游调的。
换成公开数据集（外卖评价、酒店评论）才知道：**它到底是学会了情感，还是背下了词典**。

评估口径
--------
公开集是二分类（正/负），我们的引擎输出三分类。直接算准确率会冤枉它——
「中性」在这个集上必然算错。所以同时报三个数：

1. **三分类准确率**：neutral 也算错，最严格；
2. **覆盖率**：引擎敢给出正/负的比例；
3. **判出极性时的准确率**：在它「有态度」的那部分里，对多少。

第 3 个最能说明问题：如果覆盖率只有 40%、其中 85% 对，那引擎是「保守但准」；
如果覆盖 40%、只有 60% 对，那它是「又漏又错」。
"""
from __future__ import annotations

import collections
import csv
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def load(path: pathlib.Path):
    rows = []
    with path.open(encoding="utf-8-sig", newline="") as fh:
        for r in csv.DictReader(fh):
            lab = (r.get("label") or "").strip()
            txt = (r.get("review") or "").strip()
            if lab in ("0", "1") and txt:
                rows.append(("pos" if lab == "1" else "neg", txt))
    return rows


def evaluate(name: str, rows, eng) -> dict:
    preds, golds = [], []
    for gold, text in rows:
        r = eng.analyze(text)
        golds.append(gold)
        preds.append(r.label)

    n = len(golds)
    # 1) 三分类严格准确率
    strict = sum(1 for g, p in zip(golds, preds) if g == p) / n
    # 2) 覆盖率
    covered = [i for i, p in enumerate(preds) if p in ("pos", "neg")]
    cov = len(covered) / n
    # 3) 判出极性时的准确率
    acc_cov = (sum(1 for i in covered if preds[i] == golds[i]) / len(covered)
               if covered else 0.0)
    # 二分类宏 F1（只看判出极性的部分，neutral 记为漏判）
    per = {}
    for lab in ("pos", "neg"):
        tp = sum(1 for g, p in zip(golds, preds) if g == lab and p == lab)
        fp = sum(1 for g, p in zip(golds, preds) if g != lab and p == lab)
        fn = sum(1 for g, p in zip(golds, preds) if g == lab and p != lab)
        pr = tp / (tp + fp) if tp + fp else 0.0
        rc = tp / (tp + fn) if tp + fn else 0.0
        per[lab] = (pr, rc, 2 * pr * rc / (pr + rc) if pr + rc else 0.0,
                    sum(1 for g in golds if g == lab))
    macro = sum(v[2] for v in per.values()) / 2

    print(f"\n=== {name}（{n} 条）===")
    print(f"  三分类严格准确率 : {strict:.1%}")
    print(f"  极性覆盖率       : {cov:.1%}（其余判为中性）")
    print(f"  判出极性时准确率 : {acc_cov:.1%}")
    print(f"  二分类宏 F1      : {macro:.3f}")
    for lab, (pr, rc, f1, cnt) in per.items():
        print(f"    {lab}: P {pr:.2f}  R {rc:.2f}  F1 {f1:.2f}  (人工 {cnt} 条)")
    cm = collections.Counter(zip(golds, preds))
    print(f"  混淆（行=人工，列=引擎）：pos→{dict((k[1], v) for k, v in cm.items() if k[0]=='pos')}")
    print(f"                          neg→{dict((k[1], v) for k, v in cm.items() if k[0]=='neg')}")
    return {"n": n, "strict": strict, "cov": cov, "acc_cov": acc_cov,
            "macro": macro}


def main() -> int:
    from bclens.analysis.pipeline import default_engine
    eng = default_engine()
    print(f"分词后端：{eng.tokenizer.backend if hasattr(eng, 'tokenizer') else '?'}")

    files = [("外卖评价 waimai_10k", ROOT / "data" / "external" / "waimai_10k.csv"),
             ("酒店评论 ChnSentiCorp", ROOT / "data" / "external" / "ChnSentiCorp_htl_all.csv")]
    out = {}
    for name, path in files:
        if not path.is_file():
            print(f"跳过 {name}：缺少文件")
            continue
        rows = load(path)
        if rows:
            out[name] = evaluate(name, rows, eng)

    print("\n" + "=" * 62)
    print("对照：项目自己的 500 条二游标注（三分类）—— 67~69%")
    print("注意：二游集的「中性」占 66%，而公开集是纯二分类（无中性）")
    print("=" * 62)
    return 0


if __name__ == "__main__":
    sys.exit(main())
