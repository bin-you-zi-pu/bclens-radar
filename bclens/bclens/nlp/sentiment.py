"""情绪判定引擎。

这是整个组件的核心：把「词典命中」变成「一句人话的情绪结论」，并且结论可解释。

为什么不能只做「命中正词加分、命中负词减分」
--------------------------------------------
因为二游评论区的攻击方式几乎全是**间接**的：

1. **反讽**——「太强了」「赢麻了」「感恩」字面全是褒义，实际是嘲讽。
   词库里 113 条词带 ``irony`` 标记，它们需要走独立的翻转通道。
2. **否定**——「不香」「没意思」「别吹了」，极性要反转。
3. **程度**——「有点拉胯」和「烂到家了」不该同分。
4. **人称翻转**——「我破防了」是共情（偏正面），「你破防了」是攻击（负面）。
   同一个词，指向自己还是指向别人，情绪完全不同。
5. **转折**——「剧情很好，但是数值太膨胀了」，重心在后半句。
6. **重复放大**——「急急急」「哈哈哈哈」，重复本身就是强度信号，
   但同一词条连刷 3 次不该线性翻 3 倍（做边际递减）。

引擎按「分句 → 逐句判定 → 加权聚合」的流程处理，每条结论都保留命中的
具体词条与它对总分的实际贡献，便于人工复核和调参。
"""

from __future__ import annotations

import dataclasses
import math
import re
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .. import config
from ..models import Comment, Hit, SentimentResult
from .constructions import find_constructions
from .lexicon import Lexicon, Match, load_default_lexicon
from .normalize import Normalized, kaomoji_signal, normalize, split_sentences
from .tokenizer import Tokenizer, build_default_tokenizer

# --------------------------------------------------------------------------
# 否定词：出现在情绪词之前会反转极性
# --------------------------------------------------------------------------
NEGATION_WORDS: Set[str] = {
    "不", "没", "没有", "别", "无", "非", "未", "莫", "勿", "甭", "免",
    "不是", "不算", "不再", "不会", "不能", "不要", "不想", "不用", "不该",
    "不会", "不像", "不如", "毫无", "并无", "从不", "从未", "绝不", "远非",
    "谈不上", "算不上", "称不上", "不至于", "哪有", "哪来的", "何来",
}
# 否定作用窗口（字符）：命中词左侧多少个字符内出现否定词才算被否定
NEGATION_WINDOW = 4
# 需要「反向否定」的例外：含否定词素但整体是肯定义的词
NEGATION_EXCEPTIONS: Set[str] = {
    "不错", "不赖", "不亏", "不愧", "不得了", "了不起", "不要脸", "不好意思",
    "忍不住", "绷不住", "看不下去", "不吐不快", "不虚此行", "不亦乐乎",
    "无脑吹", "无敌", "无语", "离谱", "麻了",
}

# 假否定词（false friends）：这些常用词里含否定字，但整体不表否定。
# 不处理的话「**非常**喜欢」会因为里面的「非」被翻转成负面，
# 「**特别**好」会被「别」翻转——实测前者已经真实发生过。
_NEGATION_FALSE_FRIENDS: Tuple[str, ...] = (
    # 非
    "非常", "非但", "非得", "非凡", "非议", "是非", "无非", "除非", "非要",
    # 「而非」是对比连词（A 而非 B），不是否定词。
    # 实测「触碰了冰冷，而非它原本就冰冷」里的「非」把后面的「孤独」翻转成了正面。
    "而非", "而非是",
    # 别
    "特别", "区别", "分别", "别人", "别的", "告别", "性别", "个别", "级别",
    "类别", "识别", "辨别", "识别", "别墅", "别扭",
    # 无
    "无论", "无比", "无限", "无法", "无聊", "无奈", "无疑", "无所谓", "无论",
    "无穷", "无数", "无脑", "无视", "无用",
    # 「无」作构词成分的常见词。实测「无边的冰雪是无边的孤独」里的「无」
    # 被当成否定词，把「孤独」翻转成了正面（+0.68），整句判成正面。
    "无边", "无际", "无尽", "无情", "无心", "无意", "无关", "无意识",
    "无厘头", "无从", "无端", "无妨", "无害", "无益",
    # 未
    "未来", "未知", "未免", "未曾", "未遂",
    # 莫 / 勿 / 甭
    "莫非", "莫名其妙", "莫大", "请勿", "切勿",
)

# --------------------------------------------------------------------------
# 程度副词
# --------------------------------------------------------------------------
DEGREE_UP: Dict[str, float] = {
    "极其": 2.0, "极度": 2.0, "极为": 1.9, "非常": 1.8, "特别": 1.7,
    "超级": 1.8, "超": 1.5, "巨": 1.6, "贼": 1.6, "太": 1.7, "真": 1.35,
    "好": 1.3, "很": 1.5, "挺": 1.25, "蛮": 1.25, "相当": 1.6, "十分": 1.7,
    "格外": 1.7, "尤其": 1.7, "愈发": 1.6, "越来越": 1.6, "过于": 1.7,
    "彻底": 1.8, "完全": 1.8, "根本": 1.7, "简直": 1.8, "纯": 1.6, "属实": 1.5,
    "真的": 1.5, "确实": 1.25, "实在": 1.5, "爆": 1.7, "死死": 1.8,
}
DEGREE_DOWN: Dict[str, float] = {
    "有点": 0.65, "稍微": 0.6, "略": 0.6, "有些": 0.7, "还算": 0.7,
    "勉强": 0.7, "基本": 0.75, "差不多": 0.75, "比较": 0.85, "可能": 0.8,
    "大概": 0.8, "似乎": 0.8, "好像": 0.8, "感觉": 0.9, "或许": 0.8,
}
# 后置程度词（出现在情绪词之后的补语）：词 -> 倍率
DEGREE_POST: Dict[str, float] = {
    "死了": 1.8, "爆了": 1.8, "炸了": 1.8, "麻了": 1.5, "哭了": 1.5,
    "到爆": 1.8, "至极": 2.0, "绝了": 1.8, "到家": 1.7, "得批爆": 1.9,
    "一批": 1.6, "得一批": 1.7, "得很": 1.6, "得不行": 1.7, "得离谱": 1.8,
}

# --------------------------------------------------------------------------
# 转折词：其后的分句权重更高
# --------------------------------------------------------------------------
# 转折词：其后的分句权重更高。
#
# 让步类（虽然/尽管/固然/即使/就算/哪怕/明明）也在这里：它们的共同结构是
# 「承认某点 + 但真正的态度在后面」。「明明很老套，还是把我看哭了」里，
# 前半句是被让掉的次要信息，重心在「还是」之后——不识别的话
# 「老套」(-0.98) 和「优秀」(+1.05) 会互相抵消成中性。
CONTRAST_WORDS = ("但是", "但", "然而", "不过", "可是", "只是", "就是",
                  "可惜", "问题是", "结果", "反而", "偏偏", "唯独",
                  "虽然", "虽说", "尽管", "固然", "即使", "就算", "哪怕",
                  "明明")

