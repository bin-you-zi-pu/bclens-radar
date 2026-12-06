# -*- coding: utf-8 -*-
"""被讨论对象抽取（零领域词表）。

为什么不用领域实体表
--------------------
早期做法是内置一张实体表（二游角色 577 条）。实测在美食、社会热点视频上
它会把「八重神子」「哥伦比娅」这类角色**张冠李戴**进报告——因为它只能认识
预设的那一个领域。而按领域挂载（``domains/film.json`` 之类）也不成立：
必须先猜到有哪些领域、每个领域有哪些实体才能挂上去，属于**刻舟求剑**。

本模块改从语料自身抽"被讨论对象"，判据全部是通用信号：

1. **词性过滤**：只保留名词性词（n/nr/ns/nt/nz/nw/vn），动词与语气词出局；
2. **词边界多样性**：真专名的左右邻接词多样（「远光84」左可接玩/骂/改，
   右可接的/又/在），切错的片段邻接单一；
3. **评价语境占比**：被讨论对象是评论攻击/赞美的目标，其所在句子含情感词
   的比例更高；泛化词（系统/申请/时候）不具备这一特征；
4. **通用泛化词黑名单**：跨领域通用的抽象名词（时候/感觉/问题…），
   数量有限且与领域无关；
5. **抽不出来就留空**，绝不硬塞——这是它比领域词表可靠的地方。

依赖 jieba 的词性标注；未安装时退化为 2~4 字滑窗（质量下降但不报错）。
"""

from __future__ import annotations

import collections
import html
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Sequence, Set, Tuple

#: 允许的词性（名词性）
NOUN_POS: Tuple[str, ...] = ("n", "nr", "ns", "nt", "nz", "nw", "vn", "j", "l")

#: 跨领域通用的泛化词/功能词（**不含任何领域名**，所以不是"刻舟求剑"）
GENERIC_WORDS: Set[str] = set("""
时候 感觉 问题 东西 事情 地方 方式 情况 样子 结果 原因 意思 内容 部分 方面
视频 评论 弹幕 楼主 楼上 楼下 前排 沙发 观众 网友 大家 别人 自己 我们 你们
他们 这个 那个 什么 怎么 这样 那样 就是 不是 可以 没有 应该 可能 但是 因为
现在 已经 还是 真的 确实 一般 差不多 有点 一点 一直 直接 反正 其实 本来
""".split())

MIN_FREQ = 4
MIN_NEIGHBOR = 5
MIN_EVAL_RATIO = 0.30
MAX_LEN = 12


@dataclass
class Entity:
    """一个被讨论对象。"""

    name: str
    count: int
    neighbor: int = 0            # 左右邻接词种类数（多样性）
    eval_ratio: float = 0.0      # 出现在含情感词句子中的比例
    score: float = 0.0
    sentiment_avg: float = 0.0   # 与该对象共同出现句子的平均情绪分
    kind: str = ""               # 类别：人名 / 地名 / 机构 / 作品 / 普通名词
    samples: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "count": self.count,
            "neighbor": self.neighbor,
            "eval_ratio": round(self.eval_ratio, 3),
            "score": round(self.score, 2),
            "sentiment_avg": round(self.sentiment_avg, 3),
            "kind": self.kind,
            "samples": self.samples[:2],
        }


#: jieba 词性 → 可读类别（现成 NER 能力，避免自己训模型）
POS_KIND: Dict[str, str] = {
    "nr": "人名", "ns": "地名", "nt": "机构", "nz": "专名",
    "nw": "作品", "vn": "动名", "n": "名词", "j": "简称", "l": "习语",
}


#: 含汉字的判断（用于筛掉纯 ASCII 的 OOV 碎片）
_HAN_RE = re.compile(r"[\u4e00-\u9fa5]")

_jieba_state: Optional[bool] = None
_tag_tab: Dict[str, str] = {}


def _init_jieba() -> bool:
    """一次性探测 jieba 与词性表，避免每条文本重复 import。"""
    global _jieba_state, _tag_tab
    if _jieba_state is not None:
        return _jieba_state
    try:
        import jieba                                    # noqa: F401
        from jieba.posseg import dt as _pseg_dt
        _tag_tab = _pseg_dt.word_tag_tab
        _jieba_state = True
    except Exception:                                   # pragma: no cover
        _jieba_state = False
    return _jieba_state


def _noun_tokens(text: str) -> List[Tuple[str, str]]:
    """按词性取名词性词，**返回 (词, 词性)** 以便区分专名与普通名词。

    .. note:: 为什么不用 ``jieba.posseg.cut``
       词性标注接口内部跑一套**纯 Python 实现的 HMM Viterbi**（见
       ``jieba/posseg/viterbi.py``）。在 9,371 条真实评论上实测，
       它的开销占整个分析流水线的 **74%**（34.9 秒 / 46.6 秒），
       原因是评论区的未登录词极多，几乎每条都要走 HMM 解码。

       而它多出来的那个收益——专名类别（nr 人名 / ns 地名 / nt 机构）——
       在报告层**已经被刻意隐藏**了（jieba 的专名识别有误判，写进报告
       反而误导读者，见 ``pipeline.summary``）。

       所以这里改成 ``jieba.lcut`` + 查 ``posseg.dt.word_tag_tab``：
       已登录词直接拿到真实词性，未登录词不跑 HMM，只做「像不像专名」的
       粗筛（含汉字、非纯数字符号）后记为 ``"x"``。
       同一批语料实测：**22.8 秒 → 1.7 秒（13.5 倍）**，
       top-20 被讨论对象重合 18/20。
    """
    if not _init_jieba():
        return [(text[i:i + 2], "n") for i in range(0, max(0, len(text) - 1), 2)][:20]
    import jieba
    out: List[Tuple[str, str]] = []
    for w in jieba.lcut(text):
        if not (2 <= len(w) <= MAX_LEN):
            continue
        flag = _tag_tab.get(w)
        if flag is None:
            if not _HAN_RE.search(w):
                continue
            flag = "x"
        if flag in NOUN_POS or flag == "x":
            out.append((w, flag))
    return out


