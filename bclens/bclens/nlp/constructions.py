"""评价构式识别：捕捉「不含情感词但携带极性」的中文句式。

为什么需要这一层
----------------
词典匹配的天花板很低。实测一份 1244 条的二游评论语料里，
**56.7% 的评论完全没有命中任何词条**，但其中相当一部分明显带态度：

    「就这？」            —— 没有一个情感词，但轻蔑拉满
    「这也叫剧情？」       —— 反问即否定
    「策划怕不是睡着了」    —— 讽刺，靠「怕不是」这个构式
    「有一说一，确实」      —— 弱认同
    「不是你跟我说这个？」  —— 「不是我说」类反预期结构

这些极性不在词汇层，而在**构式层（construction）**——汉语里一批固定的
框式结构本身就携带评价义。这一层把它们模式化地识别出来，
和词典命中一起送进判定引擎。

设计说明
--------
* 每条构式给出：正则、极性、强度、类别、说明。
* 一律用 ``re.search`` 在**规范化后的文本**上匹配（标点已统一为半角）。
* 与词典命中一样参与最长优先式的「不重复计权」：同一位置命中多条构式时只取强度最高的一条。
* 刻意保持保守：只收那些**脱离语境也基本成立**的构式，不确定的一律不收，
  否则会把中性陈述误判成有情绪。
"""

from __future__ import annotations

import dataclasses
import re
from typing import Dict, Iterable, List, Optional, Sequence, Tuple


@dataclasses.dataclass
class Construction:
    """一条评价构式。

    ``scope`` 决定命中后遮蔽多大范围：

    * ``"span"``（默认）—— 只遮蔽构式自身覆盖的区间。适合「好玩个屁」
      这类局部否定。
    * ``"sentence"`` —— 遮蔽**整句**的词典命中。适合「最纯良最不霸凌最不具攻击性」
      这类整句性的阴阳怪气：它的态度是覆盖全句的，句子里任何单个褒义词
      都不该再独立计分，否则「纯良」的正面会把反讽抵消掉。
    """

    name: str            # 构式名称，如「就这」
    pattern: str         # 正则（在规范化文本上匹配）
    polarity: float      # -1 ~ +1
    weight: float        # 0.2 ~ 1.0
    category: str        # 归类
    meaning: str         # 含义
    note: str = ""       # 消歧说明
    scope: str = "span"  # span | sentence


@dataclasses.dataclass
class ConstructionHit:
    name: str
    text: str            # 实际匹配到的片段
    start: int
    end: int
    polarity: float
    weight: float
    category: str
    meaning: str
    note: str = ""
    scope: str = "span"

    @property
    def contribution(self) -> float:
        return self.polarity * self.weight