# 前置让步标记：它们开启「被让掉的那半句」。
CONCESSIVE_WORDS = ("虽然", "虽说", "尽管", "固然", "即使", "就算", "哪怕", "明明")
# 枢轴词：本身有歧义，只有当前文出现让步标记时才算转折点。
#   「明明很老套，**还是**把我看哭了」→ 让步存在，是转折
#   「挺好的，**还是**我生日」      → 让步不存在，是「仍然」
PIVOT_WORDS = ("还是", "却")
CONTRAST_BOOST = 1.6     # 转折后分句的倍率
CONTRAST_REDUCE = 0.75   # 转折前分句的倍率


def _last_contrast_pos(sentence: str) -> int:
    """返回句内转折点位置，没有则返回 -1。

    取**最后一个**候选：多重转折（「虽然 A 但 B 不过 C」）里最靠后的才是最终态度。
    枢轴词（还是/却）需要让步标记在场才算数，否则「还是我生日」这种
    「仍然」义会被误当成转折，把前半句的正面评价削弱掉。
    """
    positions = []
    for word in CONTRAST_WORDS:
        idx = sentence.rfind(word)
        if idx >= 0:
            positions.append(idx)
    if any(w in sentence for w in CONCESSIVE_WORDS):
        for word in PIVOT_WORDS:
            idx = sentence.rfind(word)
            if idx >= 0:
                positions.append(idx)
    return max(positions) if positions else -1

# --------------------------------------------------------------------------
# 人称
# --------------------------------------------------------------------------
SELF_PRONOUNS = ("我", "自己", "本人", "咱", "老子", "俺", "个人", "我自己")
OTHER_PRONOUNS = ("你", "您", "他", "她", "它", "他们", "她们", "这人", "这种人",
                  "楼上", "楼主", "某些人", "有些人", "这家伙", "那群", "你们")
PRONOUN_WINDOW = 8       # 在命中词左侧多少个字符内找人称

# 语境敏感词：指向自己 ≈ 中性/共情，指向他人 = 攻击
PERSPECTIVE_SENSITIVE: Set[str] = {
    "破防", "破大防", "白嫖", "非酋", "乐子人", "遗老", "牛马", "大冤种",
    "魔怔", "急了", "孝", "典", "小丑", "云玩家", "孝子", "结晶", "纯度",
}
PERSPECTIVE_FLIP = 0.65   # 指向自己时，负面贡献按此比例衰减

# 「假负面」词：字面消极，但在二游语境里说自己时其实表达的是被戳中/共情，
# 属于**正面**情绪（「我破防了」「泪目」「我哭死」）。指向他人时才是攻击。
SELF_FLIP_WORDS: Set[str] = {
    "破防", "破大防", "泪目", "绷不住了", "绷不住", "哭了", "我哭死", "我死了",
    "心疼", "好哭", "意难平", "麻了", "血槽已空", "眼泪不值钱",
}
SELF_FLIP_RATIO = 0.8     # 指向自己时，翻转为正面并乘以此比例

# --------------------------------------------------------------------------
# 域标记词（话题标签）
# --------------------------------------------------------------------------
# 这些词只表示「在聊什么」，本身不含褒贬——极性应当由修饰语承担：
# 「美术**在线**」是夸，「美术**拉胯**」是骂。词库里给它们的 0.5 权重会让
# 「剧情」「建模」这类词凭空加分或减分，所以在此统一清零贡献
# （仍会保留命中记录，供话题统计与解释使用）。
NEUTRAL_DOMAIN_WORDS: Set[str] = {
    "立绘", "建模", "剧情", "演出", "优化", "产能", "玩法", "强度", "运营",
    "策划", "美术", "音乐", "配音", "画风", "文本", "地图", "活动", "版本",
    "卡池", "抽卡", "福利", "质量", "内容", "设计", "体验", "手感", "打击感",
    "数值", "机制", "系统", "界面", "ui", "cv", "国配", "日配", "声优",
    "角色", "武器", "圣遗物", "遗器", "光锥", "命座", "天赋", "技能",
    "主线", "支线", "任务", "副本", "深渊", "周本", "体力", "资源", "联机",
    "帧数", "掉帧", "卡顿", "锁区", "国服", "外服", "测试服", "正式服",
    # ---- 游戏机制/行为术语 ----
    # 这些词在词典里带情绪色（「上火」「破防」「退坑」都是负面词），
    # 但在**机制讨论**里它们只是术语，不代表评论者的态度。
    # 实测这是负面误报的最大来源：42 条误报里至少 10 条栽在这类词上。
    #    「小马本身就比较吃电附着和小庄有点排斥」→「排斥」扣分
    #    「都是连携上火+大招1附着」→「上火」扣分
    #    「我还退坑三个月刚回坑」→「退坑」扣分
    "上火", "附着", "聚怪", "增伤", "减抗", "破盾", "破防机制", "连携",
    "退坑", "回坑", "入坑", "复刻", "满潜", "满命", "满精", "零命",
    "皮套", "复制粘贴", "站位", "出装", "配队", "手法", "轴", "拐",
    "刷本", "肝", "氪", "白嫖", "保底", "歪", "大保底", "小保底",
}

# --------------------------------------------------------------------------
# 反讽
# --------------------------------------------------------------------------
# 字面中性/褒义、实际常作嘲讽的信号词：默认按「疑似负面」处理
IRONY_SIGNAL_STRENGTH = 0.75
# 权重达到这个值的反讽词视为「高置信反讽词」，不会被同句的正面证据降权。
# 这类词（如「感恩戴德」）几乎只用于反讽，不该被当成玩梗。
STRONG_IRONY_WEIGHT = 0.9
# 句中已存在明确负面证据时，反讽词的确定性提升
IRONY_CONFIRM_BOOST = 1.5
# 同一句里出现多个反讽词时互相印证（「太强了…赢麻了…」是很强的阴阳信号）
IRONY_MULTI_BOOST = 1.35

# 反讽倾向**极强**的词：单独出现未必是反讽，但两个以上共现时几乎可以确定是阴阳怪气。
# 与之相对，「yyds」「太香了」虽然也标了 irony（存在反用可能），但主流用法是真夸，
# 若不区分就会把「这立绘太香了，yyds」这种真实好评误判成嘲讽。
IRONY_PRONE: Set[str] = {
    "赢", "赢麻了", "满分", "不愧是你", "世界第一", "遥遥领先", "太强了",
    "封神", "绝了", "好起来了", "典", "典中典", "急", "乐", "绷", "绷不住了",
    "蚌埠住了", "孝", "麻", "串", "阴阳怪气",
}

