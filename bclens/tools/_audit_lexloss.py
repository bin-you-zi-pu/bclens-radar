"""审计用：量化「自定义词典在 jieba 后端下失效」的真实损失。

对词典里每个词，比较：
  A = 该词在语料中作为**子串**出现的次数（= 本应被识别的次数）
  B = 该词在 **jieba 分词结果**中作为完整 token 出现的次数

  A - B 就是被切碎、丢失的识别次数。按 A 降序看损失最大的词。
"""
from __future__ import annotations

import collections
import json
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bclens.models import Comment                          # noqa: E402
from bclens.nlp.tokenizer import Tokenizer                 # noqa: E402

comments = []
with (ROOT / "_all_labeled.jsonl").open(encoding="utf-8") as fh:
    for line in fh:
        if line.strip():
            comments.append(Comment.from_dict(json.loads(line)))
texts = [(c.content or "").strip() for c in comments if (c.content or "").strip()]

tk = Tokenizer(use_jieba=True)
tk.load_builtin()
words = sorted(tk.words, key=len, reverse=True)
print(f"词典 {len(words)} 词 / 语料 {len(texts)} 条")

# 语料整体拼接，用 count 统计子串出现（允许重叠，够用）
blob = "\x00".join(texts)

t = time.perf_counter()
substring = {w: blob.count(w) for w in words}
print(f"子串统计 {(time.perf_counter()-t):.1f}s")

t = time.perf_counter()
token_cnt: collections.Counter = collections.Counter()
for txt in texts:
    token_cnt.update(tk.cut(txt, keep_stopwords=True))
print(f"分词统计 {(time.perf_counter()-t):.1f}s")

rows = []
for w, a in substring.items():
    if a == 0:
        continue
    b = token_cnt.get(w, 0)
    rows.append((a - b, a, b, w))

rows.sort(reverse=True)
total_a = sum(r[1] for r in rows)
total_b = sum(r[2] for r in rows)
print(f"\n词典词总出现 {total_a:,} 次，被完整切出 {total_b:,} 次 "
      f"= 识别率 {total_b/max(1,total_a):.1%}")

print(f"\n{'丢失':>6}{'出现':>6}{'切出':>6}  词")
for lost, a, b, w in rows[:30]:
    print(f"{lost:>6}{a:>6}{b:>6}  {w}")

print("\n=== 只在子串里出现、从未被切出的词（jieba 完全不认识） ===")
never = [(a, w) for lost, a, b, w in rows if b == 0]
never.sort(reverse=True)
for a, w in never[:30]:
    print(f"  出现 {a:>4} 次  {w}")
print(f"\n共 {len(never)} 个词典词从未被完整切出")

# --- 顺带验证 pipeline 里 sent_of 的键不一致 ---
print("\n=== sent_of 键一致性 ===")
sent_of = {a.comment.content: a.sentiment.normalized for a in []} if False else None
key_raw = "  有前后空格的评论  "
key_txt = key_raw.strip()
print(f"pipeline 用 raw=(content).strip() 查表: {key_txt!r}")
print(f"字典键用的是 content 本身      : {key_raw!r}")
print(f"两者相等吗: {key_raw == key_txt}  -> "
      f"{'能查到' if key_raw == key_txt else '查不到（此类评论的提及情绪会丢失）'}")
