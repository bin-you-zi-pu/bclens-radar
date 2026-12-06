"""语料自适应极性：让词的极性由**当前语料**推断，而不是永远相信固定词典。

为什么需要它
============
固定词典表达不了「同一个词在不同语料里极性相反」这件事：

* 《新大头儿子》影评视频里，「儿子」是**片名的一部分**（话题词），
  但词典按玩梗爱称标了 ``+1`` 且带 irony 标记，于是在负面语境里被翻转成
  **-1.05**，17 条评论被系统性扣分。
* 二游视频里，「儿子」确实可能是称呼乃至贬称。

人工加例外只能覆盖已经见过的词——换个片名（《喜羊羊》《熊出没》）又会重演。
所以要有一套**无监督、随语料自适应**的机制，它同时对没见过的领域有效。

判据：情绪一致性，不是「周围有多负面」
====================================
朴素做法是「看这个词周围评论的情绪」，但它会失效：那部电影的视频整体在骂，
「儿子」确实总出现在负面评论里，朴素共现将得出「儿子 = 负面」，错得更远。

真正的判据是**情绪一致性**：

* **情感词**（「垃圾」「喜欢」）几乎只出现在同一极性的评论里 → 一致性高；
* **话题词**（「儿子」「电影」「联动」）在正负评论里**均匀分布** → 一致性低。

于是对每个词::

    mean[w]     = 含 w 的那些评论的情绪均值（用第一遍判定的归一化分）
    spread[w]   = 这些评论的情绪标准差
    consistency = |mean| / (|mean| + spread)
    induced[w]  = mean × consistency        ← 情绪不一致就自动被拉向 0

一个必须避开的坑：**不要用留一法**
--------------------------------
直觉上应该「把目标词自己的贡献扣掉再算评论情绪」，避免自证。但对短评论
这是致命的：B 站评论常常只有**一个**情感词（「这整个剧本就是垃圾」），
扣掉它之后评论情绪恰好是 0，于是「垃圾」被判成「在本语料里没有情感倾向」
并被压平——实测「垃圾」-0.85 → 0.00、「喜欢」+0.70 → 0.00、
「开心」「完美」「推荐」全部被抹掉，引擎能力被大幅削弱。

所以这里**直接用整条评论的情绪分**（第一遍判定结果）。情感词会因此自我强化，
话题词则因为正负评论混杂而互相抵消——这正是我们想要的区分。

最后与词典先验按 ``prior_weight`` 融合；若语料学习值本身接近 0
（说明该词在本语料里根本不承载情绪），则不再让先验把它拉回去。
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from typing import Any, Dict, List, Sequence

__all__ = ["induce_polarity", "MIN_DOCS"]

# 语料小于这个条数就不做自适应：样本太少时统计量不可靠，
# 宁可退回词典先验（例如几十条的抽样测试）。
MIN_DOCS = 60

_EPS = 1e-6
_MIN_LEN = 2          # 只考虑长度 ≥ 2 的词，单字词噪声大
_MIN_DF_OUT = 3       # 输出覆盖的最低文档频：只出现 2 次的词不足以推翻词典
_FLAT_LEARNED = 0.12  # 语料学习值低于此值 → 该词在本语料里不承载情绪
_LOW_CONSISTENCY = 0.35   # 一致性低于此值视为「话题词」，继续压向 0


def _doc_tokens(analyzed: Sequence[Any]) -> List[List[str]]:
    """每条评论 → 去重词表。

    **返回值与 ``analyzed`` 等长**（没有词的评论为空列表），
    这样下标才能和第一遍判定的情绪分一一对应。
    """
    docs: List[List[str]] = []
    for a in analyzed:
        toks = getattr(a, "tokens", None) or []
        docs.append(sorted({t for t in toks
                            if len(t) >= _MIN_LEN and not t.isdigit()}))
    return docs


def induce_polarity(analyzed: Sequence[Any], lexicon: Any, *,
                    min_df: int = 2,
                    prior_weight: float = 0.45, min_delta: float = 0.25,
                    max_entries: int = 300) -> List[Dict[str, Any]]:
    """从语料诱导词极性，返回**应当覆盖**的词条列表（override 语义）。

    Parameters
    ----------
    analyzed:
        第一遍判定后的 ``AnalyzedComment`` 列表（需要 ``tokens`` 与
        ``sentiment.normalized``）。
    lexicon:
        当前词典，用于取每个词的**先验极性**。先验越可靠，结果越稳。
    min_df:
        参与诱导的最低文档频。默认 2——**单个视频通常只有一两百条评论且
        用词分散**，门槛设高了整套机制根本不会触发（实测 213 条语料里
        df≥4 的词只有 4 个）。低文档频的噪声由「情绪一致性」与输出门槛兜住。
    prior_weight:
        词典先验的融合权重。调大更保守（更像原词典），调小更信语料。
    min_delta:
        只有与先验差异超过它的词才会被输出，避免无谓覆盖大量词条。
    max_entries:
        最多返回多少条，按「与先验的偏离幅度」降序取。

    Returns
    -------
    list of dict，格式与 ``slang_override.json`` 一致，可直接
    ``lexicon.add(lexicon.entry_from_dict(d), replace=True)``。
    语料不足或无需修正时返回空列表。
    """
    docs = _doc_tokens(analyzed)
    if len(docs) < MIN_DOCS:
        return []

    # 文档情绪：第一遍判定的归一化分（[-1, 1]）
    doc_score = [float(getattr(getattr(a, "sentiment", None), "normalized", 0.0))
                 for a in analyzed]

    postings: Dict[str, List[int]] = defaultdict(list)
    for i, d in enumerate(docs):
        for w in d:
            postings[w].append(i)

    words = [w for w, idxs in postings.items() if len(idxs) >= min_df]
    if len(words) < 5:
        return []

    index = getattr(lexicon, "_index", {}) or {}
    prior: Dict[str, float] = {}
    for w in words:
        entry = index.get(w)
        if entry is not None and not getattr(entry, "is_entity", False):
            prior[w] = max(-1.0, min(1.0, float(entry.polarity) * float(entry.weight)))
        else:
            prior[w] = 0.0        # 词典未收录 → 完全由语料学

    learned: Dict[str, float] = {}
    consistency: Dict[str, float] = {}
    for w in words:
        vals = [doc_score[i] for i in postings[w]]
        mean = sum(vals) / len(vals)
        var = sum((v - mean) ** 2 for v in vals) / len(vals)
        spread = math.sqrt(var)
        cons = abs(mean) / (abs(mean) + spread + _EPS)
        consistency[w] = cons
        learned[w] = mean * cons

    out: List[Dict[str, Any]] = []
    for w in words:
        count = len(postings[w])
        if count < _MIN_DF_OUT:
            continue                      # 出现次数太少，不足以推翻词典
        cons = consistency[w]
        lv = learned[w]
        entry = index.get(w)
        irony = bool(getattr(entry, "irony", False)) if entry is not None else False

        # ---- 保护「稳定」的词典情感词 ----
        # 「喜欢」「开心」「垃圾」这类词的极性明确、不依赖语境，但在**褒贬并存**
        # 的评论里会被稀释成接近 0（「我喜欢这角色但剧情太烂」）。若据此覆盖，
        # 等于把引擎的情感词能力抹掉——实测「喜欢」+0.70→0.05、「垃圾」-0.85→0.00，
        # 整体情绪分布塌向中性。
        #
        # 自适应的目标应当只是**语境依赖**的词：irony 词（字面褒义、实际多用于
        # 嘲讽，如「儿子」「太强了」）与词典未收录的新词。它们才真正需要
        # 「换个语料就换个极性」的能力。除非语料给出方向相反的强证据，否则不动。
        if abs(prior[w]) >= 0.3 and not irony:
            strong_opposite = (cons >= 0.5 and lv * prior[w] < 0 and abs(lv) >= 0.5)
            if not strong_opposite:
                continue

        if count >= 5 and abs(lv) < _FLAT_LEARNED:
            # 语料证据表明它在本语料里**不承载情绪**（典型的话题词：片名、
            # 人名、作品名）。此时不再让词典先验把它拉回去，否则「儿子」
            # 仍会带着 +0.3 的正面分参与判定。实测把 +0.32 压到 ~0。
            final = lv * 0.5
        else:
            final = (1.0 - prior_weight) * lv + prior_weight * prior[w]
            if cons < _LOW_CONSISTENCY:
                # 一致性很低 → 更像话题词 → 继续压向 0
                final *= cons / _LOW_CONSISTENCY
        if abs(final - prior[w]) < min_delta:
            continue
        out.append({
            "term": w,
            "variants": [],
            "category": "语料自适应",
            "polarity": 1 if final > 1e-3 else (-1 if final < -1e-3 else 0),
            "weight": round(min(1.0, abs(final)), 3),
            "meaning": f"由当前语料诱导（一致性 {cons:.2f}）",
            "irony": False,
            "note": (f"语料自适应：原词典 {prior[w]:+.2f} → 语料 {final:+.2f}"
                     f"（一致性 {cons:.2f}，出现于 {count} 条评论）。"
                     f"一致性低说明它是话题词而非情感词，故拉向中性。"),
        })

    # 按「与词典先验的偏离幅度」降序：改动最大的词优先保留
    def _signed(d: Dict[str, Any]) -> float:
        w = float(d["weight"])
        return w if d["polarity"] >= 0 else -w

    out.sort(key=lambda d: -abs(_signed(d) - prior.get(d["term"], 0.0)))
    return out[:max_entries]
