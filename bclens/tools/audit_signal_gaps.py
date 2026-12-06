"""体检：语料里还有哪些信号没被判定引擎用上。

目的不是再调一次阈值，而是找**结构性缺口**——那些「数据里有、但引擎视而不见」
的信息。每一项都量化，再谈值不值得做。
"""
from __future__ import annotations

import collections
import glob
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

EMOTE_RE = re.compile(r"\[[^\[\]]{1,14}\]")          # B站表情，如 [doge]
URL_RE = re.compile(r"https?://\S+|b23\.tv/\S+")
AT_RE = re.compile(r"@[\w\-\u4e00-\u9fff]{1,24}")
PUNCT_RE = re.compile(r"[\s\W_]+", re.UNICODE)


def load(path: pathlib.Path):
    from bclens.models import Comment
    out = []
    for line in path.open(encoding="utf-8"):
        line = line.strip()
        if line:
            try:
                out.append(Comment.from_dict(json.loads(line)))
            except Exception:
                pass
    return out


def report(name: str, rows) -> None:
    n = len(rows)
    if not n:
        return
    lens = [len((c.content or "").strip()) for c in rows]
    lens_sorted = sorted(lens)
    med = lens_sorted[n // 2]
    short = sum(1 for L in lens if L <= 5)
    very_short = sum(1 for L in lens if L <= 2)
    with_emote = sum(1 for c in rows if EMOTE_RE.search(c.content or ""))
    pure_emote = sum(1 for c in rows
                     if (c.content or "").strip()
                     and not PUNCT_RE.sub("", EMOTE_RE.sub("", c.content or "")))
    replies = sum(1 for c in rows if c.parent)
    roots = n - replies
    dup = n - len({(c.content or "").strip() for c in rows})
    with_at = sum(1 for c in rows if AT_RE.search(c.content or ""))
    with_url = sum(1 for c in rows if URL_RE.search(c.content or ""))

    print(f"\n=== {name}（{n} 条）===")
    print(f"  长度：中位 {med} 字，≤5 字 {short / n:.1%}，≤2 字 {very_short / n:.1%}")
    print(f"  含表情 {with_emote / n:.1%}｜纯表情 {pure_emote / n:.1%}"
          f"｜含@ {with_at / n:.1%}｜含链接 {with_url / n:.1%}")
    print(f"  一级 {roots / n:.1%} / 楼中楼 {replies / n:.1%}"
          f"｜内容完全重复 {dup / n:.1%}")


def main() -> int:
    files = [("二游标注集（9371）", ROOT / "_all_labeled.jsonl")]
    for p in sorted(glob.glob(str(ROOT / "data" / "hot_*.jsonl"))):
        files.append((pathlib.Path(p).name.replace("hot_", "").replace(".jsonl", ""),
                      pathlib.Path(p)))
    for name, path in files:
        if path.is_file():
            report(name, load(path))

    # 零命中样本长什么样——这是判定引擎最大的盲区
    print("\n\n=== 零命中样本的特征（9371 条语料）===")
    from bclens.analysis.pipeline import default_engine
    eng = default_engine()
    rows = load(ROOT / "_all_labeled.jsonl")[:3000]
    blind, hit = [], []
    for c in rows:
        t = (c.content or "").strip()
        if not t:
            continue
        r = eng.analyze(t)
        (blind if not r.hits else hit).append(t)
    for label, group in (("零命中", blind), ("有命中", hit)):
        if not group:
            continue
        ls = sorted(len(t) for t in group)
        med = ls[len(ls) // 2]
        emote = sum(1 for t in group if EMOTE_RE.search(t))
        print(f"  {label}: {len(group)} 条（{len(group)/len(blind+hit):.1%}）"
              f"  中位长度 {med} 字  含表情 {emote/len(group):.1%}")
    if blind:
        print("\n  零命中样本（前 12 条，按长度升序）：")
        for t in sorted(blind, key=len)[:12]:
            print(f"    [{len(t):>2}字] {t[:52]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
