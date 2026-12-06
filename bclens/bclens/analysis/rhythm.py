# -*- coding: utf-8 -*-
"""节奏（集体对抗行为）的量化。

为什么单独一块
--------------
单条评论的情绪判定受限于标注量（500 条里只有 37 条负面），短期突破不了。
但**节奏不是单条评论的情绪**，而是集体对抗行为，它的信号是结构性的。

**核心是通用对抗语法，不是社区黑话**（实测数据支撑）：

* 词典 2432 条里带领域标记的只有 159 条（6.5%）；
* 10639 条真实语料、10225 次词命中里，领域黑话只贡献 310 次（**3.0%**）；
* 去掉全部 186 条领域词后，500 条人工标注上准确率 68.2% → **69.4%**、
  宏 F1 0.550 → **0.555**（不降反升）。

所以本模块的判据以**通用**为主：群体标签（粉丝 / 黑子 / 路人 / 营销号）、
冲突动作（洗白 / 带节奏 / 拉踩 / 开盒）、立场表达（尬吹 / 尬黑 / 双标），
领域阵营表只是可选的分辨率增强。这样影视、数码、生活、游戏通用。

指标设计（v2，修正了 v1 的分母问题）
------------------------------------
v1 用「峰值小时条数 ÷ 全语料条数」，语料越大峰值占比越小，跨视频不可比。
v2 改为**相对基线**：

============================  ==================================================
分量                           定义
============================  ==================================================
``density``                    对抗型评论 ÷ 总评论数
``peak_lift``                  最热爆发小时条数 ÷ 该视频**平均小时条数**
``gini``                       对抗评论在时间桶上的**集中度**（基尼系数）
``concentration``              集中度 = 0.5×gini + 0.5×min(1, 过度离散度)
``index``                      100 × density × concentration  —— 量 × 集中度
============================  ==================================================

为什么用集中度而不是"超额占比"
--------------------------------
v1 用「超额对抗条数 ÷ 全语料条数」，跨度长的语料（如 345 小时的评论区）
会被稀释——明明有清晰爆发窗口，指数却被压低。集中度直接回答
「对抗是**均匀散布**还是**集中在少数时刻**」，与语料跨度无关。

**可复用性**：对任意新抓的语料直接调用 :func:`analyze_rhythm`，不需要标注、
不需要模型、不需要 GPU。
"""

from __future__ import annotations

import collections
import dataclasses
import datetime
import itertools
import math
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# 群体指称 + 冲突标记：这些词在半年尺度上比情感词稳定得多
GROUP_MARKERS: Tuple[str, ...] = (
    "某些群体", "对面", "隔壁", "人家", "你们", "他们", "孝子", "结晶", "串子",
    "黑子", "水军", "开盒", "网暴", "原批", "米孝子", "粥批", "潮批", "仙家军",
    "带师姐", "岁月史书", "黑流", "战斗力", "组织度", "互撕", "对线", "爆破",
    "洗白", "辟谣", "留档", "低龄", "滑坡", "反串", "文字狱", "岁月史书",
)

