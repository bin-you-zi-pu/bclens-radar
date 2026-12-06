"""最终验证：把所有指标跑一遍，给出统一报告。

覆盖四类证据：

1. **单元测试** —— 代码正确性（含 GUI 冒烟）
2. **语言学机制对照** —— 九类机制是否真的生效
3. **三个评估集** —— 三种不同来源的标注，避免单一测试集的偏倚
   * 使用者人工标注 68 条（最可信，但样本小）
   * 独立标注 500 条（难例为主）
   * 蒸馏标注 5000 条（覆盖广，同领域）
4. **端到端** —— 真实语料从分析到出报告

三者一起看才能判断系统真实水平，单看任何一个都会被误导
（早期只看 68 条时得到 77.9%，换到 5000 条上只有 61.6%，就是这个原因）。
"""
from __future__ import annotations

import collections
import glob
import io
import pathlib
import subprocess
import sys
import unittest

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bclens import config
from bclens.analysis.pipeline import default_engine
from bclens.store.corpus import load_corpus

LAB = ("pos", "neg", "neu")


def metrics(gold, pred):
    m = collections.Counter(zip(gold, pred))
    f1s, per = [], {}
    for lb in LAB:
        tp = m[(lb, lb)]
        fn = sum(m[(lb, x)] for x in LAB if x != lb)
        fp = sum(m[(x, lb)] for x in LAB if x != lb)
        pr = tp / (tp + fp) if tp + fp else 0.0
        rc = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * pr * rc / (pr + rc) if pr + rc else 0.0
        f1s.append(f1)
        per[lb] = f1
    acc = sum(1 for a, b in zip(gold, pred) if a == b) / max(1, len(gold))
    return {"acc": acc, "macro_f1": sum(f1s) / 3, **per}


def load_labeled(dirs):
    rows = []
    for d in dirs:
        for p in sorted(glob.glob(str(_ROOT / d / "*_labeled.tsv"))):
            for line in pathlib.Path(p).read_text(encoding="utf-8").splitlines():
                if not line.strip() or line.startswith("#") or line.startswith("id\t"):
                    continue
                f = line.split("\t")
                if len(f) >= 3 and f[1].strip() in LAB:
                    rows.append((f[1].strip(), f[2].strip()))
    seen, uniq = set(), []
    for lb, t in rows:
        k = t[:40]
        if k in seen:
            continue
        seen.add(k)
        uniq.append((lb, t))
    return uniq


def load_gold():
    index = {}
    for c in load_corpus(_ROOT / "data/BV16io9YTEqH.jsonl"):
        t = c.content.replace("\n", " ").strip()
        if t:
            index[t[:50]] = t
    rows = []
    for line in (_ROOT / "data/eval_set.tsv").read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#") or line.startswith("label"):
            continue
        f = line.split("\t")
        if len(f) >= 4 and f[0].strip() in LAB:
            s = f[3].strip()
            rows.append((f[0].strip(), index.get(s[:50], s)))
    return rows


def section(title: str) -> None:
    print("\n" + "=" * 70)
    print(title)
    print("=" * 70)


def main() -> int:
    engine = default_engine()
    results = {}

    # ---------------- 1. 单元测试 ----------------
    section("1. 单元测试")
    loader = unittest.TestLoader()
    suite = loader.discover(str(_ROOT / "tests"), top_level_dir=str(_ROOT))
    buf = io.StringIO()
    runner = unittest.TextTestRunner(stream=buf, verbosity=0)
    res = runner.run(suite)
    total = res.testsRun
    ok = total - len(res.failures) - len(res.errors)
    print(f"  {ok}/{total} 通过"
          f"{'（全部通过）' if ok == total else '  ✗ 有失败：'}")
    for t, _ in res.failures + res.errors:
        print(f"    ✗ {t}")
    results["unit"] = (ok, total)

    # ---------------- 2. 语言学机制对照 ----------------
    section("2. 语言学机制对照用例")
    out = subprocess.run([sys.executable, str(_ROOT / "tools/demo_linguistics.py")],
                         capture_output=True, text=True, encoding="utf-8",
                         cwd=str(_ROOT))
    lines = (out.stdout or "").splitlines()
    checks = [ln for ln in lines if ln.startswith("  ✓") or ln.startswith("  ✗")]
    passed = sum(1 for ln in checks if ln.startswith("  ✓"))
    print(f"  {passed}/{len(checks)} 通过")
    for ln in checks:
        if ln.startswith("  ✗"):
            print(ln)
    results["ling"] = (passed, len(checks))

    # ---------------- 3. 三个评估集 ----------------
    section("3. 评估集（三种来源）")
    print(f"  {'数据集':<26}{'条数':>7}{'准确率':>9}{'宏F1':>8}"
          f"{'pos':>7}{'neg':>7}{'neu':>7}")
    print("  " + "-" * 68)
    for name, rows in (
        ("使用者人工标注", load_gold()),
        ("独立标注(难例)", load_labeled(["data/ml_标注待办"])),
        ("蒸馏标注(同领域)", load_labeled(["data/distill_待标注"])),
    ):
        if not rows:
            print(f"  {name:<26}   （无数据）")
            continue
        pred = [engine.analyze(t).label for _, t in rows]
        m = metrics([g for g, _ in rows], pred)
        print(f"  {name:<26}{len(rows):>7}{m['acc']:>8.1%}{m['macro_f1']:>8.3f}"
              f"{m['pos']:>7.3f}{m['neg']:>7.3f}{m['neu']:>7.3f}")
        results[name] = m

    # ---------------- 4. 端到端 ----------------
    section("4. 端到端（真实语料 → 报告）")
    corpus = _ROOT / "data/BV16io9YTEqH.jsonl"
    rep = _ROOT / "data/_final_check.html"
    r = subprocess.run([sys.executable, "-m", "bclens", "analyze", str(corpus),
                        "--report", str(rep)],
                       capture_output=True, text=True, encoding="utf-8",
                       cwd=str(_ROOT))
    ok_e2e = rep.is_file() and r.returncode == 0
    print(f"  分析真实语料并生成报告：{'✓ 成功' if ok_e2e else '✗ 失败'}")
    if ok_e2e:
        for ln in (r.stdout or "").splitlines():
            if "情绪分布" in ln or "情感强度" in ln or "受众结构" in ln:
                print("   ", ln.strip())
        print(f"    报告大小 {rep.stat().st_size / 1024:.0f} KB")
        rep.unlink(missing_ok=True)
    else:
        print((r.stderr or "")[-500:])
    results["e2e"] = ok_e2e

    # ---------------- 汇总 ----------------
    section("汇总")
    allok = results["unit"][0] == results["unit"][1] \
        and results["ling"][0] == results["ling"][1] and ok_e2e
    print(f"  单元测试      {results['unit'][0]}/{results['unit'][1]}")
    print(f"  机制对照      {results['ling'][0]}/{results['ling'][1]}")
    print(f"  端到端        {'通过' if ok_e2e else '失败'}")
    print(f"\n  三个评估集上的准确率：")
    for k in ("使用者人工标注", "独立标注(难例)", "蒸馏标注(同领域)"):
        v = results.get(k)
        if isinstance(v, dict):
            print(f"    {k:<20}{v['acc']:>7.1%}   宏F1 {v['macro_f1']:.3f}")
    print(f"\n  结论：{'全部通过' if allok else '存在失败项，需要修复'}")
    return 0 if allok else 1


if __name__ == "__main__":
    sys.exit(main())
