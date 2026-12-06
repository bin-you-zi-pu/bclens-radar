"""分析：规则引擎与 LLM 怎么融合才划算。

单模型 68.0% vs 66.8% 在 500 条样本上不显著（此前测过 CI 约 ±4pp），
所以真正有价值的问题是：**两者分歧时该信谁**。这里穷举几种简单策略，
看有没有哪一种能明显超过两者各自的成绩。
"""
from __future__ import annotations

import collections
import json
import pathlib


def scores(gold, pred):
    n = len(gold)
    acc = sum(1 for g, p in zip(gold, pred) if g == p) / n
    per = {}
    for lab in ("pos", "neg", "neu"):
        tp = sum(1 for g, p in zip(gold, pred) if g == lab and p == lab)
        fp = sum(1 for g, p in zip(gold, pred) if g != lab and p == lab)
        fn = sum(1 for g, p in zip(gold, pred) if g == lab and p != lab)
        pr = tp / (tp + fp) if tp + fp else 0.0
        rc = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * pr * rc / (pr + rc) if pr + rc else 0.0
        per[lab] = (pr, rc, f1)
    macro = sum(v[2] for v in per.values()) / 3
    return acc, macro, per


def main() -> int:
    p = pathlib.Path(__file__).resolve().parent / "_llm_eval_Qwen3-8B.json"
    d = json.loads(p.read_text(encoding="utf-8"))
    gold, llm, rule = d["gold"], d["llm"], d["rule"]
    n = len(gold)
    print(f"样本 {n} 条  (Qwen3-8B / v2 prompt)\n")

    strategies = {
        "纯规则": list(rule),
        "纯 LLM": list(llm),
        "规则为主 + LLM 改判盲区": [
            (l if r == "neu" else r) for r, l in zip(rule, llm)],
        "两者一致时采信，冲突时用规则": [
            (r if r == l else r) for r, l in zip(rule, llm)],
        "冲突时用 LLM": [(l if r != l else r) for r, l in zip(rule, llm)],
        "规则判中性且 LLM 判负面 → 负面": [
            (l if (r == "neu" and l == "neg") else r) for r, l in zip(rule, llm)],
        "规则判中性 → 用 LLM": [
            (l if r == "neu" else r) for r, l in zip(rule, llm)],
        "取负面并集（任一判负即负）": [
            "neg" if "neg" in (r, l) else (l if r == "neu" else r)
            for r, l in zip(rule, llm)],
        "两者都判负才算负，否则用 LLM": [
            ("neg" if (r == "neg" and l == "neg") else
             (l if l != "neg" else "neu")) for r, l in zip(rule, llm)],
    }

    print(f"{'策略':<34}{'准确率':>8}{'宏F1':>8}   neg召回")
    print("-" * 66)
    best = None
    for name, pred in strategies.items():
        acc, macro, per = scores(gold, pred)
        line = f"{name:<34}{acc:>8.1%}{macro:>8.3f}   {per['neg'][1]:>6.1%}"
        print(line)
        if best is None or macro > best[1]:
            best = (name, macro, acc)
    print("-" * 66)
    print(f"宏F1 最高: {best[0]}  (宏F1 {best[1]:.3f}, 准确率 {best[2]:.1%})")

    # 分歧分析：两者不同的地方，谁对？
    print("\n=== 分歧样本里谁更准 ===")
    both_wrong = rule_right = llm_right = 0
    for g, r, l in zip(gold, rule, llm):
        if r == l:
            continue
        if r == g:
            rule_right += 1
        elif l == g:
            llm_right += 1
        else:
            both_wrong += 1
    total = rule_right + llm_right + both_wrong
    print(f"  分歧 {total} 条：规则对 {rule_right}，LLM 对 {llm_right}，都错 {both_wrong}")
    if total:
        print(f"  规则胜率 {rule_right/total:.1%} / LLM 胜率 {llm_right/total:.1%}")

    # 按人工标签看分歧
    print("\n=== 分歧按人工标签拆 ===")
    by = collections.Counter((g, "规则对" if r == g else ("LLM对" if l == g else "都错"))
                             for g, r, l in zip(gold, rule, llm) if r != l)
    for lab in ("pos", "neg", "neu"):
        row = {k[1]: v for k, v in by.items() if k[0] == lab}
        print(f"  {lab}: {row}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