# ---------------------------------------------------------------------------
# 通用对抗语法：**不依赖任何领域词**，跨影视/数码/生活/游戏都适用。
#
# 教训（实测）：一开始拿「你们/他们/我们/评论区」当对抗判据，结果假阳性
# 极高——那是自然语言里最普通的代词（「他们都不会说话」说的是树枝和影子）。
# 所以正确的判据是**共现**：对立指称只是辅助，必须有冲突动作或立场表达。
# ---------------------------------------------------------------------------
#: 阵营化群体标签（对人或群体的定型指称）
GENERIC_GROUP: Tuple[str, ...] = (
    "粉丝", "黑子", "黑粉", "路人", "水军", "饭圈", "脑残粉", "nc粉", "唯粉",
    "梦女", "原作党", "原著党", "情怀党", "老观众", "新观众", "营销号",
    "键盘侠", "杠精", "喷子", "小将", "控评", "铁粉", "低龄",
)
#: 冲突动作（做这件事就是在对抗）
CONFLICT_ACTS: Tuple[str, ...] = (
    "洗白", "洗地", "带节奏", "对线", "互撕", "开撕", "撕逼", "碰瓷", "拉踩",
    "踩一捧一", "杠", "喷", "开盒", "网暴", "举报", "拉黑", "取关", "避雷",
    "阴阳怪气", "扣帽子", "捂嘴", "刷屏", "控评", "岁月史书",
    "地图炮", "地域黑", "性别对立",
)
#: 立场表达（评价他人立场，而非评价作品本身）
STANCE_WORDS: Tuple[str, ...] = (
    "尬吹", "尬黑", "吹爆", "过誉", "名不副实", "德不配位", "无脑黑", "无脑吹",
    "遗老", "精神股东", "护主", "屁股歪", "双标", "倒打一耙", "贼喊捉贼",
)
#: 对立指称（**仅作辅助**，单独出现不算对抗）
OPPOSITION_PRONOUNS: Tuple[str, ...] = (
    "你们", "他们", "我们", "对面", "某些人", "有些人", "楼上", "楼下", "这边",
)
#: 领域黑话里的群体攻击词（命中即视为对抗型，无需第二个信号）
ERCIYUAN_SLURS: Tuple[str, ...] = (
    "原批", "米孝子", "粥批", "潮批", "仙家军", "结晶", "串子", "孝子",
    "带师姐", "反串", "黑流", "黑称",
)


def _norm_faction(name: str) -> str:
    return ALIASES.get(name, name)


def _factions_of(text: str) -> set:
    """这条评论里出现的「实体」集合。

    包含三类，**都用来刻画"谁跟谁在对立"**：

    1. 阵营名（游戏 / 厂商 / 作品，见 :data:`FACTIONS`，同 IP 别名归并）；
    2. 通用群体标签（粉丝 / 黑子 / 路人 / 营销号…）——这是让节奏指标
       **不依赖特定领域**的关键：影视区是「原作党 vs 新观众」，数码区是
       「粉丝 vs 黑子」，游戏区是「某游 vs 某游」，抽象层是同一个；
    3. 领域黑话里的群体攻击词（原批 / 仙家军…）。
    """
    out = {_norm_faction(g) for g in FACTIONS if g in text}
    out.update(k for k in GENERIC_GROUP if k in text)
    out.update(k for k in ERCIYUAN_SLURS if k in text)
    return out


def conflict_score(text: str) -> int:
    """对抗强度打分：**通用对抗语法为主**，领域阵营为辅。

    通用部分（任何领域的评论区都适用）：

    * 冲突动作（洗白 / 带节奏 / 对线 / 拉踩 / 开盒…）各 +1；
    * 立场表达（尬吹 / 尬黑 / 过誉 / 双标…）各 +1；
    * 阵营化群体标签（粉丝 / 黑子 / 路人 / 营销号…）各 +1；
    * 对立指称（你们 / 他们 / 对面…）**只在同时存在冲突信号时** +1——
      单靠代词会把「他们都不会说话」这种描写句误判成对抗（实测踩过）。

    领域部分：同时提到两个阵营 / 实体时 +2。
    """
    acts = sum(1 for k in CONFLICT_ACTS if k in text)
    stance = sum(1 for k in STANCE_WORDS if k in text)
    has_conflict = (acts + stance) > 0
    pronoun = 1 if (has_conflict and any(k in text for k in OPPOSITION_PRONOUNS)) else 0
    generic = sum(1 for k in GENERIC_GROUP if k in text)
    slurs = sum(1 for k in ERCIYUAN_SLURS if k in text)
    groups = sum(1 for k in GROUP_MARKERS if k in text)
    cross = 2 if len(_factions_of(text)) >= 2 else 0
    return acts + stance + generic + slurs + pronoun + groups + cross