# --------------------------------------------------------------------------
# B 站常用表情文本 -> (极性, 强度)
# --------------------------------------------------------------------------
EMOTE_TABLE: Dict[str, Tuple[float, float]] = {
    "大笑": (0.6, 0.4), "喜极而泣": (0.6, 0.4), "偷笑": (0.3, 0.4),
    "呲牙": (0.5, 0.35), "打call": (0.7, 0.5), "点赞": (0.7, 0.45),
    "喜欢": (0.7, 0.5), "爱心": (0.75, 0.5), "给心心": (0.7, 0.5),
    "星星眼": (0.7, 0.5), "花痴": (0.7, 0.5), "鼓掌": (0.6, 0.45),
    "大哭": (-0.6, 0.5), "流泪": (-0.5, 0.45), "大哭小蜂": (-0.6, 0.5),
    "灵魂出窍": (-0.4, 0.4), "委屈": (-0.5, 0.45), "难过": (-0.6, 0.5),
    "生气": (-0.7, 0.6), "发怒": (-0.8, 0.7), "咒骂": (-0.7, 0.6),
    "嫌弃": (-0.6, 0.5), "呕": (-0.8, 0.7), "辣眼睛": (-0.6, 0.55),
    "无语": (-0.35, 0.4), "尴尬": (-0.3, 0.35), "思考": (0.0, 0.25),
    "疑惑": (0.0, 0.25), "傲娇": (0.15, 0.3), "doge": (0.2, 0.45),
    "滑稽": (0.15, 0.45), "吃瓜": (0.1, 0.3), "嗑瓜子": (0.1, 0.3),
    "嫌弃脸": (-0.5, 0.45), "蛆音娘_吃惊": (0.0, 0.3), "tv_白眼": (-0.5, 0.45),
    "藏狐": (0.1, 0.3), "妙啊": (0.5, 0.4), "点赞了": (0.6, 0.4),
    "脱单doge": (0.3, 0.35), "热词系列_好活": (0.7, 0.5), "热词系列_知识增加": (0.4, 0.35),
}

# Unicode emoji 的极性表。
# 中文网络语境里 emoji 常与字面情绪相反：「😆」多表尴尬或苦笑而非开心，
# 「🥶」是「冷」（无语/僵住），「🤡」是自嘲或被嘲。实测「消费不起哦😆」
# 这种对价格的不满，态度几乎全在 emoji 上。
EMOJI_TABLE: Dict[str, Tuple[float, float]] = {
    "😆": (-0.35, 0.45), "😅": (-0.35, 0.45), "😰": (-0.6, 0.5),
    "🥶": (-0.55, 0.5), "🤡": (-0.65, 0.6), "💊": (-0.6, 0.55),
    "🤮": (-0.85, 0.7), "😭": (-0.5, 0.5), "😢": (-0.6, 0.5),
    "😡": (-0.8, 0.7), "🤬": (-0.9, 0.8), "😤": (-0.5, 0.55),
    "🙄": (-0.55, 0.5), "😑": (-0.4, 0.45), "😶": (-0.3, 0.4),
    "😂": (0.35, 0.4), "🤣": (0.5, 0.5), "😊": (0.5, 0.45),
    "🥰": (0.7, 0.5), "😍": (0.75, 0.55), "🤩": (0.7, 0.55),
    "👍": (0.6, 0.45), "❤": (0.7, 0.5), "💔": (-0.7, 0.6),
    "🔥": (0.5, 0.45), "✨": (0.4, 0.4), "🎉": (0.6, 0.45),
    "😴": (-0.3, 0.35), "🤔": (0.0, 0.25), "🤯": (0.2, 0.5),
}

# 强度分档：把连续的 intensity 映射成人能读的等级。
# 分级界限来自实测分布：「极端」档主要落在带极端构式的句子
# （「最X」「X到爆」「纯纯的垃圾」），「轻微」档是「有点/还算」这类弱化表达。
INTENSITY_LEVELS: Tuple[Tuple[float, str, str], ...] = (
    (0.70, "extreme", "极端"),
    (0.48, "strong", "强烈"),
    (0.26, "medium", "中等"),
    (0.0, "mild", "轻微"),
)


def intensity_level(value: float) -> str:
    """把强度值映射为等级标识（mild / medium / strong / extreme）。"""
    for threshold, key, _ in INTENSITY_LEVELS:
        if value >= threshold:
            return key
    return "mild"


def intensity_label(value: float) -> str:
    """强度值的中文等级名。"""
    for threshold, _, name in INTENSITY_LEVELS:
        if value >= threshold:
            return name
    return "轻微"


# 共情反应词：评论者被作品打动的**直接反应**。
#
# 关键区分：这类词说的是**观众的反应**，不是剧情内容。所以当句中有第一人称
# 或观看动词时（「我看哭了」「把我看哭了」「让我泪目」），它是很强的正面信号，
# 不该被剧情里的负面词压过去——实测「很俗套…但看到拥抱时被音乐衬托的哭了」
# 就因为「俗套」-0.42 压过「哭了」+0.26 被判成中性。
#
# 反过来，没有第一人称时（「剧情里她哭了」）不加成，避免把剧情描述当评价。
_REACTION_TERMS: Set[str] = {
    "哭了", "看哭", "看哭了", "泪目", "落泪", "流泪", "掉眼泪",
    "破防", "破防了", "绷不住", "绷不住了", "忍不住",
    "感动", "感动了", "被打动", "触动", "触动到",
}
_REACTION_CONTEXT_RE = re.compile(
    r"我|自己|看得|看完|看着|把我看|让我|给我|令人|使人")
REACTION_BOOST = 1.7

# 正文已有词典命中时，表情/emoji 的计权比例。
# 表情在语境里歧义太大（[大哭] 可以是难过也可以是感动），
# 不该和明确的文字评价等权——实测它把「挺好的」的 +0.60 抵消成了 +0.30。
EMOJI_WITH_TEXT_RATIO = 0.35

# 感叹式评价：「真好」「真不错」「真的很棒」。
# 「真」是**显式的主观强调标记**（区别于客观描述），带它的评价词权重更高。
# 实测「遐蝶声配得真好，那种哭声恨不得把所有的委屈都给哭出来」里，
# 「真好」+0.60 被剧情描述词「委屈」-0.36 抵消成了中性。
_EMPHATIC_PRAISE_RE = re.compile(
    r"真(?:是)?(?:好|不错|棒|香|绝|赞|强|行|可以|厉害|优秀|精彩|好听|好看|用心)")
EMPHATIC_PRAISE_BOOST = 1.45


# 影响强度的标点/符号
EXCLAIM_BOOST_PER = 0.06
EXCLAIM_BOOST_MAX = 0.30

# 构式加成：构式是**句法级**证据，比单个词更可靠。
# 「就这？」整句的态度全在这两个字里，权重给低了会被判定成中性。
CONSTRUCTION_BOOST = 1.6

# 混合情绪判定：正负两侧都要有实质证据才算「褒贬并存」。
# 单侧超过这个强度、另一侧也有一定强度时，标记 mixed 并计算冲突度。
MIXED_MIN_SIDE = 0.3

