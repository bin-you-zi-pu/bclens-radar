"""文本规范化。

把一条原始评论整理成「适合分词与情绪判定」的形式，同时把表情、颜文字、笑声、
标点强度等**非文本情感信号**单独抽出来——这些信号在 B 站评论区里往往比正文更直白
（一个 ``[大笑]`` 或 ``哈哈哈哈`` 就能定性）。

规范化流水线
------------
1. NFKC 归一化（全角字母数字 → 半角）
2. 剔除零宽字符与控制字符
3. 抽出 URL、``@某人``、``[表情]``、颜文字
4. 繁体 → 简体（内置常用映射；若装了 ``opencc`` 会优先使用）
5. 压缩「哈哈哈哈」这类超长重复，并记录强度
6. 统计感叹号 / 问号数量，作为语气强度信号
"""

from __future__ import annotations

import dataclasses
import re
import unicodedata
from typing import Dict, List, Optional, Tuple

# --------------------------------------------------------------------------
# 正则
# --------------------------------------------------------------------------
_URL_RE = re.compile(r"(?:https?://|www\.)[^\s，。！？、；：\"'）】]+|b23\.tv/[A-Za-z0-9]+")
_AT_RE = re.compile(r"@([\w\-\u4e00-\u9fff]{1,24})")
_EMOTE_RE = re.compile(r"\[([^\[\]]{1,14})\]")
_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff\u2060]")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# 三个及以上连续相同字符
_REPEAT_RE = re.compile(r"(.)\1{2,}", re.DOTALL)
# 纯 emoji（按码位范围粗筛）
_EMOJI_RE = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF"
    "\U00002190-\U000021FF\U00002B00-\U00002BFF\uFE0F\u20E3]+"
)

# --------------------------------------------------------------------------
# 颜文字 → (情感极性, 强度, 含义)
# --------------------------------------------------------------------------
KAOMOJI_TABLE: Dict[str, Tuple[float, float, str]] = {
    "(=・ω・=)": (0.6, 0.5, "可爱/友善"),
    "(=^･ω･^=)": (0.6, 0.5, "可爱/友善"),
    "(๑•̀ㅂ•́)و": (0.7, 0.6, "加油/干劲"),
    "(๑•̀ㅂ•́)و✧": (0.7, 0.6, "加油/干劲"),
    "(╯°□°）╯": (-0.7, 0.7, "掀桌/愤怒"),
    "(╯‵□′)╯": (-0.7, 0.7, "掀桌/愤怒"),
    "( ・_・)": (0.0, 0.3, "无语"),
    "(・_・;)": (-0.2, 0.3, "尴尬"),
    "(；一_一)": (-0.3, 0.3, "无语/怀疑"),
    "(´；ω；`)": (-0.7, 0.7, "哭泣/难过"),
    "(;´Д`)": (-0.6, 0.6, "崩溃/难受"),
    "(T_T)": (-0.7, 0.6, "哭泣"),
    "(Ｔ▽Ｔ)": (-0.5, 0.5, "哭笑不得"),
    "orz": (-0.5, 0.5, "失意/跪了"),
    "OTZ": (-0.5, 0.5, "失意/跪了"),
    "or2": (-0.4, 0.4, "失意"),
    "QWQ": (-0.5, 0.5, "委屈"),
    "QwQ": (-0.5, 0.5, "委屈"),
    "qwq": (-0.5, 0.5, "委屈"),
    "QAQ": (-0.5, 0.5, "委屈/哭"),
    "TAT": (-0.6, 0.5, "哭泣"),
    "OvO": (0.4, 0.4, "卖萌"),
    "ovo": (0.4, 0.4, "卖萌"),
    "OwO": (0.4, 0.4, "卖萌"),
    "awa": (0.4, 0.4, "卖萌"),
    "(๑´ω`๑)": (0.6, 0.5, "可爱"),
    "(ಡωಡ)": (0.3, 0.5, "偷笑/滑稽"),
    "(￣▽￣)": (0.5, 0.4, "得意/开心"),
    "(￣ε(#￣)": (-0.5, 0.6, "挨打/吐槽"),
    "→_→": (0.1, 0.4, "斜眼/暗示"),
    "←_←": (0.1, 0.4, "斜眼/暗示"),
    "→ →": (0.1, 0.3, "暗示"),
    "(๑•̀ㅂ•́)": (0.6, 0.5, "干劲"),
    "Σ(っ°Д°;)っ": (-0.3, 0.6, "震惊"),
    "(°Д°)": (-0.2, 0.6, "震惊"),
    "(#`O′)": (-0.7, 0.7, "愤怒"),
    "┑(￣Д￣)┍": (-0.4, 0.4, "无奈/摊手"),
    "¯\\_(ツ)_/¯": (-0.2, 0.4, "无奈"),
    "(╬￣皿￣)": (-0.8, 0.8, "暴怒"),
    "(*/ω＼*)": (0.5, 0.4, "害羞"),
    "(/ω＼)": (0.5, 0.4, "害羞"),
}