# --------------------------------------------------------------------------
# 构式表
# --------------------------------------------------------------------------
# 说明：极性值为「该构式本身表达的倾向」，强度表示语气有多强。
CONSTRUCTIONS: List[Construction] = [
    # ---------------- 轻蔑 / 贬低 ----------------
    Construction("就这", r"就这(?:[?？]|$|吧|啊|么|吗)?", -0.7, 0.7, "轻蔑",
                 "表示「也不过如此」，对内容或能力的贬低"),
    Construction("也就那样", r"(?:也)?就那样|不过如此|不过尔尔|平平无奇", -0.55, 0.6,
                 "贬低", "把对象评价为平庸、没有亮点"),
    Construction("这也叫", r"(?:这|那|它)?也(?:叫|配)(?:是)?", -0.7, 0.7, "质疑",
                 "反问式否定：不认可对方配得上某个称呼。"
                 "注意不含「也算」——「也算明白了」是勉强认同，不是质疑"),
    Construction("什么破", r"什么(?:破|烂|垃圾|鬼|玩意儿)", -0.75, 0.75, "贬斥",
                 "「什么X」构式，直接表达不满与轻蔑"),
    Construction("个头/个屁", r"[\u4e00-\u9fff]{1,4}(?:个头|个屁|个鬼|个毛|个卵)", -0.8, 0.8,
                 "否定", "加在词后表示强烈否定，相当于「根本不存在」"),
    Construction("怕是", r"(?:怕|恐怕)不是|怕不是", -0.35, 0.4, "讽刺",
                 "「怕不是」表推测，常带挖苦；但单纯推测时不应计负面，故权重压低"),
    Construction("真会玩", r"真(?:会|能)(?:玩|整|说|编)", -0.5, 0.6, "讽刺",
                 "表面说「会玩」，实际讽刺做法离谱"),

    # ---------------- 无奈 / 失望 ----------------
    Construction("行吧", r"^(?:行|好|哦|嗯)?吧[。.…]*$|行吧|随便吧|爱咋咋地|无所谓了",
                 -0.45, 0.5, "失望", "消极接受，隐含失望与放弃"),
    Construction("呵呵", r"呵呵+", -0.4, 0.5, "冷笑",
                 "「呵呵」在网络语境中多为冷笑而非真笑。"
                 "**注意不要把「哈哈」算进来**：实测「好古董的比喻哈哈哈」「评论比电影好笑」"
                 "这类真笑被判成负面，而笑声本身在 normalize 里已有独立加分通道"
                 "（laugh 信号），两个机制方向相反会互相抵消；"
                 "「哈哈」用于嘲讽时通常伴随「急了 / 典 / 孝 / 乐」等词，由那些词负责。"),
    Construction("你开心就好", r"你(?:开心|高兴)就好|尊重祝福|祝你开心", -0.5, 0.6, "消极抵抗",
                 "表面祝福，实际是不再争论的疏离表态"),
    Construction("算了", r"算了(?:吧)?|当我没说|不说了", -0.35, 0.45, "失望",
                 "放弃继续讨论，隐含不满"),

    # ---------------- 反问 / 质疑 ----------------
    Construction("独问号", r"^[?？]+$|^[?？]{2,}$", -0.55, 0.55, "质疑",
                 "只有问号，表示质疑或无语"),
    Construction("不是我说", r"不是我说|不是哥们|不是,|不是，", -0.3, 0.45, "反预期",
                 "「不是我说」引出异议，带轻微对立"),
    Construction("你礼貌吗", r"你礼貌吗|合适吗|过分了(?:吧)?|至于吗", -0.5, 0.55, "质疑",
                 "质问对方做法是否得体"),
    Construction("凭什么", r"凭什么|凭啥", -0.55, 0.6, "不满",
                 "对某种安排或待遇的强烈不服"),

    Construction("别X了", r"别(?:吹|杠|洗|叫|闹|扯|装|拉踩|尬黑)(?:了|吧)?", -0.6, 0.6,
                 "制止", "祈使否定：让对方停止某种行为，带对抗性。"
                         "注意不含「别急」——那是安慰，不是对抗"),

    Construction("第一X", r"第[一二三四五六七八九十]?(?:建模|演出|动作|梯队|档位|流水|质量|画面|剧情|美术|音乐)",
                 0.65, 0.65, "夸赞",
                 "「第一建模」表示同类中最强。注意与抢沙发的「第一！」区分——"
                 "后者是中性，所以必须带领域名词才算"),

    # ---------------- 排比式反讽 ----------------
    Construction("极端褒义排比", r"(?:最|超|非常)[\u4e00-\u9fff]{1,3}(?:最|超|非常)[\u4e00-\u9fff]{1,3}",
                 -0.6, 0.65, "反讽",
                 "连用多个极端褒义词（「最纯良最不霸凌最不具备攻击性」）来描述一个"
                 "在语境中明显不符的对象，是典型的排比式阴阳怪气。"
                 "作用域为整句——否则句末的褒义词会把反讽抵消掉",
                 scope="sentence"),

    # ---------------- 认同 / 正向 ----------------
    Construction("有一说一", r"有一说一|说实话|讲道理|客观(?:地)?说|平心而论", 0.15, 0.3,
                 "认同", "引出相对客观的评价，轻微正向（表示愿意认真讨论）"),
    Construction("没有之一", r"(?:绝对|完全|根本)?没有之一", 0.8, 0.7, "最高级",
                 "强调是同类中最好的，最高级褒扬"),
    Construction("不接受反驳", r"不接受(?:反驳|质疑)|毋庸置疑|无可挑剔", 0.75, 0.65,
                 "强肯定", "语气强硬的认可"),
    Construction("无脑冲", r"(?:无脑|闭眼|放心)(?:冲|入|买|抽|上)|直接冲|不亏", 0.75, 0.65,
                 "推荐", "强烈推荐，鼓励他人消费或参与"),
    Construction("杀疯了", r"(?:杀|赢|卷|帅|美|强)疯(?:了|了都)?", 0.8, 0.7, "夸赞",
                 "「X疯了」表示程度极致的褒扬"),
    Construction("封神", r"封神|神作|天花板|顶配|无出其右", 0.85, 0.75, "夸赞",
                 "把对象推到最高水准"),

    # ---------------- 强度补语（需依附于其他证据） ----------------
    Construction("程度补语-强", r"[\u4e00-\u9fff]{1,4}(?:得一批|到爆|到极致|得离谱|得要死|得不行)",
                 0.0, 0.0, "强度", "强化前面的评价强度（不单独表极性）"),
    Construction("程度补语-弱", r"(?:有点|稍微|略微|还算|勉强|基本上?)", 0.0, 0.0, "强度",
                 "弱化后面的评价强度（不单独表极性）"),

    # ---------------- 夸张 / 情绪外溢 ----------------
    Construction("要死了", r"(?:笑|萌|帅|美|可爱|香|急|气|馋)(?:死|哭|疯)我?了?|"
                           r"我不行了|遭不住|顶不住|受不了了|扛不住", 0.0, 0.0, "夸张",
                 "夸张式情绪表达，具体极性取决于前面的词，故不单独计分"),
]