# 领域黑话优先于通用情感词。
# 黑话在特定社区里的极性是确定的（「粥批」就是骂），而通用词（期待、理解、可以）
# 语境依赖强得多——实测把 834 条通用情感词直接接进来，准确率反而从 83% 掉到 77%，
# 因为它们在论述性、设定讨论类评论里大量误触发。所以同句有黑话命中时给通用词降权。
GENERAL_WITH_SLANG_RATIO = 0.55

# 通用情感词在**没有评价语境**时的降权系数（详见 _score_sentence 中的说明）
GENERAL_NO_CONTEXT_RATIO = 0.35

# 哪些类别的通用词**需要**评价语境才计分。
#
# 关键区分：**描述性词汇 vs 评价性词汇**。
#   · 「孤独」「窒息」「心里堵」是**描述状态**的，讲剧情时也会出现，需要语境佐证；
#   · 「烂透了」「垃圾」「精彩」本身就是**评价**，脱离语境也成立，
#     对它们做降权会误伤——实测「烂透了」被降到 -0.30 后直接掉进中性桶。
_DESCRIPTIVE_CATEGORIES: Set[str] = {
    "身体-不适", "感官-负向", "感官-正向", "情绪-唤醒", "认知-不确定", "认知-确定",
}

# 构成「评价语境」的程度/评价副词
_EVAL_DEGREE_RE = re.compile(
    r"太|很|非常|超级|超|真|好|特别|巨|贼|相当|极其|十分|格外|确实|实在|"
    r"这么|那么|有点|不够|蛮|挺|简直|完全|根本|太不")

# 反预期标记：「本来很期待」的意思是**现在已经不期待了**，
# 这类结构里的正面词其实是落空的前景，不该按正面计分。
_COUNTER_EXPECT_RE = re.compile(r"(?:本来|原本|原先|曾经|以前|当初|一开始)")
_COUNTER_EXPECT_WINDOW = 3

# 引号：区分「提及」（mention）与「使用」（use）。
# 「我还知道"闭嘴"」里的「闭嘴」是在**引用**别人的话，不是评论者在骂人；
# 「原来'孤独'是这个意思」同理。落在引号内的命中一律不计分。
_QUOTE_RE = re.compile(
    r"「[^」]{1,60}」|『[^』]{1,60}』|\"[^\"]{1,60}\"|“[^”]{1,60}”|"
    r"'[^']{1,60}'|‘[^’]{1,60}’"
)


def _quote_spans(text: str) -> List[Tuple[int, int]]:
    """返回文本中所有引号区间（含引号本身）。"""
    return [(m.start(), m.end()) for m in _QUOTE_RE.finditer(text)]

_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")

# --------------------------------------------------------------------------
# 反讽词的「字面语境」豁免
# --------------------------------------------------------------------------
# 像「赢」这种词，在「赢麻了」里是反讽，但在「掰手腕赢了我」里就是字面义。
# 实测某个 1244 条的语料里，正是这一处把一句好评（「很强，可以抽」）
# 判成了负面。凡是出现下面这些明确字面搭配的，一律不按反讽计分。
_LITERAL_CONTEXT: Dict[str, re.Pattern] = {
    "赢": re.compile(r"赢(?:了|过|得|下)(?:我|你|他|她|它|谁|比赛|对手|一局|一把|一次|冠军|球)"),
    "典": re.compile(r"(?:经典|典范|词典|庆典|典礼|古典)"),
    "急": re.compile(r"(?:着急|紧急|急诊|急切|急救|急用|心急)"),
    "乐": re.compile(r"(?:音乐|乐器|乐团|娱乐|乐园|欢乐|快乐|乐观)"),
    "麻": re.compile(r"(?:麻烦|芝麻|麻木|麻醉|麻辣)"),
    "孝": re.compile(r"(?:孝顺|孝敬|孝心|孝子贤孙)"),
    "绷": re.compile(r"(?:绷带|紧绷|绷直)"),
    "牛": re.compile(r"(?:牛奶|牛肉|蜗牛|牛角|牛顿)"),
    "6": re.compile(r"^[0-9]{2,}"),
}


