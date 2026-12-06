"""把词典 JSON 渲染成便于人工审阅的 Markdown 文档。

用法::

    python tools/render_lexicon_review.py 输出.md 词典1.json 词典2.json ...
"""

from __future__ import annotations

import collections
import json
import pathlib
import sys

POS_ORDER = ["强烈喜爱", "夸奖赞美", "声援支持", "期待催更", "共情破防",
             "中性梗", "语气助词", "疑问求助", "中性闲聊"]
NEG_ORDER = ["阴阳怪气", "反讽褒奖", "群体标签", "人身攻击", "脏话",
             "游戏批评", "失望退坑", "否定敷衍"]


def load(paths):
    entries = []
    for p in paths:
        path = pathlib.Path(p)
        if not path.is_file():
            print(f"  ! 跳过不存在的文件: {p}")
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        for item in data:
            item["_source"] = path.name
            entries.append(item)
    return entries


def sort_key(entry):
    cat = entry.get("category", "")
    order = POS_ORDER + NEG_ORDER
    idx = order.index(cat) if cat in order else 99
    return (idx, -abs(float(entry.get("weight", 0))), entry.get("term", ""))


def render(entries, out_path):
    by_cat = collections.defaultdict(list)
    for e in entries:
        by_cat[e.get("category", "未分类")].append(e)

    lines = []
    lines.append("# 二游社区黑话情绪词库 · 审阅稿\n")
    lines.append(f"共 **{len(entries)}** 条词目，分为 **{len(by_cat)}** 类。")
    lines.append("`极性` 表示该词本身的褒贬（-1 贬 / 0 字面中性 / 1 褒）；"
                 "`强度` 是出现时的情绪强度；`反讽` 表示字面褒义或中性、实际用于嘲讽。\n")

    lines.append("## 目录\n")
    all_cats = sorted(by_cat, key=lambda c: (
        (POS_ORDER + NEG_ORDER).index(c) if c in POS_ORDER + NEG_ORDER else 99))
    for cat in all_cats:
        items = by_cat[cat]
        anchor = cat.replace(" ", "-")
        lines.append(f"- [{cat}](#{anchor})（{len(items)} 条）")
    lines.append("")

    for cat in all_cats:
        items = sorted(by_cat[cat], key=lambda e: (-abs(float(e.get("weight", 0))),
                                                   e.get("term", "")))
        lines.append(f"\n## {cat}\n")
        lines.append(f"共 {len(items)} 条。\n")
        lines.append("| 词条 | 常见变体 | 极性 | 强度 | 反讽 | 释义 | 使用注意 |")
        lines.append("|---|---|---|---|:--:|---|---|")
        for e in items:
            term = str(e.get("term", "")).replace("|", "\\|")
            variants = "、".join(e.get("variants") or []) or "—"
            variants = variants.replace("|", "\\|")
            meaning = str(e.get("meaning", "")).replace("|", "\\|")
            note = str(e.get("note", "")).replace("|", "\\|") or "—"
            irony = "✔" if e.get("irony") else ""
            pol = e.get("polarity", 0)
            pol_txt = {1: "+1", 0.5: "+0.5", 0: "0", -0.5: "-0.5", -1: "-1"}.get(pol, str(pol))
            lines.append(f"| **{term}** | {variants} | {pol_txt} | {e.get('weight', '')} "
                         f"| {irony} | {meaning} | {note} |")
        lines.append("")

    out = pathlib.Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"已写出: {out}  ({out.stat().st_size} 字节, {len(lines)} 行)")
    return out


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        return 1
    entries = load(sys.argv[2:])
    if not entries:
        print("没有可渲染的词条")
        return 1
    render(entries, sys.argv[1])
    return 0


if __name__ == "__main__":
    sys.exit(main())