# 编译
_COMPILED: List[Tuple[Construction, re.Pattern]] = [
    (c, re.compile(c.pattern, re.IGNORECASE)) for c in CONSTRUCTIONS
]

# 标点强度信号：仅在这些标点**独立成段或连续出现**时视为态度信号
_PUNCT_RULES: List[Tuple[re.Pattern, float, float, str, str]] = [
    (re.compile(r"[?？]{2,}"), -0.5, 0.5, "强烈质疑", "连续问号：强烈质疑或难以置信"),
    (re.compile(r"。{3,}|\.{3,}|…{2,}"), -0.3, 0.4, "无语", "省略号：无语、尴尬或欲言又止"),
    (re.compile(r"[!！]{3,}"), 0.0, 0.3, "激动", "连续感叹号：情绪激动（方向由上下文决定）"),
]


def find_constructions(text: str, longest_only: bool = True) -> List[ConstructionHit]:
    """在一段文本中查找构式命中。

    Parameters
    ----------
    longest_only:
        同一区间命中多条时只保留权重最高的一条，避免「就这」与「这也叫」重复计权。
    """
    if not text:
        return []

    hits: List[ConstructionHit] = []
    for ctor, pattern in _COMPILED:
        for match in pattern.finditer(text):
            snippet = match.group(0)
            if not snippet.strip():
                continue
            hits.append(ConstructionHit(
                name=ctor.name, text=snippet, start=match.start(), end=match.end(),
                polarity=ctor.polarity, weight=ctor.weight, category=ctor.category,
                meaning=ctor.meaning, note=ctor.note, scope=ctor.scope,
            ))

    # 标点信号
    for pattern, polarity, weight, category, meaning in _PUNCT_RULES:
        for match in pattern.finditer(text):
            hits.append(ConstructionHit(
                name="标点", text=match.group(0), start=match.start(), end=match.end(),
                polarity=polarity, weight=weight, category=category, meaning=meaning,
            ))

    if not longest_only or len(hits) <= 1:
        return hits

    # 重叠消解：按起点升序、强度降序取贪婪不重叠
    hits.sort(key=lambda h: (h.start, -abs(h.contribution), -(h.end - h.start)))
    out: List[ConstructionHit] = []
    last_end = -1
    for hit in hits:
        if hit.start >= last_end:
            out.append(hit)
            last_end = hit.end
    return out


def construction_stats() -> Dict[str, int]:
    """按类别统计构式数量（供文档与自检使用）。"""
    stats: Dict[str, int] = {}
    for ctor in CONSTRUCTIONS:
        stats[ctor.category] = stats.get(ctor.category, 0) + 1
    return stats


def explain_hit(hit: ConstructionHit) -> str:
    return f"{hit.text}（{hit.name}·{hit.category} {hit.contribution:+.2f}）"