class SentimentEngine:
    """黑话情绪判定引擎。

    Parameters
    ----------
    lexicon:
        词典；默认加载内置词库。
    tokenizer:
        分词器；传入时结果会附带 tokens（词云复用，避免重复分词）。
    neutral_threshold:
        归一化得分绝对值低于该值判为中性。
    irony_mode:
        ``"conservative"``（默认）只在句中有其他负面证据时才把反讽词判为贬义；
        ``"aggressive"`` 直接把反讽信号词按负面计。
    """

    def __init__(
        self,
        lexicon: Optional[Lexicon] = None,
        tokenizer: Optional[Tokenizer] = None,
        neutral_threshold: float = config.NEUTRAL_THRESHOLD,
        positive_threshold: Optional[float] = None,
        irony_mode: str = "conservative",
        use_perspective: bool = True,
        use_contrast: bool = True,
        use_constructions: bool = True,
    ) -> None:
        self.lexicon = lexicon if lexicon is not None else load_default_lexicon()
        self.tokenizer = tokenizer
        self.neutral_threshold = neutral_threshold
        # 正阈值以前直接读 config 常量，导致「语料类型预设」无法生效
        self.positive_threshold = (config.POSITIVE_THRESHOLD
                                   if positive_threshold is None
                                   else positive_threshold)
        self.irony_mode = irony_mode
        self.use_perspective = use_perspective
        self.use_contrast = use_contrast
        self.use_constructions = use_constructions
        self._negation_re = re.compile("|".join(
            sorted((re.escape(w) for w in NEGATION_WORDS), key=len, reverse=True)))
        self._degree_re = re.compile("|".join(
            sorted((re.escape(w) for w in list(DEGREE_UP) + list(DEGREE_DOWN)),
                   key=len, reverse=True)))
        self._emote_re = re.compile("|".join(
            sorted((re.escape(w) for w in EMOTE_TABLE), key=len, reverse=True)))

    # ------------------------------------------------------------------
    # 单句判定
    # ------------------------------------------------------------------
    @staticmethod
    def _in_false_friend(text: str, pos: int) -> bool:
        """判断位置 ``pos`` 是否落在「假否定词」内部。

        「非常」「特别」「区别」「未来」这些词含否定字却不表否定，
        不排除的话「非常喜欢」会被判成负面。
        """
        lo = max(0, pos - 4)
        hi = min(len(text), pos + 4)
        window = text[lo:hi]
        offset = pos - lo
        for word in _NEGATION_FALSE_FRIENDS:
            start = window.find(word)
            while start != -1:
                if start <= offset < start + len(word):
                    return True
                start = window.find(word, start + 1)
        return False

    def _negated(self, text: str, start: int, end: int = -1,
                 spans: Sequence[Tuple[int, int]] = ()) -> bool:
        """判断命中词左侧窗口内是否存在**真正起作用**的否定。

        三种情况不算否定：

        * **构词成分**：否定字是别的词的一部分，如「**非**酋」「**无**脑吹」。
          ``spans`` 传入本句所有词典命中的区间，落在其中的否定字会被忽略。
        * **正反问**：「能**不**能消停点」「是**不**是」——A-not-A 疑问格式。
        * **反问句**：「**不**香**吗**」语义上是肯定。
        """
        left_start = max(0, start - NEGATION_WINDOW)
        left = text[left_start:start]
        if not left:
            return False

        for m in self._negation_re.finditer(left):
            abs_pos = left_start + m.start()
            word = m.group(0)

            # 1) 否定字落在某个词典词内部 → 是构词成分，不是否定
            if any(s <= abs_pos and abs_pos + len(word) <= e for s, e in spans):
                continue

            # 2) 假否定词（非常 / 特别 / 未来 …）
            if self._in_false_friend(text, abs_pos):
                continue

            # 2) 正反问：定位否定字，看两侧是否同一个字
            ch_pos = next((abs_pos + i for i, ch in enumerate(word)
                           if ch in "不没"), None)
            if ch_pos is not None and 0 < ch_pos < len(text) - 1:
                if text[ch_pos - 1] == text[ch_pos + 1] \
                        and _CJK_CHAR_RE.match(text[ch_pos - 1] or ""):
                    continue

            # 3) 反问句
            if end >= 0:
                right = text[end:end + 2]
                if "吗" in right or "么" in right:
                    continue

            return True
        return False

    def _degree(self, text: str, match: Match) -> float:
        """计算程度副词倍率（前置 + 后置）。"""
        factor = 1.0
        left = text[max(0, match.start - NEGATION_WINDOW):match.start]
        if left:
            for word in self._degree_re.findall(left):
                if word in DEGREE_UP:
                    factor *= DEGREE_UP[word]
                elif word in DEGREE_DOWN:
                    factor *= DEGREE_DOWN[word]
                break  # 只取最近的一个程度词，避免叠乘爆炸
        right = text[match.end:match.end + 4]
        if right:
            for word, mult in DEGREE_POST.items():
                if right.startswith(word):
                    factor *= mult
                    break
        return min(factor, 3.0)

    def _perspective(self, text: str, start: int):
        """判断命中词指向自己还是他人。返回 ``'self'`` / ``'other'`` / ``None``。"""
        left = text[max(0, start - PRONOUN_WINDOW):start]
        if not left:
            return None
        # 取最近出现的人称
        last_self = max((left.rfind(w) for w in SELF_PRONOUNS), default=-1)
        last_other = max((left.rfind(w) for w in OTHER_PRONOUNS), default=-1)
        if last_self == -1 and last_other == -1:
            return None
        if last_self > last_other:
            return "self"
        if last_other > last_self:
            return "other"
        return None

    def _score_sentence(self, sentence: str, text_offset: int = 0) -> List[Hit]:
        """对单个分句做词典命中与加权，返回 Hit 列表。"""
        matches = self.lexicon.find(sentence)
        if not matches:
            return []

        # 先扫一遍，看看这句有没有「明确的」情绪证据（非反讽词）。
        # 域标记词（剧情/优化/建模…）不算证据——它们本身没有褒贬，
        # 若把它们当成「正面证据」，会反过来压制反讽词的判定。
        def _is_domain(match: Match) -> bool:
            return (match.entry.term in NEUTRAL_DOMAIN_WORDS
                    or match.form in NEUTRAL_DOMAIN_WORDS)

        # 本句是否有领域黑话命中（决定通用情感词是否降权）
        _SLANG_SOURCES = ("negative", "positive", "override", "custom")
        has_slang_hit = any(m.entry.source in _SLANG_SOURCES for m in matches)

        # 本句是否有「评价语境」：域标记词 / 第一人称 / 程度副词
        has_eval_context = (
            any(_is_domain(m) for m in matches)
            or any(p in sentence for p in SELF_PRONOUNS)
            or bool(_EVAL_DEGREE_RE.search(sentence))
        )

        has_explicit_negative = any(
            m.entry.polarity < 0 and not m.entry.irony and not _is_domain(m)
            for m in matches)
        has_explicit_positive = any(
            m.entry.polarity > 0 and not m.entry.irony and not _is_domain(m)
            for m in matches)
        irony_count = sum(1 for m in matches if m.entry.irony)
        # 强制反讽：一句里连用两个以上「反讽倾向极强」的词（太强了…赢麻了…），
        # 且句中没有任何货真价实的正面词 —— 这是非常典型的阴阳怪气句式，
        # 此时即使字面全是褒义也应按反讽处理。
        irony_prone_count = sum(
            1 for m in matches
            if m.entry.term in IRONY_PRONE or m.form in IRONY_PRONE)
        force_irony = (irony_prone_count >= 2 and not has_explicit_positive)

        hits: List[Hit] = []
        seen_count: Dict[str, int] = {}
        # 本句所有命中的区间：供否定判定识别「构词成分」（如「非酋」的「非」）
        spans = [(m.start, m.end) for m in matches]
        # 引号区间：落在其中的命中属于「提及」而非「使用」，不计分
        quotes = _quote_spans(sentence)

        for match in matches:
            # ---- 提及 vs 使用 ----
            if any(qs <= match.start and match.end <= qe for qs, qe in quotes):
                hits.append(Hit(
                    term=match.form, category=match.entry.category,
                    polarity=match.entry.polarity, weight=match.entry.weight,
                    contribution=0.0,
                    start=match.start + text_offset, end=match.end + text_offset,
                    note="位于引号内，属引用而非评论者表达",
                ))
                continue

            entry = match.entry
            polarity = entry.polarity
            weight = entry.weight
            modifier = 1.0
            negated = False
            irony = entry.irony

            # ---- 0. 字面语境豁免 ----
            # 「掰手腕赢了我，很强，可以抽」里的「赢」是字面义，
            # 若按反讽词计分会把一句好评直接判成负面。
            literal = _LITERAL_CONTEXT.get(entry.term)
            if literal is not None and literal.search(sentence):
                hits.append(Hit(
                    term=match.form, category=entry.category, polarity=entry.polarity,
                    weight=entry.weight, contribution=0.0,
                    start=match.start + text_offset, end=match.end + text_offset,
                    irony=False, note="命中了字面搭配，不计情绪",
                ))
                continue

            # ---- 1. 反讽信号词 ----
            if irony and polarity == 0:
                # 字面中性、实际常作嘲讽：按疑似负面处理
                if self.irony_mode == "aggressive":
                    polarity = -1.0
                    base = -weight
                else:
                    base = -IRONY_SIGNAL_STRENGTH * weight
                    if has_explicit_negative:
                        base *= IRONY_CONFIRM_BOOST      # 有负面证据 → 基本确认是嘲讽
                    elif has_explicit_positive and weight < STRONG_IRONY_WEIGHT:
                        # 有正面证据 → 可能只是玩梗，压低嘲讽强度。
                        # 但**高置信反讽词例外**：「感恩戴德」几乎只用于反讽，
                        # 不能因为同句出现「谢谢你」就被当成玩梗——
                        # 实测那样会把它与「谢谢你」抵消成中性。
                        base *= 0.3
            elif irony and polarity > 0:
                # 字面褒义但可能是反讽：先按原极性，若句中有负面证据、
                # 或触发「强制反讽」，则整体翻转为贬义。
                base = polarity * weight
                if (has_explicit_negative or force_irony) and self.irony_mode != "lenient":
                    base = -abs(base) * IRONY_CONFIRM_BOOST
            else:
                base = polarity * weight

            # 多个反讽词同现 → 互相印证，整体嘲讽意味更强
            if irony and irony_count >= 2:
                base *= IRONY_MULTI_BOOST

            # ---- 1.5 域标记词：只记录话题，不贡献情绪分 ----
            if entry.term in NEUTRAL_DOMAIN_WORDS or match.form in NEUTRAL_DOMAIN_WORDS:
                base = 0.0

            # ---- 1.6 反预期：「本来很期待」的意思是现在已经不期待了 ----
            # 这类结构里的正面词其实是**落空的前景**，按正面计分会把
            # 「挺失望的，本来很期待」抵消成中性。
            if base > 0:
                left_ctx = sentence[max(0, match.start - _COUNTER_EXPECT_WINDOW):
                                    match.start]
                if _COUNTER_EXPECT_RE.search(left_ctx):
                    base = 0.0

            # ---- 1.7 通用情感词：需要「评价语境」才算数 ----
            # 通用情感词（失望/孤独/死亡/窒息…）在**描述剧情**时也会出现，
            # 但那时它们不是在表达评论者的态度：「她与死亡为伴」「这种孤独感让人窒息」
            # 讲的是故事，不是评价。区分线索是句中有没有评价语境：
            #   · 域标记词（剧情/优化/立绘…）—— 说明在评价游戏要素
            #   · 第一人称 —— 说明在说自己的感受
            #   · 程度副词（太/很/非常…）—— 说明在做程度评价
            # 三者都没有时，把通用词降权，避免把设定讨论判成情绪。
            if entry.source == "general":
                if has_slang_hit:
                    base *= GENERAL_WITH_SLANG_RATIO
                elif not has_eval_context and entry.category in _DESCRIPTIVE_CATEGORIES:
                    # 只有描述性词汇才需要语境；「烂透了」这类评价词不降权
                    base *= GENERAL_NO_CONTEXT_RATIO

            # ---- 1.8 共情反应词：评论者自己的反应，权重增强 ----
            # 「我看哭了」是观众反应，「剧情里她哭了」是剧情描述，靠第一人称区分。
            if base > 0 and (entry.term in _REACTION_TERMS
                             or match.form in _REACTION_TERMS) \
                    and _REACTION_CONTEXT_RE.search(sentence):
                base *= REACTION_BOOST

            # ---- 1.9 感叹式评价：「真X」是显式主观标记，权重更高 ----
            if base > 0 and _EMPHATIC_PRAISE_RE.search(
                    sentence[max(0, match.start - 2):match.end + 1]):
                base *= EMPHATIC_PRAISE_BOOST

            # ---- 2. 否定 ----
            if match.entry.term not in NEGATION_EXCEPTIONS and \
                    match.form not in NEGATION_EXCEPTIONS:
                if self._negated(sentence, match.start, match.end, spans):
                    negated = True
                    base = -base

            # ---- 3. 程度 ----
            modifier = self._degree(sentence, match)

            # ---- 4. 人称消歧 ----
            if self.use_perspective:
                who = None
                if entry.term in SELF_FLIP_WORDS or entry.term in PERSPECTIVE_SENSITIVE:
                    who = self._perspective(sentence, match.start)
                if who == "self" and entry.term in SELF_FLIP_WORDS and base < 0:
                    # 「我破防了」「泪目」——说自己时是被戳中/共情，属正面情绪
                    base = abs(base) * SELF_FLIP_RATIO
                elif who == "self" and base < 0:
                    modifier *= PERSPECTIVE_FLIP      # 说自己 → 攻击性大幅衰减
                elif who == "other" and base < 0:
                    modifier *= 1.15                  # 指别人 → 稍强

            contribution = base * modifier

            # ---- 5. 重复衰减 ----
            key = entry.term
            count = seen_count.get(key, 0)
            seen_count[key] = count + 1
            if count == 1:
                contribution *= 0.5
            elif count == 2:
                contribution *= 0.3
            elif count >= 3:
                contribution *= 0.12

            hits.append(Hit(
                term=match.form,
                category=entry.category,
                polarity=polarity,
                weight=weight,
                contribution=contribution,
                start=match.start + text_offset,
                end=match.end + text_offset,
                irony=irony,
                negated=negated,
                modifier=modifier,
                note=entry.note[:80],
            ))
        return hits

    # ------------------------------------------------------------------
    # 主入口
    # ------------------------------------------------------------------
    def analyze(self, text: str, normalized: Optional[Normalized] = None,
                with_tokens: bool = False) -> SentimentResult:
        """判定一条文本的情绪。"""
        if text is None:
            text = ""
        norm = normalized if normalized is not None else normalize(text)
        work = norm.text

        result = SentimentResult(text=text)

        # --- 分句 + 逐句判定 ---
        sentences = split_sentences(work) or ([work] if work.strip() else [])
        all_hits: List[Hit] = []
        cursor = 0
        for index, sentence in enumerate(sentences):
            if not sentence:
                continue
            pos = work.find(sentence, cursor)
            if pos < 0:
                pos = cursor
            cursor = pos + len(sentence)
            hits = self._score_sentence(sentence, text_offset=pos)

            # ---- 构式层：不含情感词但携带极性的句式 ----
            # 词典匹配的天花板很低（实测一半以上的评论没有任何词典命中），
            # 而「就这？」「这也叫剧情？」这类态度完全藏在句式里。
            if self.use_constructions:
                ctors = [c for c in find_constructions(sentence)
                         if c.contribution != 0.0]
                if ctors:
                    # 构式**优先于**词典：命中构式时压制与其重叠的词典命中。
                    # 「好玩个屁」里的「好玩」正面必须被「个屁」否掉，
                    # 否则两者相加会把一句骂人的话抵消成中性。
                    #
                    # 整句作用域的构式（排比式反讽）则压制**全句**的词典命中——
                    # 「最纯良最不霸凌最不具攻击性」整句都在阴阳，句末随便一个
                    # 褒义词都不该把反讽抵消回中性。
                    if any(c.scope == "sentence" for c in ctors):
                        hits = []
                    else:
                        spans = [(c.start, c.end) for c in ctors]
                        hits = [h for h in hits
                                if not any(s < (h.end - pos) and (h.start - pos) < e
                                           for s, e in spans)]
                    for ctor in ctors:
                        hits.append(Hit(
                            term=ctor.text,
                            category=f"构式·{ctor.category}",
                            polarity=ctor.polarity,
                            weight=ctor.weight,
                            contribution=ctor.contribution * CONSTRUCTION_BOOST,
                            start=ctor.start + pos,
                            end=ctor.end + pos,
                            note=ctor.meaning,
                        ))

            # 转折加权：按**转折词在句内的位置**判断，而不是按分句。
            #
            # 原来的做法要求整段被切成多个句子（只在 。！？； 处切），
            # 于是「虽然说不上完美，但还是喜欢」这种单句内转折完全走不到这里——
            # 逗号不切句，len(sentences) 恒为 1。
            # 改成看位置后，无论转折发生在句间还是句内都能生效：
            # 转折词**之后**的命中是真实态度（×1.6），**之前**的是被让掉的（×0.75）。
            if self.use_contrast:
                cut = _last_contrast_pos(sentence)
                if cut >= 0:
                    for h in hits:
                        if h.start - pos > cut:
                            h.contribution *= CONTRAST_BOOST
                        else:
                            h.contribution *= CONTRAST_REDUCE
            all_hits.extend(hits)

        # --- 非文本信号 ---
        extra_score = 0.0

        # 表情 [xxx]：始终计入得分；只有在正文没有任何词典命中时，
        # 才把表情本身作为「命中证据」呈现，避免与正文重复计权。
        #
        # 另外：**文字证据优先于表情**。表情在语境里歧义极大——[大哭] 既可能是
        # 难过也可能是感动（「挺好的，还是我生日[大哭]」），如果按字面扣分，
        # 会把句中明确的正面评价抵消掉。所以正文有词典命中时，表情只按
        # EMOJI_WITH_TEXT_RATIO 计权。
        has_lexicon_hits = bool(all_hits)
        face_ratio = EMOJI_WITH_TEXT_RATIO if has_lexicon_hits else 1.0
        for emote in norm.emotes:
            key = emote.strip()
            entry = EMOTE_TABLE.get(key)
            if not entry:
                continue
            polarity, weight = entry
            extra_score += polarity * weight * face_ratio
            if not has_lexicon_hits:
                all_hits.append(Hit(
                    term=f"[{key}]", category="表情", polarity=polarity, weight=weight,
                    contribution=polarity * weight, start=0, end=0,
                    note="正文无词典命中，以表情作为主要依据",
                ))

        # Unicode emoji：中文语境里常与字面相反（😆=苦笑、🥶=无语、🤡=小丑）
        for emoji_run in norm.emojis:
            for em in emoji_run:
                entry = EMOJI_TABLE.get(em)
                if not entry:
                    continue
                polarity, weight = entry
                extra_score += polarity * weight * face_ratio
                if not has_lexicon_hits:
                    all_hits.append(Hit(
                        term=em, category="emoji", polarity=polarity, weight=weight,
                        contribution=polarity * weight, start=0, end=0,
                        note="中文网络语境里的 emoji 常与字面情绪相反",
                    ))

        # 颜文字
        kao_score, _, kao_notes = kaomoji_signal(norm.kaomoji)
        extra_score += kao_score
        for kao in norm.kaomoji[:3]:
            from .normalize import KAOMOJI_TABLE
            entry = KAOMOJI_TABLE.get(kao)
            if entry:
                all_hits.append(Hit(
                    term=kao, category="颜文字", polarity=entry[0], weight=entry[1],
                    contribution=entry[0] * entry[1], start=0, end=0, note=entry[2],
                ))

        # 笑声：纯笑声本身就是轻松语气的信号
        if norm.laugh >= 0.4:
            extra_score += 0.35 * norm.laugh

        # --- 聚合 ---
        lexicon_score = sum(h.contribution for h in all_hits if h.category not in
                            ("表情", "颜文字"))
        score = lexicon_score + extra_score

        # 文本越长，单条情绪越可能被稀释；但对短评不做惩罚
        if len(work) > 60:
            score *= 0.85

        # 感叹号强化
        if norm.exclaim:
            boost = min(EXCLAIM_BOOST_MAX, EXCLAIM_BOOST_PER * norm.exclaim)
            score *= (1.0 + boost)

        result.score = score
        result.hits = all_hits
        result.normalized = math.tanh(score / config.SCORE_SATURATION)

        # 置信度：命中证据的多寡与强度
        evidence = sum(abs(h.contribution) for h in all_hits)
        strong = sum(1 for h in all_hits if abs(h.contribution) >= 0.5)
        result.confidence = min(1.0, 0.25 + 0.2 * strong + 0.15 * math.log1p(evidence))

        # 强度：**独立于极性方向**建模，而不是从归一化得分倒推。
        #
        # 之前的做法是 abs(normalized)*1.2，导致「喜欢」和「很喜欢」的强度
        # 几乎一样（0.36 vs 0.37）——因为两者归一化后都落在低分区，
        # 程度副词的作用被 tanh 压平了。而强度恰恰是用户最关心的维度之一：
        # 「有点喜欢」和「爱到疯狂」必须能分开。
        #
        # 现在的算法看两件事：
        #   peak    —— 命中的最强那个词的权重（含程度副词倍率）
        #   breadth —— 多个词叠加的广度（说三句好话比说一句更强）
        if all_hits:
            peak = max(abs(h.weight * h.modifier) for h in all_hits)
            breadth = min(1.0, sum(abs(h.weight) for h in all_hits) / 3.0)
            result.intensity = min(1.0, peak * 0.72 + breadth * 0.28)
        else:
            result.intensity = 0.0

        # 强度分档（供报告与筛选使用）
        result.level = intensity_level(result.intensity)

        # 反讽概率
        irony_hits = [h for h in all_hits if h.irony]
        if irony_hits:
            base = min(1.0, 0.4 + 0.2 * len(irony_hits))
            if has_negative := any(h.contribution < 0 for h in all_hits):
                base = min(1.0, base + 0.25)
            result.irony_score = base

        # 「褒义构式 + 负面语境」反讽：依据 NTU Irony Corpus 的实际标注结构
        # （1005 条确认反讽中，99.6% 含正面词、83.5% 是褒义词与负面语境并存；
        #  反讽词 Top2 是「好」×572 与「可以再 X」×333）。
        # 实测：加上这一层后，bclens 在该语料上的识别率从 1.6% 提升到 22.8%；
        # 「可以再X」构式几乎不误伤，「好」构式需要负面信号更强才触发。
        praise_neg = 0
        can_again = re.search(r"可以再[\u4e00-\u9fff]{1,3}", work)
        if can_again:
            praise_neg = 0.75
        else:
            # ---- 反问 / 第二人称型反讽 ----
            # 依据：在 Ciron（微博 8766 条、5 级标注）上做正负例对照统计，
            # 区分度最高的片段全部是这一类——「你敢」正例率 13.6% / 负例率
            # 3.4%（差 +10.3pp）、「亏你」+4.1pp、「以为你是」+2.9pp、
            # 「是谁」+3.2pp；且正例含问号 34.1% vs 负例 14.8%。
            # 这与 NTU（Plurk「很好+遭遇」）是**完全不同的句法**，
            # 只按 NTU 调参会在微博域上崩到 2.5% 召回，故两类都要覆盖。
            # 分两档触发：
            #   * **硬触发**：这些片段几乎只用于嘲讽（「你敢」「亏你」「说得好像」），
            #     单独出现即可判反讽；
            #   * **软触发**：本身是普通褒义词（「真好」「真棒」「不愧是」），
            #     **必须配合问号或明确的负面事实**才算反讽。
            # 混在一起会误伤真心夸奖——实测「遐蝶声优配得真好」被「真好」单独
            # 触发、整句压成 −0.35 判负面，而人是当夸奖说的。
            rhet_hard = re.search(
                r"你敢|敢不|不敢|亏你|亏我|你以为|以为你|是谁|为你|笑百步|"
                r"说得好像|怪不得|难怪", work)
            rhet_soft = re.search(
                r"还真是|不愧是|了不起|真棒|真行|真厉害|真好|真牛|"
                r"挺会|很会|可真是", work)
            hao = re.search(r"(?:很|太|真|挺|超|最|非常|還真|还真|也太|可真是)?好"
                            r"(?:的|樣|样|吧|啊|了)?", work)
            strong_neg = re.search(
                r"掛|挂|崩|斷|断|壞|坏|死|炸|失敗|失败|報錯|报错|沒了|没了|只剩|"
                r"虧|亏|賠|赔|封|禁|盜|盗|騙|骗|取消|泡湯|泡汤|黃了|黄了|涼了|凉了|"
                r"翻車|翻车|爛|烂|糟|難吃|难吃|難用|难用|難聽|难听|難受|难受|"
                r"噁心|恶心|無聊|无聊|失望|破財|破财|北七|谷底|掉到", work)
            has_q = ("?" in work) or ("？" in work)
            if rhet_hard and (has_q or strong_neg):
                # 反问标记 + 问号（或负面事实）—— 反问式反讽，强度更高
                praise_neg = 0.7 if has_q else 0.55
            elif rhet_hard:
                praise_neg = 0.45
            elif rhet_soft and (has_q or strong_neg):
                # 软触发必须有反问语气或负面事实托底
                praise_neg = 0.7 if has_q else 0.55
            elif hao and strong_neg and abs(hao.start() - strong_neg.start()) <= 30:
                # 语序**两种都算**：实测 NTU 语料里更常见的是「先述遭遇、再用褒义
                # 词总结」（「餐城挂了，很好」），而不仅仅是「褒义在前」。
                praise_neg = 0.6
        if praise_neg:
            result.irony_score = min(1.0, max(result.irony_score, praise_neg))
            # 反讽成立时把整句的字面褒义压掉。
            # 力度必须够：实测「可以再烂一点，这优化真是绝了」原来压到 -0.05，
            # 仍在负面阈值（-0.15）之内，结论停留在「中性」——反讽识别出来了
            # 却没有影响最终标签，等于白做。这里压到阈值以下。
            result.normalized = min(result.normalized, -0.35)
            result.confidence = max(result.confidence, 0.6)

        # 标签：阈值随强度自适应，且**正负两侧不同**。
        #
        # 情感越强烈，越不该被判成「没有情绪」——「烂透了」「爱死了」这种
        # 明确表态，不该因为归一化后分数不高就消失在中性桶里。
        # 强度越高，中性带越窄（最高收窄到原来的 55%）。
        #
        # 正面阈值比负面低：中文正面评价更含蓄（「感觉可以当c了」），
        # 负面更直白。实测在未参与调参的验证集上，非对称阈值让准确率
        # 61.6%→65.6%、宏F1 0.451→0.532。详见 config 里的说明。
        adaptive = 1.0 - 0.45 * result.intensity
        pos_threshold = self.positive_threshold * adaptive
        neg_threshold = self.neutral_threshold * adaptive
        result.threshold = round(neg_threshold, 4)
        result.pos_threshold = round(pos_threshold, 4)
        if result.normalized > pos_threshold:
            result.label = config.LABEL_POS
        elif result.normalized < -neg_threshold:
            result.label = config.LABEL_NEG
        else:
            result.label = config.LABEL_NEU

        # ---- 混合情绪 ----
        # 「美术在线，剧情拉胯」这类评论两边都有实质证据，
        # 抵消成中性会丢掉「褒贬并存」这个关键信息。这里额外记录冲突度，
        # 报告层可以把它们单独拎出来看。
        pos_side, neg_side = result.pos_score, result.neg_score
        if pos_side > MIXED_MIN_SIDE and neg_side > MIXED_MIN_SIDE:
            result.mixed = True
            result.conflict = round(min(pos_side, neg_side) / max(pos_side, neg_side), 4)

        if with_tokens and self.tokenizer is not None:
            result.tokens = self.tokenizer.cut_for_cloud(work)
        return result

    # ------------------------------------------------------------------
    def analyze_batch(self, texts: Iterable[str],
                      with_tokens: bool = False) -> List[SentimentResult]:
        return [self.analyze(t, with_tokens=with_tokens) for t in texts]

    def analyze_comments(self, comments: Sequence[Comment],
                         with_tokens: bool = True) -> List["AnalyzedComment"]:
        """批量判定评论，返回带结果的 ``AnalyzedComment`` 列表。"""
        from ..models import AnalyzedComment

        out: List[AnalyzedComment] = []
        for comment in comments:
            sentiment = self.analyze(comment.content, with_tokens=with_tokens)
            out.append(AnalyzedComment(
                comment=comment,
                sentiment=sentiment,
                tokens=sentiment.tokens if with_tokens else [],
            ))
        return out

    def explain(self, text: str) -> str:
        """给出人类可读的判定解释，便于调参和人工复核。"""
        result = self.analyze(text)
        label_zh = config.LABEL_NAMES_ZH.get(result.label, result.label)
        lines = [
            f"文本：{text}",
            f"结论：{label_zh}  归一化得分 {result.normalized:+.3f}  "
            f"置信度 {result.confidence:.2f}",
            # 强度此前只用于聚合统计，单条解释里看不到；这里补上
            f"情感强度：{intensity_label(result.intensity)}"
            f"（{result.intensity:.2f}）",
        ]
        if result.irony_score:
            lines.append(f"反讽可能性：{result.irony_score:.2f}")
        if result.hits:
            lines.append("命中证据：")
            for h in sorted(result.hits, key=lambda x: -abs(x.contribution)):
                flags = []
                if h.negated:
                    flags.append("被否定")
                if h.irony:
                    flags.append("反讽词")
                if abs(h.modifier - 1.0) > 1e-6:
                    flags.append(f"×{h.modifier:.2f}")
                suffix = f" [{'、'.join(flags)}]" if flags else ""
                lines.append(f"  · {h.term}（{h.category}）"
                             f"贡献 {h.contribution:+.3f}{suffix}")
        else:
            lines.append("命中证据：无")
        return "\n".join(lines)