# 笑声 / 大笑类
_LAUGH_PATTERNS = [
    (re.compile(r"[哈hH]{4,}"), 0.5),
    (re.compile(r"233+"), 0.5),
    (re.compile(r"[嘿嘻]{3,}"), 0.4),
    (re.compile(r"[呵]{3,}"), -0.3),   # 呵呵呵呵 常含讽刺
    (re.compile(r"hhh+", re.IGNORECASE), 0.4),
]

# --------------------------------------------------------------------------
# 繁简映射（只收社区高频字，足够覆盖评论区；完整转换建议装 opencc）
# --------------------------------------------------------------------------
_TRAD_TO_SIMP = {
    "這": "这", "說": "说", "麼": "么", "嗎": "吗", "樣": "样", "對": "对",
    "個": "个", "們": "们", "來": "来", "時": "时", "過": "过", "還": "还",
    "開": "开", "會": "会", "實": "实", "現": "现", "發": "发", "長": "长",
    "點": "点", "種": "种", "為": "为", "產": "产", "動": "动", "頭": "头",
    "見": "见", "聽": "听", "覺": "觉", "讓": "让", "從": "从", "經": "经",
    "給": "给", "無": "无", "買": "买", "賣": "卖", "錢": "钱", "價": "价",
    "體": "体", "驗": "验", "戲": "戏", "遊": "游", "樂": "乐", "電": "电",
    "腦": "脑", "網": "网", "絡": "络", "視": "视", "頻": "频", "號": "号",
    "畫": "画", "聲": "声", "優": "优", "質": "质", "數": "数", "據": "据",
    "團": "团", "隊": "队", "員": "员", "級": "级", "類": "类", "種": "种",
    "麼": "么", "幾": "几", "張": "张", "強": "强", "總": "总", "結": "结",
    "節": "节", "氣": "气", "場": "场", "區": "区", "國": "国", "學": "学",
    "師": "师", "醫": "医", "藥": "药", "車": "车", "機": "机", "飛": "飞",
    "馬": "马", "鳥": "鸟", "魚": "鱼", "龍": "龙", "鳳": "凤", "貓": "猫",
    "狗": "狗", "豬": "猪", "雞": "鸡", "鴨": "鸭", "鵝": "鹅", "蟲": "虫",
    "樹": "树", "葉": "叶", "花": "花", "雲": "云", "風": "风", "雨": "雨",
    "雪": "雪", "陽": "阳", "陰": "阴", "燈": "灯", "燭": "烛", "劍": "剑",
    "槍": "枪", "彈": "弹", "藥": "药", "術": "术", "戰": "战", "爭": "争",
    "鬥": "斗", "殺": "杀", "傷": "伤", "癒": "愈", "護": "护", "衛": "卫",
    "裝": "装", "備": "备", "飾": "饰", "麗": "丽", "華": "华", "貴": "贵",
    "貧": "贫", "窮": "穷", "富": "富", "萬": "万", "億": "亿", "圓": "圆",
    "點": "点", "線": "线", "面": "面", "條": "条", "塊": "块", "顆": "颗",
    "隻": "只", "雙": "双", "臺": "台", "灣": "湾", "陸": "陆", "歐": "欧",
    "亞": "亚", "韓": "韩", "謂": "谓", "誰": "谁", "麼": "么", "嗎": "吗",
    "沒": "没", "沒": "没", "應": "应", "該": "该", "當": "当", "於": "于",
    "與": "与", "並": "并", "卻": "却", "則": "则", "雖": "虽", "僅": "仅",
    "僅": "仅", "將": "将", "剛": "刚", "才": "才", "還": "还", "較": "较",
    "較": "较", "極": "极", "歡": "欢", "樂": "乐", "興": "兴", "奮": "奋",
    "驚": "惊", "訝": "讶", "嚇": "吓", "懼": "惧", "怕": "怕", "怒": "怒",
    "憤": "愤", "恨": "恨", "愛": "爱", "戀": "恋", "親": "亲", "熱": "热",
    "誠": "诚", "認": "认", "識": "识", "記": "记", "憶": "忆", "忘": "忘",
    "讀": "读", "寫": "写", "講": "讲", "話": "话", "語": "语", "詞": "词",
    "問": "问", "答": "答", "題": "题", "課": "课", "習": "习", "練": "练",
    "試": "试", "考": "考", "驗": "验", "證": "证", "錯": "错", "誤": "误",
    "準": "准", "確": "确", "認": "认", "簡": "简", "單": "单", "複": "复",
    "雜": "杂", "亂": "乱", "齊": "齐", "整": "整", "舊": "旧", "新": "新",
    "壞": "坏", "爛": "烂", "廢": "废", "棄": "弃", "丟": "丢", "失": "失",
    "幫": "帮", "助": "助", "救": "救", "醫": "医", "護": "护", "養": "养",
    "餓": "饿", "飽": "饱", "飲": "饮", "食": "食", "飯": "饭", "麵": "面",
    "湯": "汤", "菜": "菜", "肉": "肉", "鹽": "盐", "糖": "糖", "醬": "酱",
    "紅": "红", "綠": "绿", "藍": "蓝", "黃": "黄", "紫": "紫", "黑": "黑",
    "白": "白", "灰": "灰", "銀": "银", "鐵": "铁", "銅": "铜", "鋼": "钢",
    "絲": "丝", "線": "线", "繩": "绳", "網": "网", "羅": "罗", "織": "织",
}

