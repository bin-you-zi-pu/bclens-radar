"""把判中性的评论按「是否含第一人称」分组抽样，生成人工核对表。

用途：主观性判定（描述 vs 评价）到底值不值得做，不该靠猜。
把两组各抽 30 条高赞样本摆出来，人工看一眼就知道：
  · 如果「无第一人称」那组确实大多该判中性 → 现状没问题，不用做
  · 如果那组里明显有该判正/负的 → 说明缺的是主观性判定，值得投入

输出: data/中性抽样核对表.md
"""
from __future__ import annotations

import pathlib
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bclens.analysis.pipeline import default_engine
from bclens.store.corpus import load_corpus

SELF_RE = re.compile(r"我|自己|本人|咱")
PER_GROUP = 30

engine = default_engine()
comments = load_corpus("data/BV16io9YTEqH.jsonl")

with_self, without_self = [], []
for c in comments:
    r = engine.analyze(c.content)
    if r.label != "neu":
        continue
    text = c.content.strip()
    if len(text) < 8:
        continue
    item = (c.like, text, r, c.uname)
    (with_self if SELF_RE.search(text) else without_self).append(item)

for group in (with_self, without_self):
    group.sort(key=lambda x: -x[0])

lines = [
    "# 中性判定人工核对表",
    "",
    "目的：确认「判中性」的评论里，哪些其实该判正面或负面。",
    "",
    "**怎么用**：在「你的判断」一列填 `正` / `负` / `中`（或者直接说哪几行错了）。",
    "你的标注会变成回归测试。",
    "",
]

for title, group, note in (
    ("A 组：含第一人称", with_self, "评论者在说自己 —— 主观表达，本该更容易判出方向"),
    ("B 组：不含第一人称", without_self, "可能是剧情复述/客观讨论 —— 判中性也许是正确的"),
):
    lines += [f"## {title}（共 {len(group)} 条，抽 {min(PER_GROUP, len(group))} 条高赞）",
              "", f"> {note}", "",
              "| # | 赞 | 评论 | 系统判定 | 命中词 | 你的判断 |",
              "|---:|---:|---|---|---|---|"]
    for i, (like, text, r, uname) in enumerate(group[:PER_GROUP], 1):
        shown = text[:74].replace("|", "／").replace("\n", " ")
        hits = "、".join(h.term for h in
                        sorted(r.hits, key=lambda x: -abs(x.contribution))[:4]) or "—"
        lines.append(f"| {i} | {like} | {shown} | 中性 {r.normalized:+.2f} "
                     f"强度{r.intensity:.2f} | {hits} | |")
    lines.append("")

out = _ROOT / "data" / "中性抽样核对表.md"
out.write_text("\n".join(lines), encoding="utf-8")
print(f"已生成: {out}")
print(f"A 组（含第一人称）{len(with_self)} 条，B 组（不含）{len(without_self)} 条")
