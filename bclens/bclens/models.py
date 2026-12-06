"""数据模型：视频信息、评论、情绪判定结果。"""

from __future__ import annotations

import dataclasses
import json
import re
import time
from typing import Any, Dict, List, Optional

# B 站楼中楼的 message 里会带「回复 @某人 :」前缀，这是平台注入的格式而非用户表达。
# 实测某个 1244 条的语料里有 319 条带此前缀，不剥离会直接霸占词云榜首。
_REPLY_PREFIX_RE = re.compile(r"^\s*回复\s*@[^:：\s]{1,30}\s*[:：]\s*")


def _as_int(v: Any, default: int = 0) -> int:
    try:
        if v is None or v == "":
            return default
        return int(v)
    except (TypeError, ValueError):
        return default


def _as_str(v: Any, default: str = "") -> str:
    if v is None:
        return default
    return str(v)


# --------------------------------------------------------------------------
# 元数据
# --------------------------------------------------------------------------
@dataclasses.dataclass
class VideoMeta:
    """视频元信息。"""

    bvid: str = ""
    aid: int = 0
    title: str = ""
    desc: str = ""
    owner_name: str = ""
    owner_mid: int = 0
    pubdate: int = 0
    duration: int = 0
    tname: str = ""
    pic: str = ""
    view: int = 0
    danmaku: int = 0
    reply: int = 0
    like: int = 0
    coin: int = 0
    favorite: int = 0
    share: int = 0
    url: str = ""

    @classmethod
    def from_api(cls, data: Dict[str, Any]) -> "VideoMeta":
        owner = data.get("owner") or {}
        stat = data.get("stat") or {}
        bvid = _as_str(data.get("bvid"))
        return cls(
            bvid=bvid,
            aid=_as_int(data.get("aid")),
            title=_as_str(data.get("title")),
            desc=_as_str(data.get("desc")),
            owner_name=_as_str(owner.get("name")),
            owner_mid=_as_int(owner.get("mid")),
            pubdate=_as_int(data.get("pubdate")),
            duration=_as_int(data.get("duration")),
            tname=_as_str(data.get("tname")),
            pic=_as_str(data.get("pic")),
            view=_as_int(stat.get("view")),
            danmaku=_as_int(stat.get("danmaku")),
            reply=_as_int(stat.get("reply")),
            like=_as_int(stat.get("like")),
            coin=_as_int(stat.get("coin")),
            favorite=_as_int(stat.get("favorite")),
            share=_as_int(stat.get("share")),
            url=f"https://www.bilibili.com/video/{bvid}" if bvid else "",
        )

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)