try:  # pragma: no cover - 可选依赖
    from opencc import OpenCC  # type: ignore

    _OPENCC = OpenCC("t2s")
except Exception:  # pragma: no cover
    _OPENCC = None

_TRAD_TABLE = str.maketrans(_TRAD_TO_SIMP)


@dataclasses.dataclass
class Normalized:
    """规范化结果。"""

    raw: str = ""
    text: str = ""
    emotes: List[str] = dataclasses.field(default_factory=list)
    mentions: List[str] = dataclasses.field(default_factory=list)
    kaomoji: List[str] = dataclasses.field(default_factory=list)
    urls: List[str] = dataclasses.field(default_factory=list)
    emojis: List[str] = dataclasses.field(default_factory=list)
    laugh: float = 0.0          # 笑声强度 0~1
    exclaim: int = 0            # 感叹号个数
    question: int = 0           # 问号个数
    repeat: float = 0.0         # 重复字符带来的强调强度 0~1
    trad_converted: bool = False

    @property
    def length(self) -> int:
        return len(self.text)

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)


def _convert_traditional(text: str) -> Tuple[str, bool]:
    if _OPENCC is not None:
        try:
            converted = _OPENCC.convert(text)
            return converted, converted != text
        except Exception:
            pass
    converted = text.translate(_TRAD_TABLE)
    return converted, converted != text


