"""审计用：直接剖析产品真实入口 analyze_comments。"""
from __future__ import annotations

import cProfile
import io
import json
import pathlib
import pstats
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bclens.models import Comment                          # noqa: E402
from bclens.analysis.pipeline import analyze_comments      # noqa: E402

n = int(sys.argv[1]) if len(sys.argv) > 1 else 5000
comments = []
with (ROOT / "_all_labeled.jsonl").open(encoding="utf-8") as fh:
    for line in fh:
        if line.strip():
            comments.append(Comment.from_dict(json.loads(line)))
comments = comments[:n]
print(f"语料 {len(comments)} 条")

pr = cProfile.Profile()
t = time.perf_counter()
pr.enable()
res = analyze_comments(comments, meta={"title": "审计语料"})
pr.disable()
dt = time.perf_counter() - t
print(f"analyze_comments 总耗时: {dt*1000:.0f} ms")
print(f"结果: 话题 {len(res.topics)} 簇 / 被讨论对象 {len(res.discovered)} 个 / "
      f"节奏 {res.rhythm.get('index', 0):.2f}")

buf = io.StringIO()
st = pstats.Stats(pr, stream=buf)
st.sort_stats("cumulative").print_stats(30)
print("\n=== cumulative top 30 ===")
print(buf.getvalue())
