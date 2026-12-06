"""统计聚合：情绪分布、词频、话题提及、词云数据、代表性样本。

这一层不碰网络也不碰判定，只负责把「已判定好的评论」汇总成报告需要的各种表。
刻意做成纯函数集合，方便单测与复用。
"""

from __future__ import annotations

import collections
import math
import re
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .. import config
from ..models import AnalyzedComment, Comment
from ..nlp.lexicon import Lexicon
from ..nlp.sentiment import NEUTRAL_DOMAIN_WORDS
from ..nlp.tokenizer import Tokenizer

# 纯数字、纯标点、单字英文等噪音
_NOISE_RE = re.compile(r"^[\d\W_]+$", re.UNICODE)


def _ratio(part: int, whole: int) -> float:
    return round(part / whole, 4) if whole else 0.0


# --------------------------------------------------------------------------
# 受众结构（传播学视角）
# --------------------------------------------------------------------------
def audience_structure(analyzed: Sequence[AnalyzedComment]) -> Dict[str, Any]:
    """情绪在**热度层级**与**楼层深度**上的分布。

    理论依据来自传播学而非语言学：

    * 阳长征(2021)《网络空间中情感扩散、信息级联与舆论偏差的内生影响效应》
      —— 信息级联假设：高热度内容的情绪表达更极端。
    * 李彪(2021)《网络舆论表达"负面偏好"的生成机制及治理路径》
      —— 负面偏好假设：负面表达更容易获得传播与认同。

    实测（1244 条 B站评论）：

    ==================  ========  ========  ==========  ========
    层级                正面率    负面率    高强度占比  平均赞
    ==================  ========  ========  ==========  ========
    前 10%（头部）       15.3%     8.1%      20.2%       2903
    10~30%              10.8%     8.0%      11.2%        196
    后 70%（长尾）       10.2%     7.9%      11.0%         12
    ==================  ========  ========  ==========  ========

    **头部的高强度占比是中长尾的 1.8 倍**，支持「级联」方向——但要留意
    因果方向：更可能是**极端表达更容易获得高赞**（选择效应），
    而非高赞让表达变极端。

    「负面偏好」在本语料**不成立**：负面评论平均赞 279.8，低于正面 653.9，
    且三个层级的中位赞都是 15 上下——平均值的差异是被极端值拉偏的。
    这条结论依赖语料类型：本视频是动画短片（粉丝向内容），
    与李彪讨论的社会事件舆论场不是同一类场景。

    楼层深度的差异更大：

    * 一级评论：正面率 25.0%、高强度占比 25.0%、均赞 4888
    * 楼中楼：  正面率 10.1%、高强度占比 11.3%、均赞 106

    一级评论是「表态」（认真写、情感浓），楼中楼是「闲聊」（玩梗、讨论）。
    这解释了整份语料为何 81% 中性——**楼中楼占 95%，而它本就情感密度低**。
    所以看整体分布时，把两者混在一起会稀释掉一级评论的情绪信号。
    """
    def _bucket(items: Sequence[AnalyzedComment]) -> Dict[str, Any]:
        n = len(items)
        if not n:
            return {"count": 0}
        labels: Dict[str, int] = collections.Counter(a.sentiment.label for a in items)
        strong = sum(1 for a in items if a.sentiment.intensity >= 0.6)
        likes = sum(a.comment.like for a in items)
        return {
            "count": n,
            "pos": labels.get(config.LABEL_POS, 0),
            "neg": labels.get(config.LABEL_NEG, 0),
            "neu": labels.get(config.LABEL_NEU, 0),
            "pos_ratio": _ratio(labels.get(config.LABEL_POS, 0), n),
            "neg_ratio": _ratio(labels.get(config.LABEL_NEG, 0), n),
            "strong_ratio": _ratio(strong, n),
            "avg_like": round(likes / n, 1),
            "sum_like": likes,
        }

    ordered = sorted(analyzed, key=lambda a: -a.comment.like)
    n = len(ordered)
    head = ordered[:max(1, n // 10)]
    mid = ordered[max(1, n // 10):max(2, n * 3 // 10)]
    tail = ordered[max(2, n * 3 // 10):]
    # parent 在语料里可能是 int 也可能是字符串（早期版本落盘），统一按真值判断
    roots = [a for a in analyzed if not a.comment.parent]
    replies = [a for a in analyzed if a.comment.parent]
    return {
        "by_heat": {"head": _bucket(head), "mid": _bucket(mid), "tail": _bucket(tail)},
        "by_depth": {"root": _bucket(roots), "reply": _bucket(replies)},
    }


# --------------------------------------------------------------------------
# 情绪概览
# --------------------------------------------------------------------------
def sentiment_overview(analyzed: Sequence[AnalyzedComment]) -> Dict[str, Any]:
    """情绪分布、置信度、反讽占比、互动量加权。"""
    total = len(analyzed)
    by_label: Dict[str, int] = collections.Counter(a.sentiment.label for a in analyzed)
    likes: Dict[str, int] = collections.Counter()
    for a in analyzed:
        likes[a.sentiment.label] += max(0, a.comment.like)

    pos, neg, neu = (by_label.get(config.LABEL_POS, 0),
                     by_label.get(config.LABEL_NEG, 0),
                     by_label.get(config.LABEL_NEU, 0))
    total_likes = sum(likes.values()) or 1

    ironic = [a for a in analyzed if a.sentiment.irony_score >= 0.6]
    mixed = [a for a in analyzed if a.sentiment.mixed]
    # ---- 证据强度分三段 ----
    # 旧口径把「命中」等同于「有证据」，但 hits 里混着贡献为 0 的命中：
    #   * 引号内的引用（「他说『垃圾』」）—— 属提及，不属评论者表达；
    #   * 字面语境豁免（「掰手腕赢了我」里的「赢」）；
    #   * 中性梗 / 专名 / 认知词（`吃瓜` `抽卡` `明显` `一定`）—— 本来就没极性。
    # 把它们算进覆盖率，会把 52.5% 说得比实际高出一倍多。
    def _strong(a) -> bool:
        return any(abs(h.contribution) > 1e-9 for h in a.sentiment.hits)

    # 评论者集中度：回答「是不是几个人在带节奏」这类问题
    concentration = user_concentration(analyzed)
    bias = negative_bias(analyzed)

    covered = sum(1 for a in analyzed if _strong(a))
    hit_but_zero = sum(1 for a in analyzed
                       if a.sentiment.hits and not _strong(a))
    scores = [a.sentiment.normalized for a in analyzed]
    avg_conf = (sum(a.sentiment.confidence for a in analyzed) / total) if total else 0.0

    # 情绪极性指数：-1 全负 ~ +1 全正，用点赞加权更能反映"社区共识"
    weighted = sum(a.sentiment.normalized * max(1, a.comment.like) for a in analyzed)
    weight_sum = sum(max(1, a.comment.like) for a in analyzed) or 1

    return {
        "total": total,
        "roots": sum(1 for a in analyzed if a.comment.is_root),
        "replies": sum(1 for a in analyzed if not a.comment.is_root),
        "pos": pos, "neg": neg, "neu": neu,
        "pos_ratio": _ratio(pos, total),
        "neg_ratio": _ratio(neg, total),
        "neu_ratio": _ratio(neu, total),
        "pos_ratio_of_polar": _ratio(pos, pos + neg),
        "avg_score": round(sum(scores) / total, 4) if total else 0.0,
        "avg_confidence": round(avg_conf, 4),
        "irony_count": len(ironic),
        "irony_ratio": _ratio(len(ironic), total),
        # 混合情绪：两侧都有实质证据。这类评论不是「没有情绪」，
        # 而是「既有夸也有骂」，单看极性会误读。
        # 强度分布：情感有多强烈，与方向无关。
        # 「有点喜欢」和「爱到疯狂」都是正面，但报告里必须能分开看。
        "level_dist": {k: sum(1 for a in analyzed if a.sentiment.level == k)
                       for k in ("extreme", "strong", "medium", "mild")},
        "extreme_count": sum(1 for a in analyzed if a.sentiment.level == "extreme"),
        "mixed_count": len(mixed),
        "mixed_ratio": _ratio(len(mixed), total),
        "avg_conflict": (round(sum(a.sentiment.conflict for a in mixed) / len(mixed), 3)
                         if mixed else 0.0),
        "total_likes": sum(likes.values()),
        "like_share": {k: _ratio(v, total_likes) for k, v in likes.items()},
        "polarity_index": round(weighted / weight_sum, 4),
        "unique_users": len({a.comment.mid for a in analyzed if a.comment.mid}),
        "user_concentration": concentration,
        # 负面偏好：回答「是不是负面更容易被传播」
        "negative_bias": bias,
        "with_location": sum(1 for a in analyzed if a.comment.location),
        "with_medal": sum(1 for a in analyzed if a.comment.medal_name),
        # ---- 判定覆盖率 ----
        # 没有命中任何词典词条的评论，判定器只能按中性处理——它不是因为
        # 「读出来是中性的」，而是「没有任何证据」。这两者在报告里必须分开，
        # 否则「中性 76%」会被读成「大家都很平静」。
        # 实测 9,371 条真实语料里 4,455 条（47.5%）属于这一类。
        "covered": covered,
        "coverage": _ratio(covered, total),
        # 命中过、但没带来任何数值贡献
        "neutral_hit_count": hit_but_zero,
        "neutral_hit_ratio": _ratio(hit_but_zero, total),
        # 完全无命中：连词条都没匹配上
        "no_hit_count": total - covered - hit_but_zero,
        "no_hit_ratio": _ratio(total - covered - hit_but_zero, total),
    }


# --------------------------------------------------------------------------
# 时间分布
# --------------------------------------------------------------------------
def aspect_sentiment(analyzed: Sequence[AnalyzedComment], lexicon: Lexicon,
                     min_mentions: int = 6, top_k: int = 24
                     ) -> List[Dict[str, Any]]:
    """方面级情绪：**每个话题被提及时的评论情绪分布**。

    为什么这个比整体情绪有用
    ------------------------
    「负面占 8%」是没法行动的结论；「谈到**抽卡**的评论里负面占 62%」
    可以直接指出问题在哪。区别在于**把情绪归因到具体方面**。

    话题怎么来（两版试出来的）
    --------------------------
    第一版用域标记词（剧情/立绘/优化…）当方面，实测在动画短片语料上
    93 个词只有 10 个出现过——大家聊的是角色和情节，不提"卡池""优化"。
    第二版改用「词典里极性为 0 的词」，结果选出来的全是语气词
    （「笑了」「卧槽」），同样没价值。

    现在这一版**直接用分词结果找话题**：出现在语料里的高频实词、
    且不是情绪词（词典极性为 0 或不在词典里），才算话题。
    这样「遐蝶」「动画」「短片」「音乐」这类真正被讨论的东西会浮上来。

    注意这是**共现归因**而非依存分析：一条评论谈到多个话题时，情绪会被
    同时记到它们头上。所以额外给出 ``exclusive_score``——只提到这一个
    话题的那些评论，归因更干净，可用来交叉验证。
    """
    from ..nlp.tokenizer import DEFAULT_STOPWORDS as _STOP

    # 泛用词：高频但没有话题性。它们会挤掉真正的讨论对象
    # （实测「本来」「只能」「谢谢」「老师」都冒到过前面）。
    _GENERIC = {
        "谢谢", "感谢", "老师", "大佬", "楼主", "兄弟", "哥们", "各位",
        "本来", "原本", "只能", "只要", "只有", "而是", "就是", "还是",
        "出来", "过来", "起来", "下来", "上去", "进去", "回来",
        "目前", "现在", "已经", "曾经", "以后", "之前", "之后",
        "感觉", "觉得", "知道", "认为", "希望", "应该", "可能",
        "东西", "事情", "时候", "地方", "样子", "问题", "情况",
        "真的", "确实", "完全", "非常", "特别", "有点", "比较",
        "自己", "大家", "别人", "我们", "你们", "他们",
        "一个", "一下", "一些", "这么", "那么", "什么", "怎么", "为什么",
        "不是", "没有", "不能", "不会", "不要", "不用",
        "第一", "第二", "第三", "最后", "终于", "居然", "竟然",
    }

    # 第一遍：统计话题候选频次
    freq: Dict[str, int] = collections.Counter()
    for item in analyzed:
        seen = set()
        for tok in item.tokens or ():
            t = tok.strip()
            if len(t) < 2 or t.isdigit():
                continue
            if t in _STOP or t in _GENERIC:
                continue
            if t in seen:
                continue
            seen.add(t)
            freq[t] += 1

    # 排除情绪词：词典里极性非 0 的词不是"话题"而是"态度"
    candidates: Set[str] = set()
    for term, n in freq.items():
        if n < min_mentions:
            continue
        entry = lexicon.lookup(term)
        if entry is not None and abs(float(entry.polarity)) > 1e-6:
            continue
        candidates.add(term)
    if not candidates:
        return []

    # 第二遍：把情绪归因到话题上
    slots: Dict[str, Dict[str, Any]] = {
        name: {"name": name, "count": 0, "pos": 0, "neg": 0, "neu": 0,
               "score_sum": 0.0, "intensity_sum": 0.0, "likes": 0,
               "exclusive_count": 0, "exclusive_score": 0.0, "samples": [],
               "is_entity": False}
        for name in candidates
    }
    for item in analyzed:
        toks = {t.strip() for t in (item.tokens or ())}
        mentioned = [n for n in candidates if n in toks]
        if not mentioned:
            continue
        label = item.sentiment.label
        score = item.sentiment.normalized
        for name in mentioned:
            s = slots[name]
            s["count"] += 1
            s[label] = s.get(label, 0) + 1
            s["score_sum"] += score
            s["intensity_sum"] += item.sentiment.intensity
            s["likes"] += item.comment.like
            if len(mentioned) == 1:
                s["exclusive_count"] += 1
                s["exclusive_score"] += score
            if len(s["samples"]) < 3 and abs(score) > 0.15:
                s["samples"].append({
                    "content": item.comment.content[:120],
                    "label": label, "score": round(score, 3),
                    "like": item.comment.like,
                })

    rows: List[Dict[str, Any]] = []
    for name, s in slots.items():
        n = s["count"]
        if n < min_mentions:
            continue
        entry = lexicon.lookup(name)
        ex_n = s["exclusive_count"]
        rows.append({
            "name": name, "count": n,
            "pos": s["pos"], "neg": s["neg"], "neu": s["neu"],
            "pos_ratio": _ratio(s["pos"], n),
            "neg_ratio": _ratio(s["neg"], n),
            "avg_score": round(s["score_sum"] / n, 3),
            "avg_intensity": round(s["intensity_sum"] / n, 3),
            "avg_like": round(s["likes"] / n, 1),
            "exclusive_count": ex_n,
            "exclusive_score": round(s["exclusive_score"] / ex_n, 3) if ex_n else None,
            "is_entity": bool(entry is not None and getattr(entry, "is_entity", False)),
            "samples": s["samples"],
        })
    # 排序：情绪越偏离中性、提及越多，越该被关注
    rows.sort(key=lambda r: -(abs(r["avg_score"]) * min(1.0, r["count"] / 15)))
    return rows[:top_k]


def time_distribution(analyzed: Sequence[AnalyzedComment],
                      buckets: int = 24) -> Dict[str, Any]:
    """按天聚合的情绪走势（用于报告里的趋势图）。"""
    dated = [(a.comment.ctime, a) for a in analyzed if a.comment.ctime]
    if not dated:
        return {"points": [], "granularity": "none"}

    day = 86400
    starts = [c // day * day for c, _ in dated]
    lo, hi = min(starts), max(starts)
    span_days = (hi - lo) // day + 1

    # 跨度过大时按周聚合，避免横轴过密
    step = day
    granularity = "day"
    if span_days > 60:
        step = day * 7
        granularity = "week"

    grouped: Dict[int, Dict[str, Any]] = {}
    for (ctime, a) in dated:
        key = ctime // step * step
        slot = grouped.setdefault(key, {"pos": 0, "neg": 0, "neu": 0, "total": 0})
        slot[a.sentiment.label] = slot.get(a.sentiment.label, 0) + 1
        slot["total"] += 1

    points = []
    for key in sorted(grouped):
        slot = grouped[key]
        total = slot["total"]
        points.append({
            "ts": key,
            "date": time.strftime("%Y-%m-%d", time.localtime(key)),
            "total": total,
            "pos": slot.get("pos", 0),
            "neg": slot.get("neg", 0),
            "neu": slot.get("neu", 0),
            "neg_ratio": _ratio(slot.get("neg", 0), total),
        })

    # 点数过多时做等距抽稀
    if len(points) > buckets:
        stride = max(1, len(points) // buckets)
        points = points[::stride]

    return {"points": points, "granularity": granularity,
            "span_days": span_days, "start": points[0]["date"] if points else "",
            "end": points[-1]["date"] if points else ""}


# --------------------------------------------------------------------------
# 词频与词云
# --------------------------------------------------------------------------
def negative_bias(analyzed: Sequence[AnalyzedComment],
                  top_k: int = 50) -> Dict[str, Any]:
    """负面偏好：负面内容是否被平台机制推到更显眼的位置。

    依据李彪《网络舆论表达「负面偏好」的生成机制及治理路径》(2021)。

    口径
    ----
    B站按点赞数排列评论，所以「负面偏好」表现为：
    **高赞榜前列里的负面比例，高于全量语料里的负面比例**。

    这和「负面评论的平均点赞」是两回事。一条措辞尖锐的负面评论即便
    没人点赞，只要它恰好排在前面就会被大量看到；反过来，负面评论的
    平均赞完全可以低于正面——两种现象能同时成立。

    返回的 ``lift`` 就是「Top K 负面率 − 整体负面率」，单位是百分点的小数，
    ``favored`` 在放大 3 个百分点以上时为真。
    """
    items = [a for a in analyzed if a.comment.like is not None]
    total = len(items)
    if total < 20:
        return {}

    neg_total = sum(1 for a in items if a.sentiment.label == config.LABEL_NEG)
    overall = neg_total / total
    k = max(5, min(top_k, total))
    ranked = sorted(items, key=lambda a: -(a.comment.like or 0))
    head = ranked[:k]
    neg_head = sum(1 for a in head if a.sentiment.label == config.LABEL_NEG)
    top_ratio = neg_head / k
    lift = top_ratio - overall

    # 头部那条最热评论是不是负面 —— 正是「第一扇破窗」
    first = ranked[0]
    return {
        "top_k": k,
        "overall_neg_ratio": round(overall, 4),
        "top_neg_ratio": round(top_ratio, 4),
        "lift": round(lift, 4),
        "favored": lift >= 0.03,
        "neg_total": neg_total,
        "top_neg_count": neg_head,
        # 「第一扇破窗」：最热评论的情绪
        "first_label": first.sentiment.label,
        "first_like": int(first.comment.like or 0),
        "first_text": (first.comment.content or "")[:80],
        "first_is_neg": first.sentiment.label == config.LABEL_NEG,
    }


def quick_scan(comments: Sequence[Any], tokenizer: Any,
               top_k: int = 15) -> Dict[str, Any]:
    """**不判情绪**的快速概览：高频词 + 评论者分布。

    为什么单独写一个
    ----------------
    ``word_frequencies`` 依赖 ``AnalyzedComment``（每条都带了情感判定结果），
    而「简易分析」的意义就是**不用等判定**——抓完评论立刻能看大家在聊什么、
    是不是少数人在刷。所以这里只做分词和计数，全程不碰情感模型。

    实测速度：3000 条约 1.5 秒，9371 条约 5 秒（规则判定要 14 秒）。
    """
    freq: Dict[str, int] = collections.Counter()
    texts = 0
    for c in comments:
        text = (getattr(c, "content", "") or "").strip()
        if not text:
            continue
        texts += 1
        for w in tokenizer.cut_for_cloud(text, min_len=2):
            freq[w] += 1

    words = [{"word": w, "count": n} for w, n in freq.most_common(top_k)]

    # ---- 评论者分布（与 user_concentration 同口径，只是输入不同）----
    per_user: Dict[Any, int] = collections.Counter()
    for c in comments:
        mid = getattr(c, "mid", None)
        if mid not in (None, "", 0):
            per_user[mid] += 1

    conc: Dict[str, Any] = {}
    if per_user:
        counts = [n for _, n in per_user.most_common()]
        total_u = sum(counts)
        users = len(counts)

        def _share(frac: float) -> tuple:
            k = max(1, int(round(users * frac)))
            return k, round(sum(counts[:k]) / total_u, 4)

        k1, s1 = 1, round(counts[0] / total_u, 4)
        k10, s10 = _share(0.10)
        k20, s20 = _share(0.20)

        # 峰值窗口：二八定律该看的就是这个，而不是跨月的累计
        def _peak(fmt: str) -> Dict[str, Any]:
            buckets: Dict[str, List[Any]] = collections.defaultdict(list)
            for c in comments:
                ts = getattr(c, "ctime", 0) or 0
                if ts:
                    buckets[__import__("datetime").datetime.fromtimestamp(ts)
                            .strftime(fmt)].append(c)
            if not buckets:
                return {}
            label, members = max(buckets.items(), key=lambda kv: len(kv[1]))
            pu = collections.Counter(
                m for m in (getattr(c, "mid", None) for c in members)
                if m not in (None, "", 0))
            if not pu:
                return {}
            cs = sorted(pu.values(), reverse=True)
            tot2, us2 = sum(cs), len(cs)
            kk = max(1, int(round(us2 * 0.20)))
            return {"label": label, "users": us2, "comments": len(members),
                    "top20_share": round(sum(cs[:kk]) / tot2, 4)}

        conc = {
            "users": users, "comments": total_u,
            "avg_per_user": round(total_u / users, 2),
            "top1_count": counts[0], "top1_share": s1,
            "top10_users": k10, "top10_share": s10,
            "top20_users": k20, "top20_share": s20,
            "singleton_share": round(sum(1 for x in counts if x == 1) / users, 4),
            "peak_hour": _peak("%Y-%m-%d %H"),
            "peak_day": _peak("%Y-%m-%d"),
        }

    return {"comments": texts, "words": words, "user_concentration": conc}


def user_concentration(analyzed: Sequence[AnalyzedComment],
                       top_n: int = 30) -> Dict[str, Any]:
    """评论者集中度：验证「28 定律」（帕累托法则）在评论区的成立程度。

    帕累托说的是「20% 的输入产生 80% 的输出」。放到评论区就是：
    前 20% 的用户是否贡献了 80% 的评论？

    实测二游语料里这个比例通常在 45%~55%，**远达不到 80%**——
    评论区比想象中分散，少数人刷屏的情况没有直觉里那么严重。
    这个数字能直接回答「是不是几个熟面孔在带节奏」。

    只按 ``mid``（用户 ID）分组；未登录/匿名评论没有 mid，不参与统计。
    """
    per_user: Dict[Any, int] = collections.Counter()
    for a in analyzed:
        mid = a.comment.mid
        if mid not in (None, "", 0):
            per_user[mid] += 1
    if not per_user:
        return {}

    counts = [n for _, n in per_user.most_common()]
    total = sum(counts)
    users = len(counts)

    def _window_concentration(rows, key_fmt: str) -> Dict[str, Any]:
        """在**单个时间窗口**内重新算集中度。

        帕累托说的是「一次集中爆发里，少数人是否贡献了大多数发言」。
        拿跨越几个月的累计语料去算，测的其实是「一个视频从发布到现在
        一共有多少人说过话」——那当然极度分散（实测 558 天跨度、6160 人、
        人均 1.5 条），跟二八定律没有关系。

        所以真正有意义的是**峰值窗口**内的集中度：同一个小时里大家
        在同一个帖子下对线，这才可能出现少数人刷屏。
        """
        buckets: Dict[str, List[Any]] = collections.defaultdict(list)
        for a in rows:
            ts = getattr(a.comment, "ctime", 0) or 0
            if ts:
                buckets[__import__("datetime").datetime.fromtimestamp(ts)
                        .strftime(key_fmt)].append(a)
        if not buckets:
            return {}
        peak = max(buckets.items(), key=lambda kv: len(kv[1]))
        label, members = peak
        pu: Dict[Any, int] = collections.Counter()
        for a in members:
            mid = a.comment.mid
            if mid not in (None, "", 0):
                pu[mid] += 1
        if not pu:
            return {}
        cs = sorted(pu.values(), reverse=True)
        tot, us = sum(cs), len(cs)
        k = max(1, int(round(us * 0.20)))
        return {
            "label": label,
            "comments": len(members),
            "users": us,
            "top20_share": round(sum(cs[:k]) / tot, 4),
            "singleton_share": round(sum(1 for x in cs if x == 1) / us, 4),
        }

    hour = _window_concentration(analyzed, "%Y-%m-%d %H")
    day = _window_concentration(analyzed, "%Y-%m-%d")

    def share(frac: float) -> tuple:
        k = max(1, int(round(users * frac)))
        return k, round(sum(counts[:k]) / total, 4)

    k10, s10 = share(0.10)
    k20, s20 = share(0.20)

    return {
        "users": users,
        "comments": total,
        "avg_per_user": round(total / users, 2),
        "top1_count": counts[0],
        "top1_share": round(counts[0] / total, 4),
        "top10_users": k10,
        "top10_share": s10,
        "top20_users": k20,
        "top20_share": s20,
        # 帕累托理想值 80%：实测多少、差多少，报告里要写清楚
        # 注意：整体集中度跨越多天，**不能**直接拿来判断二八定律；
        # 判断要看 peak_hour / peak_day。
        "pareto_gap": round(0.80 - s20, 4),
        "pareto_holds": s20 >= 0.80,
        # 峰值窗口内的集中度——**这个才是二八定律该看的数**
        "peak_hour": hour,
        "peak_day": day,
        # 前 30 名的评论条数，够画一条集中度曲线
        "curve": counts[:top_n],
        # 只发过 1 条的人占多少 —— 评论区「路人盘」的规模
        "singletons": sum(1 for c in counts if c == 1),
        "singleton_share": round(sum(1 for c in counts if c == 1) / users, 4),
    }


def word_frequencies(analyzed: Sequence[AnalyzedComment], tokenizer: Tokenizer,
                     top_k: int = 120, min_len: int = 2,
                     min_count: int = 2,
                     lexicon: Optional[Lexicon] = None) -> List[Dict[str, Any]]:
    """全量词频，并附带每个词在正面/负面语境中的分布（供词云着色）。

    ``topic`` 标记：游戏名 / 角色名 / 厂商名属于**话题词**，本身不带褒贬。
    它们绝不能按「在正面评论里出现得多」被染成绿色——那会让人误以为
    「系统认为这个游戏是正面的」。话题词在报告里单独用中性色呈现。
    """
    counts: Dict[str, int] = collections.Counter()
    pos_counts: Dict[str, int] = collections.Counter()
    neg_counts: Dict[str, int] = collections.Counter()

    for item in analyzed:
        tokens = item.tokens or tokenizer.cut_for_cloud(item.comment.content, min_len=min_len)
        label = item.sentiment.label
        seen_local = set()
        for token in tokens:
            if len(token) < min_len or _NOISE_RE.match(token):
                continue
            counts[token] += 1
            if token not in seen_local:
                seen_local.add(token)
                if label == config.LABEL_POS:
                    pos_counts[token] += 1
                elif label == config.LABEL_NEG:
                    neg_counts[token] += 1

    words = []
    for word, count in counts.most_common(top_k * 3):
        if count < min_count:
            continue
        p, n = pos_counts.get(word, 0), neg_counts.get(word, 0)
        denom = p + n
        # 情感倾向：-1（几乎只出现在负面评论）~ +1（几乎只出现在正面评论）
        tilt = round((p - n) / denom, 3) if denom else 0.0
        is_topic = False
        if lexicon is not None:
            entry = lexicon.lookup(word)
            is_topic = bool(entry and entry.is_entity)
        words.append({"word": word, "count": count, "pos": p, "neg": n,
                      "tilt": tilt, "topic": is_topic})
        if len(words) >= top_k:
            break
    return words


def build_wordcloud(words: Sequence[Dict[str, Any]], max_words: int = 90,
                    palette: int = 5) -> List[Dict[str, Any]]:
    """把词频转成词云布局所需的权重与配色分组。

    权重取 ``sqrt(频次)``：词云里面积正比于字号平方，开方后视觉大小才与频次成正比。

    着色规则：**话题词（游戏/角色/厂商）一律中性色**。它们只说明「在聊什么」，
    不能因为恰好出现在较多正面评论里就被染绿，否则报告会被误读成
    「系统判定这个游戏是正面的」。
    """
    if not words:
        return []
    picked = list(words[:max_words])
    top = picked[0]["count"] or 1
    out = []
    for index, item in enumerate(picked):
        weight = math.sqrt(item["count"] / top)
        tilt = item.get("tilt", 0.0)
        if item.get("topic"):
            tone = "neu"
        elif tilt <= -0.35:
            tone = "neg"
        elif tilt >= 0.35:
            tone = "pos"
        else:
            tone = "neu"
        out.append({
            "word": item["word"],
            "count": item["count"],
            "weight": round(weight, 4),
            "tone": tone,
            "tilt": tilt,
            "topic": bool(item.get("topic")),
            "rank": index + 1,
        })
    return out


def contrast_words(words: Sequence[Dict[str, Any]], top_k: int = 15
                   ) -> Dict[str, List[Dict[str, Any]]]:
    """对比词：只在正面/只在负面语境里高频出现的词。

    比单纯的高频词更有信息量——「剧情」「角色」两边都高，而「退环境」「良心」
    各自偏向一边，能直接看出社区在夸什么、骂什么。

    注意**排除话题词**（游戏名/角色名/厂商名）。它们只是「在聊什么」，
    若因为某游戏恰好只在正面评论里被提到就把它列进「正面语境词」，
    读者会误以为系统判定该游戏是正面的。
    """
    pos_only, neg_only = [], []
    for item in words:
        if item.get("topic"):
            continue
        p, n = item.get("pos", 0), item.get("neg", 0)
        if p + n < 3:
            continue
        if p >= n * 2 and p >= 3:
            pos_only.append(item)
        elif n >= p * 2 and n >= 3:
            neg_only.append(item)
    pos_only.sort(key=lambda x: -(x["pos"] - x["neg"]))
    neg_only.sort(key=lambda x: -(x["neg"] - x["pos"]))
    return {"positive": pos_only[:top_k], "negative": neg_only[:top_k]}


# --------------------------------------------------------------------------
# 黑话命中排行
# --------------------------------------------------------------------------
def slang_ranking(analyzed: Sequence[AnalyzedComment], top_k: int = 40
                  ) -> List[Dict[str, Any]]:
    """统计词典命中情况，按出现次数排序。

    只统计**有信息量的黑话**。通用情感词典里有一批认知类功能词
    （「可能」「应该」「似乎」），它们命中量极大但毫无舆情价值——
    不排除的话「高频黑话」榜首会变成「可能×35、应该×31」。
    """
    _LOW_VALUE = ("认知-不确定", "认知-确定", "中性闲聊", "语气助词", "疑问求助")
    counter: Dict[str, Dict[str, Any]] = {}
    for item in analyzed:
        local = set()
        for hit in item.sentiment.hits:
            if hit.category in ("表情", "颜文字", "emoji"):
                continue
            if hit.category in _LOW_VALUE:
                continue
            key = hit.term
            if key in local:
                continue
            local.add(key)
            entry = counter.setdefault(key, {
                "term": key, "category": hit.category,
                "polarity": hit.polarity, "weight": hit.weight,
                "irony": hit.irony, "count": 0, "likes": 0,
            })
            entry["count"] += 1
            entry["likes"] += max(0, item.comment.like)

    ranked = sorted(counter.values(), key=lambda x: (-x["count"], -x["likes"]))
    return ranked[:top_k]


# --------------------------------------------------------------------------
# 话题与实体提及
# --------------------------------------------------------------------------
# 缺乏辨识度的角色名：要么本身就是常见汉语词（「光辉」「胜利」「企业」
# 既可以是碧蓝航线的舰船，也可以是普通名词），要么短到只有一两个字符。
# 这类名字必须与所属**游戏或厂商**在同一句里共现才计入统计——
# 否则「光辉」会在聊别的话题时被算成碧蓝航线角色，「W」会命中任何含 w 的英文。
AMBIGUOUS_ENTITY_NAMES: Set[str] = {
    "光辉", "胜利", "企业", "独角兽", "标枪", "拉菲", "绫波", "高雄", "长门",
    "大凤", "赤城", "加贺", "厌战", "胡德", "威尔士亲王", "俾斯麦", "贝尔法斯特",
    "萨拉托加", "列克星敦", "欧根亲王", "光荣", "声望", "反击", "前卫",
    "琴", "荧", "空", "莫娜", "砂糖", "芭芭拉", "丽莎", "安柏", "凯亚", "迪卢克",
    "年", "夕", "令", "山", "陈", "W", "望", "忍", "怜", "雅", "柳", "椿",
    "烛", "鸦", "荒", "里", "本", "铃", "哲", "猫又", "白露", "素裳", "三月",
    "ACE", "Lily", "铃兰", "波登可", "深海色", "天火", "远山", "白雪", "流星",
    "月白", "千秋", "朝颜", "净天", "龙井", "鸣霜", "朝歌", "青龙", "语冰",
    "忌炎", "吟霖", "桃祈", "丹瑾", "鉴心", "秋水", "散华", "长离", "折枝",
}


def _needs_context(name: str) -> bool:
    return len(name) <= 1 or name in AMBIGUOUS_ENTITY_NAMES


def entity_ranking(analyzed: Sequence[AnalyzedComment], lexicon: Lexicon,
                   top_k: int = 30, min_mentions_for_score: int = 5
                   ) -> Dict[str, List[Dict[str, Any]]]:
    """统计游戏 / 厂商 / 角色的提及次数，并附上各自的情绪均值。

    .. warning::
       ``avg_score`` 的含义是「**提到这个词的评论**平均有多正/多负」，
       **不是**「系统对这个对象的评价」。游戏名与角色名都是中性的话题词，
       本身不带任何情感极性（词库里专名 polarity 恒为 0）。

       举例：若「某游戏」只被提过 2 次、且那 2 条评论恰好是抱怨，
       ``avg_score`` 就会显示为负——那是这 2 条评论的情绪，不是游戏的属性。
       因此提及次数少于 ``min_mentions_for_score`` 的实体会被标上
       ``low_sample=True``，报告里不应把它的分数当作结论。

    「某个角色被提到时的平均情绪」仍然是有价值的信号（能看出社区在夸谁、
    骂谁），但必须带着样本量一起读。
    """
    buckets: Dict[str, Dict[str, Dict[str, Any]]] = {
        "游戏": {}, "厂商": {}, "角色": {},
    }
    for item in analyzed:
        text = item.comment.content
        score = item.sentiment.normalized

        matches = lexicon.find(text, longest_only=True, include_entities=True)
        entities = [m.entry for m in matches if m.entry.is_entity]
        # 本句提到的游戏（用于给歧义角色名提供上下文）。
        # 必须是**该角色所属的那个游戏**——只要求「提到了某个游戏」是不够的，
        # 否则聊星铁的评论里冒出一个「光辉」也会被算成碧蓝航线角色。
        games_in_text = {e.term for e in entities
                         if (e.domain or "").startswith("游戏")}

        seen = set()
        for entry in entities:
            kind = (entry.domain or "").split("·")[0]
            if kind not in buckets:
                continue
            name = entry.term
            if name in seen:
                continue
            if _needs_context(name):
                # domain 形如「角色·碧蓝航线」，取所属游戏
                game = entry.domain.split("·", 1)[1] if "·" in (entry.domain or "") else ""
                if kind == "角色" and (not game or game not in games_in_text):
                    continue
            seen.add(name)
            slot = buckets[kind].setdefault(name, {
                "name": name, "count": 0, "score_sum": 0.0,
                "pos": 0, "neg": 0, "neg_likes": 0, "domain": entry.domain,
            })
            slot["count"] += 1
            slot["score_sum"] += score
            if item.sentiment.label == config.LABEL_POS:
                slot["pos"] += 1
            elif item.sentiment.label == config.LABEL_NEG:
                slot["neg"] += 1
                slot["neg_likes"] += max(0, item.comment.like)

    result: Dict[str, List[Dict[str, Any]]] = {}
    for kind, items in buckets.items():
        rows = []
        for slot in items.values():
            count = slot["count"]
            low_sample = count < min_mentions_for_score
            rows.append({
                "name": slot["name"],
                "domain": slot["domain"],
                "count": count,
                # 提及该词的评论的平均情绪；不是对实体本身的评价
                "avg_score": (None if low_sample
                              else round(slot["score_sum"] / count, 3)),
                "low_sample": low_sample,
                "pos": slot["pos"], "neg": slot["neg"],
                "neg_ratio": _ratio(slot["neg"], count),
                "neg_likes": slot["neg_likes"],
            })
        rows.sort(key=lambda x: -x["count"])
        result[kind] = rows[:top_k]
    return result


def location_distribution(analyzed: Sequence[AnalyzedComment],
                          top_k: int = 20) -> List[Dict[str, Any]]:
    """IP 属地分布（需要提供 Cookie 才会返回该字段）。"""
    counter: Dict[str, Dict[str, int]] = {}
    for item in analyzed:
        loc = (item.comment.location or "").strip()
        if not loc:
            continue
        slot = counter.setdefault(loc, {"count": 0, "neg": 0})
        slot["count"] += 1
        if item.sentiment.label == config.LABEL_NEG:
            slot["neg"] += 1
    rows = [{"location": k, "count": v["count"], "neg": v["neg"],
             "neg_ratio": _ratio(v["neg"], v["count"])}
            for k, v in counter.items()]
    rows.sort(key=lambda x: -x["count"])
    return rows[:top_k]


# --------------------------------------------------------------------------
# 代表性样本
# --------------------------------------------------------------------------
def representative_samples(analyzed: Sequence[AnalyzedComment],
                           per_label: int = 10,
                           min_length: int = 4) -> Dict[str, List[Dict[str, Any]]]:
    """挑出各类情绪里「最有代表性」的评论。

    排序依据是情绪强度 × 影响力（点赞）——高赞的极端情绪最能代表社区情绪，
    而低赞的极端言论往往只是个别噪音。
    """
    groups: Dict[str, List[AnalyzedComment]] = {
        config.LABEL_POS: [], config.LABEL_NEG: [], config.LABEL_NEU: [],
    }
    for item in analyzed:
        if len(item.comment.content.strip()) < min_length:
            continue
        groups.setdefault(item.sentiment.label, []).append(item)

    result: Dict[str, List[Dict[str, Any]]] = {}
    for label, items in groups.items():
        def weight(a: AnalyzedComment) -> float:
            return (abs(a.sentiment.normalized) * 1.0
                    + math.log1p(max(0, a.comment.like)) * 0.45
                    + a.sentiment.irony_score * 0.3)

        picked = sorted(items, key=weight, reverse=True)[:per_label]
        result[label] = [{
            "content": a.comment.content[:300],
            "uname": a.comment.uname,
            "like": a.comment.like,
            "score": round(a.sentiment.normalized, 3),
            "irony": round(a.sentiment.irony_score, 2),
            "hits": a.sentiment.top_terms,
            "explain": a.sentiment.explain(),
            "time": a.comment.datetime_str,
            "url": (f"https://www.bilibili.com/video/{a.comment.bvid}"
                    if a.comment.source == "bilibili" and a.comment.bvid else ""),
        } for a in picked]

    # 单独挑一批「阴阳怪气」样本——这是二游评论区最有特色的部分
    ironic = [a for a in analyzed if a.sentiment.irony_score >= 0.7
              and len(a.comment.content.strip()) >= min_length]
    ironic.sort(key=lambda a: (-a.sentiment.irony_score, -a.comment.like))
    result["irony"] = [{
        "content": a.comment.content[:300],
        "uname": a.comment.uname,
        "like": a.comment.like,
        "score": round(a.sentiment.normalized, 3),
        "irony": round(a.sentiment.irony_score, 2),
        "hits": a.sentiment.top_terms,
        "explain": a.sentiment.explain(),
        "time": a.comment.datetime_str,
    } for a in ironic[:per_label]]

    # 「褒贬并存」样本：两边都有实质证据，冲突度越高越典型
    mixed = [a for a in analyzed if a.sentiment.mixed
             and len(a.comment.content.strip()) >= min_length]
    mixed.sort(key=lambda a: (-a.sentiment.conflict, -a.comment.like))
    result["mixed"] = [{
        "content": a.comment.content[:300],
        "uname": a.comment.uname,
        "like": a.comment.like,
        "score": round(a.sentiment.normalized, 3),
        "pos_score": round(a.sentiment.pos_score, 3),
        "neg_score": round(a.sentiment.neg_score, 3),
        "conflict": round(a.sentiment.conflict, 2),
        "hits": a.sentiment.top_terms,
        "explain": a.sentiment.explain(),
        "time": a.comment.datetime_str,
    } for a in mixed[:per_label]]

    # 「极端情感」样本：强度最高的那批，不分方向。
    # 这批最能代表社区情绪烈度，也是之前最容易被漏判的一类。
    extreme = [a for a in analyzed if a.sentiment.level == "extreme"
               and len(a.comment.content.strip()) >= min_length]
    extreme.sort(key=lambda a: (-a.sentiment.intensity, -a.comment.like))
    result["extreme"] = [{
        "content": a.comment.content[:300],
        "uname": a.comment.uname,
        "like": a.comment.like,
        "label": a.sentiment.label,
        "score": round(a.sentiment.normalized, 3),
        "intensity": round(a.sentiment.intensity, 2),
        "hits": a.sentiment.top_terms,
        "explain": a.sentiment.explain(),
        "time": a.comment.datetime_str,
    } for a in extreme[:per_label]]
    return result


def top_liked(analyzed: Sequence[AnalyzedComment], top_k: int = 15
              ) -> List[Dict[str, Any]]:
    """高赞评论榜。"""
    picked = sorted(analyzed, key=lambda a: -a.comment.like)[:top_k]
    return [{
        "content": a.comment.content[:300],
        "uname": a.comment.uname,
        "like": a.comment.like,
        "label": a.sentiment.label,
        "score": round(a.sentiment.normalized, 3),
    } for a in picked]


def source_breakdown(analyzed: Sequence[AnalyzedComment]) -> List[Dict[str, Any]]:
    """按来源容器（视频）分组统计。"""
    groups: Dict[str, Dict[str, Any]] = {}
    for a in analyzed:
        key = a.comment.container
        slot = groups.setdefault(key, {
            "container": key, "source": a.comment.source,
            "total": 0, "pos": 0, "neg": 0, "neu": 0, "score_sum": 0.0,
        })
        slot["total"] += 1
        slot[a.sentiment.label] = slot.get(a.sentiment.label, 0) + 1
        slot["score_sum"] += a.sentiment.normalized
    rows = []
    for slot in groups.values():
        total = slot["total"]
        rows.append({
            "container": slot["container"],
            "source": slot["source"],
            "total": total,
            "pos": slot.get("pos", 0),
            "neg": slot.get("neg", 0),
            "neu": slot.get("neu", 0),
            "neg_ratio": _ratio(slot.get("neg", 0), total),
            "avg_score": round(slot["score_sum"] / total, 3) if total else 0.0,
        })
    rows.sort(key=lambda x: -x["total"])
    return rows


def top_terms_by_label(analyzed: Sequence[AnalyzedComment], label: str,
                       top_k: int = 20) -> List[Dict[str, Any]]:
    """某一情绪下最常被命中的黑话词条。"""
    counter: Dict[str, Dict[str, Any]] = {}
    for a in analyzed:
        if a.sentiment.label != label:
            continue
        for hit in a.sentiment.hits:
            if hit.category in ("表情", "颜文字"):
                continue
            slot = counter.setdefault(hit.term, {
                "term": hit.term, "category": hit.category, "count": 0,
            })
            slot["count"] += 1
    return sorted(counter.values(), key=lambda x: -x["count"])[:top_k]