def normalize(text: str, keep_emotes: bool = False,
              keep_urls: bool = False) -> Normalized:
    """规范化一条文本。

    Parameters
    ----------
    keep_emotes:
        是否把 ``[大笑]`` 这类表情文本保留在正文里。默认保留（B 站表情往往是重要
        情感信号，交由情绪引擎处理），置 False 则从正文中剥离。
    """
    result = Normalized(raw=text or "")
    if not text:
        return result

    work = text

    # 1. 零宽字符与控制字符
    work = _ZERO_WIDTH_RE.sub("", work)
    work = _CTRL_RE.sub(" ", work)

    # 2. NFKC：全角 → 半角
    try:
        work = unicodedata.normalize("NFKC", work)
    except Exception:
        pass

    # 3. URL
    result.urls = _URL_RE.findall(work)
    if not keep_urls:
        work = _URL_RE.sub(" ", work)

    # 4. @提及
    result.mentions = _AT_RE.findall(work)
    work = _AT_RE.sub(" ", work)

    # 5. 表情 [xxx]
    result.emotes = _EMOTE_RE.findall(work)
    if not keep_emotes:
        work = _EMOTE_RE.sub(" ", work)

    # 6. 表情符号
    result.emojis = _EMOJI_RE.findall(work)
    work = _EMOJI_RE.sub(" ", work)

    # 7. 颜文字
    for kao in list(KAOMOJI_TABLE):
        if kao in work:
            result.kaomoji.append(kao)
            work = work.replace(kao, " ")

    # 8. 繁简
    work, converted = _convert_traditional(work)
    result.trad_converted = converted

    # 9. 笑声
    laugh = 0.0
    for pattern, weight in _LAUGH_PATTERNS:
        found = pattern.findall(work)
        if found:
            laugh = max(laugh, weight)
    result.laugh = laugh

    # 10. 超长重复压缩（「好好好好好」→「好好」），并记录强调强度
    def _shrink(match: re.Match) -> str:
        char = match.group(1)
        # 英文/数字不压缩（避免破坏 www、100000 这类写法）
        if char.isascii() and char.isalnum():
            return match.group(0)
        # 标点/符号也不压缩：重复本身就是语气强度信号，
        # 「！！！」不该被压成「！！」而丢掉强度，而且标点不参与分词。
        if not char.isalnum():
            return match.group(0)
        return char * 2

    repeats = _REPEAT_RE.findall(work)
    if repeats:
        longest = max(len(r) for r in repeats) if repeats else 0
        result.repeat = min(1.0, 0.25 * (len(_REPEAT_RE.findall(work))))
        work = _REPEAT_RE.sub(_shrink, work)

    # 11. 标点强度
    result.exclaim = work.count("!") + work.count("！")
    result.question = work.count("?") + work.count("？")

    # 12. 收尾：规整空白。
    # **问号与感叹号必须保留**——它们是「质疑」「激动」这类评价构式的触发信号
    # （「？」单独成句就是轻蔑，「？？？」是强烈质疑）。语气强度已由
    # exclaim/question 单独统计，这里保留不会重复计分。
    work = re.sub(r"[~～]+", " ", work)
    work = re.sub(r"[ \t\u3000]+", " ", work)
    work = re.sub(r"\s*\n\s*", " ", work)
    result.text = work.strip()
    return result


def split_sentences(text: str) -> List[str]:
    """按标点切句，用于「先分句再判情绪」的策略。"""
    if not text:
        return []
    parts = re.split(r"[。！？!?；;\n\r]+|\.{2,}|…+", text)
    return [p.strip() for p in parts if p and p.strip()]


def kaomoji_signal(items: List[str]) -> Tuple[float, float, List[str]]:
    """汇总颜文字的情感信号，返回 ``(加权极性, 总强度, 命中说明)``。"""
    total, weight_sum, notes = 0.0, 0.0, []
    for kao in items:
        entry = KAOMOJI_TABLE.get(kao)
        if not entry:
            continue
        polarity, weight, note = entry
        total += polarity * weight
        weight_sum += weight
        notes.append(f"{kao}={note}")
    return total, weight_sum, notes
