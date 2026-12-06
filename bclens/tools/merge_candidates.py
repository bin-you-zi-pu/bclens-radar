"""把新词发现挖出的高价值候选并入专名表。

这是「挖掘 → 人工筛选 → 回填词典」闭环的最后一步：
``mine`` 命令产出候选，人工确认后写回 entities.json，
之后分词与角色统计就能正确识别它们。
"""
from __future__ import annotations

import json
import pathlib
import sys

sys.stdout.reconfigure(encoding="utf-8")

DATA = pathlib.Path(__file__).resolve().parent.parent / "bclens" / "nlp" / "data"
PATH = DATA / "entities.json"

# 本轮从《崩坏：星穹铁道》动画短片语料中挖出并人工确认的补充词
NEW_CHARACTERS = [
    ("遐蝶", "崩坏：星穹铁道", ["瑕蝶", "霞蝶"], "记忆命途角色（社区常见同音误写：瑕蝶/霞蝶）"),
    ("万敌", "崩坏：星穹铁道", [], "毁灭命途角色"),
    ("缇宝", "崩坏：星穹铁道", [], "同谐命途角色"),
    ("星核精", "崩坏：星穹铁道", [], "社区对星核相关角色的戏称"),
    ("开拓者", "崩坏：星穹铁道", ["主角"], "玩家角色"),
]
NEW_GAMES = [
    ("翁法罗斯", None, ["翁法"], "《崩坏：星穹铁道》3.x 版本星球"),
]
NEW_COMMUNITY = [
    ("黄金裔", "设定"),
    ("翁法罗斯", "设定"),
    ("命途", "设定"),
    ("令使", "设定"),
    ("星核", "设定"),
    ("丰饶", "设定"),
    ("飞碟社", "制作方"),
    ("ufotable", "制作方"),
]


def main() -> int:
    data = json.loads(PATH.read_text(encoding="utf-8"))
    before = {k: len(v) for k, v in data.items() if isinstance(v, list)}

    chars = {c["name"] for c in data["characters"]}
    for name, game, aliases, note in NEW_CHARACTERS:
        if name in chars:
            continue
        data["characters"].append({
            "name": name, "game": game, "aliases": aliases, "note": note})
        chars.add(name)

    terms = {t["term"] for t in data.get("community_terms", [])}
    for term, kind in NEW_COMMUNITY:
        if term in terms:
            continue
        data.setdefault("community_terms", []).append({"term": term, "kind": kind})
        terms.add(term)

    PATH.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")),
                    encoding="utf-8")

    check = json.loads(PATH.read_text(encoding="utf-8"))
    after = {k: len(v) for k, v in check.items() if isinstance(v, list)}
    print("entities.json 已更新：")
    for key in sorted(set(before) | set(after)):
        b, a = before.get(key, 0), after.get(key, 0)
        print("  %-16s %3d -> %3d  (%+d)" % (key, b, a, a - b))
    print("\n文件大小: %d 字节" % PATH.stat().st_size)
    return 0


if __name__ == "__main__":
    sys.exit(main())