# --------------------------------------------------------------------------
# 评论
# --------------------------------------------------------------------------
@dataclasses.dataclass
class Comment:
    """一条 B 站视频评论（一级评论或楼中楼）。

    下游的「情绪判定 → 词云 → 报告」只依赖本模型，不关心数据从哪个渠道来。
    :attr:`container` 标识所属容器（BV 号），报告里用作分组键。

    .. note::
       ``source`` / ``forum`` / ``thread_title`` 是历史遗留字段，仅用于读取
       早期版本落盘的 JSONL（那时还支持贴吧语料）。新代码只需要 ``bvid``。
    """

    rpid: int = 0
    oid: int = 0            # 视频 aid
    root: int = 0           # 所属根评论 rpid；0 表示自身就是一级评论
    parent: int = 0         # 直接父评论 rpid
    mid: int = 0            # 用户 UID
    uname: str = ""
    content: str = ""       # 纯文本正文
    ctime: int = 0          # 发布时间戳
    like: int = 0
    rcount: int = 0         # 该评论的回复数
    location: str = ""      # IP 属地
    sex: str = ""
    user_level: int = 0
    is_up_top: bool = False     # UP 主置顶
    is_up_liked: bool = False   # UP 主点赞
    images: List[str] = dataclasses.field(default_factory=list)
    emotes: List[str] = dataclasses.field(default_factory=list)  # 表情文本，如 [大笑]
    bvid: str = ""              # B 站 BV 号
    # ---- 立场/身份信号 ----
    medal_name: str = ""        # 该 UP 主的粉丝牌名字（非空即说明是粉丝）
    medal_level: int = 0        # 粉丝牌等级
    # ---- 历史遗留字段（仅用于读取早期落盘语料）----
    source: str = "bilibili"    # bilibili | manual
    forum: str = ""             # 已废弃：曾用于贴吧来源
    thread_title: str = ""      # 视频标题
    time_text: str = ""         # 原始时间文本
    scraped_at: int = dataclasses.field(default_factory=lambda: int(time.time()))

    @property
    def is_root(self) -> bool:
        return self.root == 0

    @property
    def level(self) -> int:
        return 1 if self.is_root else 2

    @property
    def container(self) -> str:
        """所属容器标识，报告里用作分组键。"""
        if self.source == "tieba":      # 兼容早期版本落盘的语料
            return f"贴吧·{self.forum}吧" if self.forum else "贴吧"
        return self.bvid or "未知视频"

    @property
    def datetime_str(self) -> str:
        if self.time_text:
            return self.time_text
        if not self.ctime:
            return ""
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.ctime))

    # ---------------- 反序列化 ----------------
    @classmethod
    def from_api(cls, data: Dict[str, Any], bvid: str = "") -> "Comment":
        member = data.get("member") or {}
        content = data.get("content") or {}
        ctrl = data.get("reply_control") or {}
        fans = member.get("fans_detail") or {}
        location = _as_str(ctrl.get("location"))
        # 形如 "IP属地：上海"
        if location.startswith("IP属地："):
            location = location[len("IP属地："):]

        images: List[str] = []
        for pic in content.get("pictures") or []:
            if isinstance(pic, dict) and pic.get("img_src"):
                images.append(_as_str(pic["img_src"]))

        emotes: List[str] = []
        for em in content.get("emote") or {}:
            if isinstance(em, dict):
                text = em.get("text") or em.get("meta", {}).get("size", 1)
                if isinstance(text, str) and text:
                    emotes.append(text)
            elif isinstance(em, str):
                emotes.append(em)

        message = _as_str(content.get("message"))
        # 剥离「回复 @某人 :」平台前缀（保留用户真正写的内容）
        message = _REPLY_PREFIX_RE.sub("", message)

        return cls(
            rpid=_as_int(data.get("rpid")),
            oid=_as_int(data.get("oid")),
            root=_as_int(data.get("root")),
            parent=_as_int(data.get("parent")),
            mid=_as_int(member.get("mid")),
            uname=_as_str(member.get("uname")),
            content=message,
            ctime=_as_int(data.get("ctime")),
            like=_as_int(data.get("like")),
            rcount=_as_int(data.get("rcount")),
            location=location,
            sex=_as_str(member.get("sex")),
            user_level=_as_int((member.get("level_info") or {}).get("current_level")),
            is_up_top=bool(ctrl.get("is_up_top")),
            is_up_liked=bool(ctrl.get("is_up_liked")),
            medal_name=_as_str(fans.get("medal_name")),
            medal_level=_as_int(fans.get("medal_level")),
            images=images,
            emotes=emotes,
            bvid=bvid,
        )

    # ---------------- 序列化 ----------------
    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Comment":
        """从任意来源的 dict 构造，尽量容错（也用于导入外部 CSV/JSON）。"""
        if not d:
            return cls()
        fields = {f.name for f in dataclasses.fields(cls)}
        kwargs: Dict[str, Any] = {}
        for k, v in d.items():
            if k not in fields:
                continue
            if k in ("images", "emotes"):
                if isinstance(v, str):
                    v = [x for x in v.split("|") if x] if v else []
                elif not isinstance(v, list):
                    v = []
            elif k in ("is_up_top", "is_up_liked"):
                v = bool(v) and v != "False" and v != "0"
            elif k in ("rpid", "oid", "root", "parent", "mid", "ctime", "like",
                       "rcount", "user_level", "scraped_at", "medal_level"):
                v = _as_int(v)
            elif k == "content":
                # 入口处统一清洗：老语料里可能已经存了「回复 @某人 :」前缀
                v = _REPLY_PREFIX_RE.sub("", _as_str(v))
            elif k in ("uname", "location", "sex", "bvid",
                       "source", "forum", "thread_title", "time_text",
                       "medal_name"):
                v = _as_str(v)
            kwargs[k] = v
        return cls(**kwargs)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False)


