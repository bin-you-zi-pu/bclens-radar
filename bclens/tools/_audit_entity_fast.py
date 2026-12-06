"""审计用：实体抽取能否绕开 jieba.posseg 的纯 Python Viterbi。

对比三条路径的**速度**与**最终 top-20 被讨论对象**：
  P. 现状：jieba.posseg.cut（HMM + 词性）
  L. 快路：jieba.lcut 分词 + 查 posseg 词性表（OOV 记未知）
  S. 采样：仍用 posseg 但只跑前 N 条

判据是最终产物（top-20 名单及次序），不是中间指标。
"""
from __future__ import annotations

import json
import pathlib
import sys
import time
from typing import List, Tuple

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import jieba                                             # noqa: E402
import jieba.posseg as pseg                              # noqa: E402
from jieba.posseg import dt as pseg_dt                   # noqa: E402

from bclens.models import Comment                        # noqa: E402
from bclens.nlp.tokenizer import build_default_tokenizer  # noqa: E402
from bclens.nlp.lexicon import load_default_lexicon      # noqa: E402
from bclens.nlp.sentiment import SentimentEngine         # noqa: E402
from bclens.analysis import entities as E                # noqa: E402
from bclens.analysis.newword import known_terms_of       # noqa: E402

comments = []
with (ROOT / "_all_labeled.jsonl").open(encoding="utf-8") as fh:
    for line in fh:
        if line.strip():
            comments.append(Comment.from_dict(json.loads(line)))
texts = [(c.content or "").strip() for c in comments if (c.content or "").strip()]
print(f"语料 {len(texts)} 条")

tk = build_default_tokenizer()
lex = load_default_lexicon(include_general=True)
analyzed = SentimentEngine(lexicon=lex, tokenizer=tk).analyze_comments(
    comments, with_tokens=True)
sent_of = {a.comment.content: a.sentiment.normalized for a in analyzed}
known = known_terms_of(lex)
sent_terms = {e.term for e in lex.entries if abs(getattr(e, "polarity", 0) or 0) > 0}

TAG_TAB = pseg_dt.word_tag_tab


def tokens_posseg(text: str) -> List[Tuple[str, str]]:
    return [(w, f) for w, f in pseg.cut(text)
            if f in E.NOUN_POS and 2 <= len(w) <= E.MAX_LEN]


def tokens_fast(text: str) -> List[Tuple[str, str]]:
    """lcut + 词性表查询。已登录词拿到真实词性，OOV 记 'x'。"""
    out = []
    for w in jieba.lcut(text):
        if not (2 <= len(w) <= E.MAX_LEN):
            continue
        flag = TAG_TAB.get(w)
        if flag is None:
            # OOV：未登录词无法从表里查词性。评论区 OOV 多为专名/新词，
            # 按「可能是名词」保留，由后续的邻接/评价语境判据筛掉。
            flag = "x"
        if flag in E.NOUN_POS or flag == "x":
            out.append((w, flag))
    return out


def run(label: str, fn) -> Tuple[float, List[str]]:
    orig = E._noun_tokens
    E._noun_tokens = fn                       # 猴补丁，复用全部下游逻辑
    try:
        t = time.perf_counter()
        picked = E.extract_entities(
            texts, known=known, sentiment_terms=sent_terms,
            sentiment_of=sent_of, top_k=20)
        dt = time.perf_counter() - t
    finally:
        E._noun_tokens = orig
    names = [e.name for e in picked]
    print(f"{label:34s} {dt*1000:7.0f} ms  {names[:12]}")
    return dt, names


dt_p, names_p = run("P 现状 posseg.cut", tokens_posseg)
dt_l, names_l = run("L 快路 lcut+词性表", tokens_fast)

print(f"\n速度比: {dt_p/max(dt_l,1e-9):.0f}x")
print(f"top-20 完全一致: {names_p == names_l}")
print(f"top-10 集合重合: {len(set(names_p[:10]) & set(names_l[:10]))}/10")
print(f"P: {names_p}")
print(f"L: {names_l}")

# --- 采样路径 ---
print("\n--- 采样（仍用 posseg）---")
for n in (2000, 4000):
    sub_texts = texts[:n]
    sub_sent = {a.comment.content: a.sentiment.normalized for a in analyzed[:n]}
    t = time.perf_counter()
    picked = E.extract_entities(sub_texts, known=known, sentiment_terms=sent_terms,
                                sentiment_of=sub_sent, top_k=20)
    dt = time.perf_counter() - t
    names = [e.name for e in picked]
    print(f"前 {n:>5} 条: {dt*1000:7.0f} ms | top-10 重合 "
          f"{len(set(names[:10]) & set(names_p[:10]))}/10 | {names[:8]}")