def _noun_tokens_posseg(text: str) -> List[Tuple[str, str]]:
    """旧实现（保留用于对比与回归，默认不走）。"""
    try:
        import jieba.posseg as pseg
    except Exception:
        return [(text[i:i + 2], "n") for i in range(0, max(0, len(text) - 1), 2)][:20]
    return [(w, flag) for w, flag in pseg.cut(text)
            if flag in NOUN_POS and 2 <= len(w) <= MAX_LEN]


def _grams(tokens: Sequence[Tuple[str, str]]) -> Set[str]:
    """单个名词 + 相邻合并（「生」+「鸡蛋」→「生鸡蛋」）。

    ``tokens`` 是 ``(词, 词性)`` 序列，这里只取词面做组合。
    """
    words = [w for w, _ in tokens]
    out: Set[str] = set()
    for i, w in enumerate(words):
        out.add(w)
        if i + 1 < len(words):
            out.add(w + words[i + 1])
        if i + 2 < len(words):
            out.add(w + words[i + 1] + words[i + 2])
    return {g for g in out if 2 <= len(g) <= MAX_LEN}


def extract_entities(texts: Sequence[str],
                     known: Iterable[str] = (),
                     sentiment_terms: Iterable[str] = (),
                     sentiment_of: Dict[str, float] | None = None,
                     top_k: int = 20,
                     min_freq: int = MIN_FREQ) -> List[Entity]:
    """从一批文本里抽「被讨论对象」。

    Parameters
    ----------
    known:
        已知词（通常传词典全部词条）——已知的情感词/黑话不该当成"对象"。
    sentiment_terms:
        情感词集合，用于计算"评价语境占比"。
    sentiment_of:
        ``{句子原文: 情绪分}``，用于给对象标注"提及情绪"（可省略）。
    """
    known_set = {str(k) for k in known}
    sent_set = {str(k) for k in sentiment_terms}
    freq: collections.Counter = collections.Counter()
    left: Dict[str, Set[str]] = collections.defaultdict(set)
    right: Dict[str, Set[str]] = collections.defaultdict(set)
    eval_hit: collections.Counter = collections.Counter()
    hit_texts: Dict[str, List[str]] = collections.defaultdict(list)
    sent_sum: collections.Counter = collections.Counter()
    sent_cnt: collections.Counter = collections.Counter()
    pos_of: Dict[str, str] = {}

    for raw in texts:
        text = html.unescape(raw or "").strip()
        if not text:
            continue
        tokens = _noun_tokens(text)
        if not tokens:
            continue
        grams = _grams(tokens)
        for w, flag in tokens:
            pos_of.setdefault(w, flag)
        has_sent = any(w in text for w in sent_set) if sent_set else False
        score = (sentiment_of or {}).get(raw)
        for g in grams:
            if g in known_set or g in GENERIC_WORDS:
                continue
            freq[g] += 1
            if has_sent:
                eval_hit[g] += 1
            if score is not None:
                sent_sum[g] += score
                sent_cnt[g] += 1
            if len(hit_texts[g]) < 2:
                hit_texts[g].append(text[:80])
            idx = text.find(g)
            if idx > 0:
                left[g].add(text[idx - 1])
            if idx >= 0 and idx + len(g) < len(text):
                right[g].add(text[idx + len(g)])

    rows: List[Entity] = []
    for g, f in freq.items():
        if f < min_freq:
            continue
        nb = len(left[g]) + len(right[g])
        if nb < MIN_NEIGHBOR:
            continue
        ratio = eval_hit[g] / f
        if sent_set and ratio < MIN_EVAL_RATIO:
            continue
        score_ = f * (nb ** 0.5) * max(ratio, 0.05) * (1 + 0.15 * (len(g) - 2))
        rows.append(Entity(
            name=g, count=f, neighbor=nb, eval_ratio=ratio, score=score_,
            sentiment_avg=(sent_sum[g] / sent_cnt[g]) if sent_cnt[g] else 0.0,
            kind=POS_KIND.get(pos_of.get(g, ""), ""),
            samples=hit_texts[g]))
    rows.sort(key=lambda e: -e.score)

    # 长短语优先：被更长对象包含的短项丢掉（「学院」被「卡塞尔学院」吸收）
    picked: List[Entity] = []
    for e in rows:
        if any(e.name in p.name for p in picked):
            continue
        picked.append(e)
        if len(picked) >= max(1, top_k):
            break
    return picked


def entity_lines(entities: Sequence[Entity], limit: int = 8) -> List[str]:
    """给控制台摘要用的一行文本。"""
    if not entities:
        return []
    return ["、".join(f"{e.name}×{e.count}" for e in entities[:limit])]