# --------------------------------------------------------------------------
# 情绪判定
# --------------------------------------------------------------------------
@dataclasses.dataclass
class Hit:
    """一次词典命中。"""

    term: str
    category: str
    polarity: float
    weight: float
    contribution: float      # 该词对总分的实际贡献（已计入否定/程度/反讽）
    start: int
    end: int
    irony: bool = False
    negated: bool = False
    modifier: float = 1.0    # 程度副词倍率
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)


@dataclasses.dataclass
class SentimentResult:
    """一条文本的情绪判定结果。

    除了单一极性，还输出**混合情绪**信息：一条评论完全可能「夸美术、骂策划」，
    把它简单抵消成中性会丢掉全部信息。因此这里保留正负两侧各自的强度，
    并用 ``mixed`` / ``conflict`` 标出「褒贬并存」的情况。
    """

    label: str = "neu"
    score: float = 0.0            # 原始加权得分（正负）
    normalized: float = 0.0       # 归一化到 [-1, 1]
    confidence: float = 0.0       # 0~1，命中证据强度
    intensity: float = 0.0        # 0~1，情绪强烈程度
    irony_score: float = 0.0      # 0~1，反讽可能性
    mixed: bool = False           # 是否褒贬并存
    conflict: float = 0.0         # 0~1，情感冲突度（两侧强度越接近越接近 1）
    level: str = "mild"           # 强度等级：mild / medium / strong / extreme
    threshold: float = 0.0        # 本次判定采用的（自适应）**负面**阈值
    pos_threshold: float = 0.0    # 正面阈值（比负面低，因正面表达更含蓄）
    note: str = ""                # 补充说明（如「由模型改判」）
    hits: List[Hit] = dataclasses.field(default_factory=list)
    tokens: List[str] = dataclasses.field(default_factory=list)
    text: str = ""

    @property
    def pos_score(self) -> float:
        return sum(h.contribution for h in self.hits if h.contribution > 0)

    @property
    def neg_score(self) -> float:
        return -sum(h.contribution for h in self.hits if h.contribution < 0)

    @property
    def top_terms(self) -> List[str]:
        """按贡献绝对值排序的命中词，用于解释判定依据。"""
        ordered = sorted(self.hits, key=lambda h: -abs(h.contribution))
        return [h.term for h in ordered[:6]]

    def explain(self) -> str:
        # 融合引擎改判时，note 里记着「规则原判什么、模型为什么改」，
        # 这段信息对使用者比词典命中更重要，放在最前面
        prefix = f"【{self.note}】" if self.note else ""
        if not self.hits:
            return prefix + ("无词典命中，按中性处理" if not prefix else "")
        parts = []
        for h in sorted(self.hits, key=lambda x: -abs(x.contribution))[:4]:
            flag = ""
            if h.negated:
                flag += "〔被否定〕"
            if h.irony:
                flag += "〔反讽〕"
            if abs(h.modifier - 1.0) > 1e-6:
                flag += f"〔×{h.modifier:g}〕"
            parts.append(f"{h.term}({h.category} {h.contribution:+.2f}){flag}")
        return prefix + "；".join(parts)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "label": self.label,
            "score": round(self.score, 4),
            "normalized": round(self.normalized, 4),
            "confidence": round(self.confidence, 4),
            "intensity": round(self.intensity, 4),
            "irony_score": round(self.irony_score, 4),
            "mixed": self.mixed,
            "conflict": round(self.conflict, 4),
            "pos_score": round(self.pos_score, 4),
            "neg_score": round(self.neg_score, 4),
            "top_terms": self.top_terms,
            "hits": [h.to_dict() for h in self.hits],
        }


@dataclasses.dataclass
class AnalyzedComment:
    """评论 + 情绪结果的组合，作为分析流水线的基本单元。"""

    comment: Comment
    sentiment: SentimentResult
    tokens: List[str] = dataclasses.field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "comment": self.comment.to_dict(),
            "sentiment": self.sentiment.to_dict(),
            "tokens": self.tokens,
        }
