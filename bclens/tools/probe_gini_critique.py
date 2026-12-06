# -*- coding: utf-8 -*-
"""检验：用基尼系数衡量「对抗评论的时间集中度」是否合理。

基尼系数原本衡量**收入不平等**（总量守恒、个体可加、无顺序）。
把它挪到「时间桶上的评论数」会踩三个坑，这个脚本把坑演示出来。
"""
from __future__ import annotations

import math
import sys

sys.stdout.reconfigure(encoding="utf-8")


def gini(values):
    """标准基尼系数（升序、秩差公式）。"""
    v = sorted(x for x in values)
    if not v or sum(v) == 0:
        return 0.0
    n = len(v)
    s = sum(v)
    return (2 * sum((i + 1) * x for i, x in enumerate(v)) - (n + 1) * s) / (n * s)


def top_share(values, k=3):
    """Top-k 桶占总量比例——直接回答「集中在少数几段吗」。"""
    s = sum(values)
    if not s:
        return 0.0
    return sum(sorted(values, reverse=True)[:k]) / s


def peak_ratio(values):
    """峰值桶 ÷ 均值——「最强的那个时段是平时的几倍」。"""
    if not values:
        return 0.0
    mean = sum(values) / len(values)
    return (max(values) / mean) if mean else 0.0


print("=" * 78)
print("坑 1：基尼对『零值桶』极度敏感——评论是稀疏计数，不是收入")
print("=" * 78)
# 每个场景都是 68 条对抗评论，分布在 345 个小时桶里
cases = {
    "A 集中在 1 小时":      [68] + [0] * 344,
    "B 集中在 5 小时":      [14] * 5 + [0] * 340,
    "C 集中在 20 小时":     [3, 4, 3, 4, 4, 3, 4, 4, 3, 4, 3, 4, 4, 3, 4, 3, 4, 3, 4, 4] + [0] * 325,
    "D 散布在 68 小时":     [1] * 68 + [0] * 277,
}
print(f"{'场景':<20}{'基尼':>7}{'Top3占比':>10}{'峰值倍数':>10}  说明")
print("-" * 78)
for name, v in cases.items():
    print(f"{name:<20}{gini(v):>7.2f}{top_share(v):>10.1%}{peak_ratio(v):>10.0f}"
          f"  {'← 真实差异巨大' if name in ('A 集中在 1 小时', 'D 散布在 68 小时') else ''}")
print("\n读这张表：A 与 D 的实际聚集程度天差地别（1 小时 vs 68 小时），")
print("但基尼只从 0.99 降到 0.80 —— 因为 277~344 个空桶把分母撑大了。")
print("→ **零值主导的稀疏计数上，基尼被压缩在一个很窄的高位区间，区分度差**。")

print("\n" + "=" * 78)
print("坑 2：基尼对数值排序，**完全丢弃时间顺序**")
print("=" * 78)
# 同样是 [3,0,0,3,0,0,3] 这种数值分布，但时间位置不同
burst = [12, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]          # 一次爆发
spread = [1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0]          # 持续摩擦
print(f"  一次爆发  值分布 {burst}")
print(f"  持续摩擦  值分布 {spread}")
print(f"  基尼：爆发 {gini(burst):.3f} / 摩擦 {gini(spread):.3f}")
print("  → 数值不同所以还能分开；但若把爆发改成 [3,0,0,0,3,0,0,0,3,0,0,0]，")
alt = [3, 0, 0, 0, 3, 0, 0, 0, 3, 0, 0, 0]
print(f"     基尼 {gini(alt):.3f} 与 [12,0,...] 的 {gini(burst):.3f} 差别不大，")
print("     然而一个是「三次小摩擦」、一个是「一次大爆发」——**语义完全不同**。")
print("  根因：基尼只看『值有多不均』，不看『这些值在时间上是否相邻』。")
print("  而『节奏』的本质恰恰是**时间上的相邻爆发**。")

print("\n" + "=" * 78)
print("坑 3：基尼没有零假设，无法判断『这算不算异常』")
print("=" * 78)
print("  收入不平等有明确参照（税前/税后、国别比较）。")
print("  但『对抗评论在某小时有 13 条』算多吗？取决于该小时总评论数。")
print("  基尼答不了这个问题——它不给显著性。")
print("  正确做法：把对抗评论看作**从总评论中抽出的子集**，")
print("  检验『该小时的对抗占比是否显著高于整体基线』（比例检验 / 泊松）。")

print("\n" + "=" * 78)
print("结论")
print("=" * 78)
print("基尼用在这里**不算完全错误，但它不是好指标**：")
print("  · 零值多 → 数值被压缩、区分度差；")
print("  · 无顺序 → 与『节奏=时间相邻爆发』的定义错位；")
print("  · 无显著性 → 只是描述，不能回答『这算被带节奏吗』。")
print("\n更该用的三个（我代码里其实已经有前两个）：")
print("  1. 峰值倍数：最热时段 ÷ 平均时段（peak_lift，已实现）")
print("  2. 超额离散：方差/均值（over-dispersion，已实现）")
print("  3. 比例检验：该时段对抗占比 vs 整体基线（这才是『显著性』）")