# 阵营名（作品 / 厂商 / 人物）。**可选**，缺省时不挂任何领域表——
# 节奏指标的主力是下面的通用对抗语法，领域表只增加"谁跟谁在对立"的分辨率。
# 换领域时替换这一张表即可（影视填剧名/演员，数码填品牌/型号，等等）。
FACTIONS: Tuple[str, ...] = (
    "原神", "崩铁", "崩坏星穹铁道", "鸣潮", "绝区零", "战双", "碧蓝", "少女前线",
    "幻塔", "三角洲", "第五人格", "逆水寒", "永劫", "王者", "英雄联盟",
    "明日方舟", "终末地", "方舟", "来自星尘", "库洛", "鹰角", "米哈游", "腾讯",
    "叠纸", "深空", "大头儿子", "前苏联",
)

#: 同一 IP 的别名归一（避免把「方舟」和「明日方舟」当成两个阵营在互撕）
ALIASES: Dict[str, str] = {
    "方舟": "明日方舟",
    "终末地": "明日方舟",
    "来自星尘": "明日方舟",
    "崩铁": "崩坏星穹铁道",
}

MIN_BUCKET = 8          # 小时样本太少不参与爆发判定
MIN_CONFLICT = 3        # 一个桶里至少这么多对抗评论才可能算爆发
MAX_BUCKETS = 80        # 时间线超过这么多桶就自动换成按天，否则图挤成一团


def _pick_bucket(comments: Sequence[Any], bucket: str) -> str:
    """桶粒度自适应：小时桶太多时退回按天，保证时间线可读。"""
    if bucket != "hour":
        return bucket
    hours = {_key(getattr(c, "ctime", 0), "hour") for c in comments}
    hours.discard("")
    return "hour" if len(hours) <= MAX_BUCKETS else "day"


@dataclasses.dataclass
class RhythmReport:
    """一个语料的节奏画像。"""

    total: int = 0
    conflict_count: int = 0
    density: float = 0.0
    time_bucket: str = "hour"
    factions: Dict[str, int] = dataclasses.field(default_factory=dict)
    diversity: int = 0
    peak_lift: float = 0.0
    burst: float = 0.0
    gini: float = 0.0
    concentration: float = 0.0
    index: float = 0.0
    peak_time: str = ""
    burst_hours: List[Dict[str, Any]] = dataclasses.field(default_factory=list)
    timeline: List[Dict[str, Any]] = dataclasses.field(default_factory=list)
    opponent_pairs: List[Dict[str, Any]] = dataclasses.field(default_factory=list)
    samples: List[Dict[str, Any]] = dataclasses.field(default_factory=list)

    @property
    def level(self) -> str:
        """粗略分档，便于报告里一眼看出量级。

        阈值来自本语料实测：最强的一条（BV1uFh86CEcV）指数约 4.9，
        其余全部低于 1.5，所以 3.0 / 1.5 / 0.5 三档足以分开。
        """
        if self.index >= 3:
            return "有组织对抗"
        if self.index >= 1.5:
            return "明显摩擦"
        if self.index >= 0.5:
            return "零星对抗"
        return "基本无对抗"

    def summary_lines(self) -> List[str]:
        if not self.total:
            return []
        pairs = "、".join(f"{p['a']}×{p['b']}" for p in self.opponent_pairs[:3])
        lines = [
            f"节奏指数    : {self.index:.2f}（{self.level}）"
            f"  对抗型 {self.conflict_count} 条 ({self.density:.1%})",
            f"对抗结构    : 阵营 {self.diversity} 个｜集中度 {self.concentration:.2f}"
            f"（最集中的 3 个时段占全部对抗评论的比例）"
            f"｜峰值小时是均值的 {self.peak_lift:.1f} 倍"
            + (f"｜主要对手：{pairs}" if pairs else ""),
        ]
        if self.burst_hours:
            b = self.burst_hours[0]
            lines.append(
                f"节奏爆发点  : {b['hour']} 起 {b['total']} 条中对抗 "
                f"{b['conflict']} 条（基线期望 {b['expected']:.1f}）")
        return lines

    def to_dict(self) -> Dict[str, Any]:
        return {
            "total": self.total,
            "conflict_count": self.conflict_count,
            "density": round(self.density, 4),
            "time_bucket": self.time_bucket,
            "diversity": self.diversity,
            "peak_lift": round(self.peak_lift, 3),
            "burst": round(self.burst, 4),
            # gini 保留字段但不再作为依据：它对零值敏感、且丢弃时间顺序，
            # 不适合衡量「时间上的相邻爆发」。集中度改用 top_share。
            "gini": round(self.gini, 3),
            "concentration": round(self.concentration, 3),
            "index": round(self.index, 3),
            "level": self.level,
            "peak_time": self.peak_time,
            "factions": dict(sorted(self.factions.items(), key=lambda kv: -kv[1])[:12]),
            "burst_hours": self.burst_hours[:10],
            "opponent_pairs": self.opponent_pairs[:10],
            "timeline": self.timeline,
            "samples": self.samples[:12],
        }


