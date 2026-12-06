"""分析热门视频上的两路对比结果：分布、一致率、按盲区分组。"""
from __future__ import annotations

import collections
import json
import pathlib

p = pathlib.Path(__file__).resolve().parent / "_hot_compare.json"
d = json.loads(p.read_text(encoding="utf-8"))
texts, rule, llm, blind, likes = (d["texts"], d["rule"], d["llm"],
                                  d["blind"], d["likes"])
n = len(texts)
print(f"语料 {d['corpus']}  共 {n} 条  模型 {d['model']}\n")


def dist(xs):
    c = collections.Counter(xs)
    return {k: c.get(k, 0) for k in ("pos", "neg", "neu")}


dr, dl = dist(rule), dist(llm)
print("=== 判定分布 ===")
print(f"{'':<8}{'pos':>10}{'neg':>10}{'neu':>10}")
for name, dd in (("规则", dr), ("LLM", dl)):
    print(f"{name:<8}" + "".join(f"{dd[k]:>7} {dd[k]/n:>4.0%}" for k in ("pos", "neg", "neu")))

agree = sum(1 for a, b in zip(rule, llm) if a == b) / n
print(f"\n一致率: {agree:.1%}")

cm = collections.Counter(zip(rule, llm))
print("\n=== 交叉表（行=规则，列=LLM）===")
print(f"{'':<8}{'pos':>8}{'neg':>8}{'neu':>8}")
for r in ("pos", "neg", "neu"):
    print(f"{r:<8}" + "".join(f"{cm.get((r,l),0):>8}" for l in ("pos", "neg", "neu")))

# 按是否零命中拆开看
print("\n=== 规则零命中 vs 有命中 ===")
for label, mask in (("零命中（规则盲区）", True), ("有词典命中", False)):
    idx = [i for i in range(n) if blind[i] == mask]
    if not idx:
        continue
    a = sum(1 for i in idx if rule[i] == llm[i]) / len(idx)
    rl = dist([rule[i] for i in idx])
    ll = dist([llm[i] for i in idx])
    print(f"\n{label}：{len(idx)} 条（{len(idx)/n:.1%}）  一致率 {a:.1%}")
    print(f"  规则: pos {rl['pos']:>4} neg {rl['neg']:>4} neu {rl['neu']:>4}")
    print(f"  LLM : pos {ll['pos']:>4} neg {ll['neg']:>4} neu {ll['neu']:>4}")
    print(f"  LLM 在盲区里「捞出了」负面 {sum(1 for i in idx if rule[i]=='neu' and llm[i]=='neg')} 条、"
          f"正面 {sum(1 for i in idx if rule[i]=='neu' and llm[i]=='pos')} 条")

# 分歧方向统计
print("\n=== 分歧方向 ===")
for (r, l), cnt in cm.most_common():
    if r != l:
        print(f"  规则 {r:<4} → LLM {l:<4}  {cnt:>4} 条")