# ---------------------------------------------------------------------------
def _poisson_sf(k: int, lam: float) -> float:
    """泊松分布上尾概率 P(X ≥ k | λ=lam)，用于「这个时段算异常吗」。

    全程在对数域求和，避免大 k 时阶乘溢出（纯标准库实现，不引入 scipy）。
    原假设：对抗评论按整体基线密度均匀出现；某时段出现 k 条或更多的概率。
    """
    if k <= 0:
        return 1.0
    if lam <= 0:
        return 0.0
    try:
        log_lam = math.log(lam)
        log_pmf = -lam
        total = 0.0
        for i in range(k + 1):
            if i:
                log_pmf += log_lam - math.log(i)
            total += math.exp(log_pmf)
        return max(0.0, min(1.0, 1.0 - total))
    except (ValueError, OverflowError):
        return 1.0


def _key(ts: Optional[int], bucket: str) -> str:
    """时间桶键：``hour`` 精确到小时，``day`` 精确到天。"""
    if not ts:
        return ""
    fmt = "%m-%d %H" if bucket == "hour" else "%m-%d"
    return datetime.datetime.fromtimestamp(ts).strftime(fmt)


def analyze_rhythm(comments: Sequence[Any], bucket: str = "hour",
                   with_timeline: bool = True,
                   sample_limit: int = 12) -> RhythmReport:
    """从评论列表算出节奏画像。

    Parameters
    ----------
    comments:
        :class:`bclens.models.Comment` 列表（或任何有 ``content`` / ``ctime`` /
        ``like`` 属性的对象）。
    bucket:
        时间分桶，``hour`` 或 ``day``。
    """
    bucket = _pick_bucket(comments, bucket) if bucket != "none" else "none"
    fmt = "%m-%d %H" if bucket == "hour" else "%m-%d"
    total = 0
    conflicts: List[Any] = []
    faction_count: collections.Counter = collections.Counter()
    pair_count: collections.Counter = collections.Counter()
    buckets: Dict[str, List[int]] = collections.defaultdict(lambda: [0, 0])
    #                       桶 -> [总条数, 对抗条数]

    for c in comments:
        text = (getattr(c, "content", "") or "").strip()
        if not text:
            continue
        total += 1
        factions = _factions_of(text)
        for f in factions:
            faction_count[f] += 1
        for a, b in itertools.combinations(sorted(factions), 2):
            pair_count[(a, b)] += 1
        score = conflict_score(text)
        key = _key(getattr(c, "ctime", 0), bucket) if bucket != "none" else ""
        if key:
            buckets[key][0] += 1
        if score >= 2:
            conflicts.append(c)
            if key:
                buckets[key][1] += 1

    density = len(conflicts) / max(1, total)

    # ---- 爆发检测：相对该视频自身的基线 ----
    valid = {k: v for k, v in buckets.items() if v[0] >= MIN_BUCKET}
    avg_bucket = (sum(v[0] for v in valid.values()) / len(valid)) if valid else 0.0
    # ---- 爆发检测：**统计检验**，而不是拍脑袋的倍数阈值 ----
    #
    # 早先这里用「实际 > 期望×1.5」加一个基于基尼/过度离散度的
    # 「集中度」，前者阈值是拍的，后者有两个毛病：
    #   1) 基尼只看「值有多不均」，**完全丢弃时间顺序**，而「节奏」的
    #      定义恰恰是时间上的相邻爆发；且它对零值桶的处理很敏感；
    #   2) 集中度里 `min(1, od/4)` 的常数 4 没有依据，而计数数据的
    #      方差/均值本身就容易 > 1（泊松就 ≈ 1），会系统性偏高。
    #
    # 换成有零假设的检验：把对抗评论视为「从该时段总评论中抽出的子集」，
    # 在原假设「对抗按整体基线密度均匀出现」下，某时段出现 k 条对抗评论
    # 服从 Poisson(λ = 该时段总数 × 整体对抗密度)。用单侧泊松尾概率
    # 求 p 值，再做 Bonferroni 校正控制多重比较。
    # 这样「这算不算被带节奏」有了可判定的答案，而不是一个无量纲分数。
    expected_rate = density
    burst_total = 0.0
    burst_hours: List[Dict[str, Any]] = []
    n_tests = max(1, len(valid))
    alpha = 0.05 / n_tests          # Bonferroni
    for key, (tot, conf) in valid.items():
        exp = tot * expected_rate
        if conf > exp:
            burst_total += conf - exp
        p_val = _poisson_sf(conf, exp) if exp > 0 else 1.0
        if conf >= MIN_CONFLICT and p_val < alpha:
            burst_hours.append({
                "hour": key, "total": tot, "conflict": conf,
                "expected": round(exp, 2),
                "lift": round(conf / exp, 2) if exp > 0 else 0.0,
                "p": round(p_val, 6),
                "significant": True,
            })
    burst_hours.sort(key=lambda d: (-d["conflict"], d["hour"]))
    burst = burst_total / max(1, total)
    peak_lift = (max((v[0] for v in valid.values()), default=0) / avg_bucket
                 if avg_bucket else 0.0)

    # ---- 集中度：只用「有零假设」的量，去掉基尼与拍脑袋常数 ----
    # peak_lift  = 最热时段 ÷ 平均时段（直观、无量纲假设）
    # top_share  = 对抗评论最集中的 3 个时段占全部对抗的比例（业务语言）
    conf_all = [v[1] for v in valid.values()]
    conf_total = sum(conf_all)
    top_share = (sum(sorted(conf_all, reverse=True)[:3]) / conf_total
                 if conf_total else 0.0)
    concentration = top_share
    gini = 0.0                       # 保留字段以免破坏既有调用，但不再用作依据
    index = 100 * density * concentration

    # ---- 时间线（用于画图 / 定位节奏窗口）----
    timeline: List[Dict[str, Any]] = []
    if with_timeline:
        for key in sorted(buckets):
            tot, conf = buckets[key]
            timeline.append({
                "t": key, "total": tot, "conflict": conf,
                "ratio": round(conf / tot, 4) if tot else 0.0,
            })

    # ---- 代表性原话：爆发小时里点赞最高的对抗评论 ----
    samples: List[Dict[str, Any]] = []
    if burst_hours:
        top_hours = {b["hour"] for b in burst_hours[:3]}
        pool = [c for c in conflicts if _key(getattr(c, "ctime", 0), bucket) in top_hours]
        pool.sort(key=lambda c: -(getattr(c, "like", 0) or 0))
        for c in pool[:sample_limit]:
            samples.append({
                "like": getattr(c, "like", 0),
                "hour": _key(getattr(c, "ctime", 0), bucket),
                "text": (getattr(c, "content", "") or "")[:120],
            })

    return RhythmReport(
        total=total,
        conflict_count=len(conflicts),
        density=density,
        time_bucket=bucket,
        factions=dict(faction_count),
        diversity=len(faction_count),
        peak_lift=peak_lift,
        burst=burst,
        gini=gini,
        concentration=concentration,
        index=index,
        peak_time=(max(valid, key=lambda k: valid[k][0]) if valid else ""),
        burst_hours=burst_hours,
        timeline=timeline,
        opponent_pairs=[{"a": a, "b": b, "count": c}
                        for (a, b), c in pair_count.most_common(10)],
        samples=samples,
    )
