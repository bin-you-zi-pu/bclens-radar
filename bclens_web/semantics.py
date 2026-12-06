# -*- coding: utf-8 -*-
"""P0 语义增强层：上下文、褒奖×负面事实、引用归因、不确定性。

按《中文情绪语义分析_学术文献调研与bclens改进建议》§4.2 的顺序实现：
A. 上下文信封（父评论/根评论/同线程/视频标题）
B. 褒奖 × 负面事实的不一致检测
C. 引用/转述归因（保留被引用极性，用引号外立场判断说话人态度）
F. 不确定性输出

全部为零依赖纯规则，不训练模型、不调用外部服务。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

# 褒奖/正向评价。只用于和不一致事实配对，不直接计入情感分。
PRAISE = {
    "真好", "真棒", "太强了", "太香了", "优秀", "良心", "良心发现", "谢谢",
    "感恩", "建议", "人才", "绝活", "不愧", "真会", "满分", "第一", "天花板",
    "封神", "绝了", "好活", "可以再", "赢麻了", "厉害",
    "好评", "满意", "舒服", "流畅", "稳定", "用心", "专业", "优化得真好",
    "做得真好", "真是个人才", "我愿称之为", "太贴心了", "感动",
}

# 负面事实/事件。它们不是情绪词，单独出现不计负分，只与 PRAISE 构成不一致。
NEG_FACT = {
    "闪退", "掉帧", "卡顿", "卡死", "发热", "烫", "耗电", "断线", "掉线",
    "回档", "封号", "误封", "排队", "涨价", "保底", "歪了", "次次保底",
    "穿模", "和谐", "阉割", "逼氪", "退环境", "数值膨胀", "服务器炸了",
    "延迟", "跳票", "缩水", "修复了个寂寞", "修了个寂寞", "补偿就这",
    "进不去", "打不开", "加载失败", "黑屏", "花屏", "掉线", "掉帧", "崩了",
    "炸服", "宕机", "外挂", "盗号", "吞金", "割韭菜", "重复扣费", "充值失败",
    "bug", "crash", "lag", "error", "维护", "排队", "掉签", "断签",
}

SINCERITY = {
    "亲测", "实测", "有截图", "截图为证", "不是反讽", "不是阴阳", "真心",
    "真心觉得", "确实好用", "真的好用", "用了", "试了", "跑了", "数据",
    "对比过", "复现", "录屏", "我发誓", "说真的",
}

MOCK = {
    "笑死", "笑不活", "绷不住", "蚌埠住", "乐了", "乐死", "典", "典中典",
    "你信吗", "谁信啊", "谁信", "不会真有人", "不会吧不会吧", "孝",
    "急了", "赢麻了", "敢信", "呵呵", "就这", "感恩", "太好了呢",
    "真棒呢", "真是绝了", "信了你的邪",
}

AGREE = {
    "我信了", "确实", "说得对", "附议", "同意", "支持", "有道理", "＋1",
    "+1", "顶", "同感", "是这样的", "没毛病",
}

DISAGREE = {
    "不是", "错了", "反对", "你确定", "不敢苟同", "不认同", "别洗", "洗地",
    "胡说", "瞎说", "不成立", "站不住", "哪有",
}

VIDEO_NEGATIVE_HINT = {
    "翻车", "道歉", "避雷", "吐槽", "问题", "bug", "补偿", "维权", "退钱",
    "差评", "下架", "和谐", "阉割", "停服", "关服", "暴雷", "塌房", "争议",
}

NEGATIVE_HINT = {
    "垃圾", "差", "烂", "崩", "坑", "失望", "恶心", "无语", "离谱", "退钱",
    "差评", "拉胯", "逆天", "劝退", "不推荐", "不好", "难看", "难听", "难受",
    "不行", "废物", "骗", "割韭菜", "逼氪", "翻车", "道歉", "退环境",
    "不值得", "别买", "别玩", "气死", "破防", "服了", "呵呵", "就这",
}

REPORT_VERBS = (
    "说", "表示", "公告", "官方", "听说", "看到", "有人", "据报道", "声称",
    "宣称", "写道", "发文", "评论说", "弹幕", "简介", "预告", "宣传",
)

QUOTE_RE = re.compile(r"[「『“\"]([^」』”\"]{1,120})[」』”\"]")
# 只把句末标点当作小句边界：逗号前后仍算同一句，如“优化真好，闪退两次”。
CLAUSE_BREAK = re.compile(r"[。.！!？?；;\n]")


@dataclass
class CommentContext:
    """一条评论可用的上下文信封。所有字段可选，缺省时行为与单文本一致。"""

    parent_text: str = ""
    root_text: str = ""
    thread_texts: List[str] = field(default_factory=list)
    video_title: str = ""
    reply_to_user: str = ""

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "CommentContext":
        if not isinstance(data, dict):
            return cls()
        threads = data.get("thread_texts") or []
        if not isinstance(threads, list):
            threads = []
        return cls(
            parent_text=str(data.get("parent_text") or ""),
            root_text=str(data.get("root_text") or ""),
            thread_texts=[str(item) for item in threads if str(item).strip()][:6],
            video_title=str(data.get("video_title") or data.get("title") or ""),
            reply_to_user=str(data.get("reply_to_user") or ""),
        )

    def used(self) -> List[str]:
        used: List[str] = []
        if self.parent_text.strip():
            used.append("parent_text")
        if self.root_text.strip():
            used.append("root_text")
        if self.thread_texts:
            used.append("thread_texts")
        if self.video_title.strip():
            used.append("video_title")
        return used


def _find_terms(text: str, terms: Iterable[str]) -> List[Tuple[str, int, int]]:
    """返回词条在文本中的命中；英文按小写匹配，中文原样匹配。"""
    hits: List[Tuple[str, int, int]] = []
    if not text:
        return hits
    lowered = text.lower()
    for term in terms:
        if not term:
            continue
        needle = term.lower() if term.isascii() else term
        start = 0
        while True:
            idx = lowered.find(needle, start) if term.isascii() else text.find(needle, start)
            if idx < 0:
                break
            hits.append((term, idx, idx + len(needle)))
            start = idx + len(needle)
    hits.sort(key=lambda item: (item[1], -(item[2] - item[1])))
    return hits


def _same_clause(text: str, start_a: int, start_b: int) -> bool:
    lo, hi = sorted((start_a, start_b))
    return not CLAUSE_BREAK.search(text[lo:hi])


def praise_hits(text: str) -> List[Tuple[str, int, int]]:
    return _find_terms(text, PRAISE)


def neg_fact_hits(text: str) -> List[Tuple[str, int, int]]:
    return _find_terms(text, NEG_FACT)


def has_sincerity(text: str) -> bool:
    return bool(_find_terms(text, SINCERITY))


def is_negative_text(text: str) -> bool:
    """轻量负面判断，只用于上下文冲突，不参与主判定。"""
    if not text:
        return False
    if _find_terms(text, NEG_FACT) or _find_terms(text, NEGATIVE_HINT):
        return True
    return False


def incongruity_score(text: str) -> Dict[str, Any]:
    """褒奖与负面事实同现的不一致先验，输出 0–0.4 左右。"""
    praises = praise_hits(text)
    facts = neg_fact_hits(text)
    if not praises or not facts:
        return {
            "score": 0.0,
            "praise": "",
            "fact": "",
            "same_clause": False,
            "sincerity": has_sincerity(text),
            "evidence": [],
        }

    same_clause = any(
        _same_clause(text, p[1], f[1]) for p in praises[:4] for f in facts[:4]
    )
    score = 0.40 if same_clause else 0.20
    sincerity = has_sincerity(text)
    if sincerity:
        score *= 0.35

    praise = praises[0][0]
    fact = facts[0][0]
    evidence = [
        f"褒奖“{praise}”与负面事实“{fact}”" + ("同句出现" if same_clause else "跨小句出现")
    ]
    if sincerity:
        evidence.append("检测到亲测/实测等真诚标记，不一致先验已下调")
    return {
        "score": round(min(0.6, score), 3),
        "praise": praise,
        "fact": fact,
        "praise_span": [praises[0][1], praises[0][2]],
        "fact_span": [facts[0][1], facts[0][2]],
        "same_clause": same_clause,
        "sincerity": sincerity,
        "evidence": evidence,
    }


def find_quotes(text: str) -> List[Dict[str, Any]]:
    """识别引号引用，并判断是否伴随“说/公告/官方/听说”等转述动词。"""
    out: List[Dict[str, Any]] = []
    for match in QUOTE_RE.finditer(text or ""):
        before = text[max(0, match.start() - 16):match.start()]
        after = text[match.end():match.end() + 16]
        reported = any(verb in before or verb in after for verb in REPORT_VERBS)
        out.append({
            "start": match.start(),
            "end": match.end(),
            "text": match.group(1).strip(),
            "raw": match.group(0),
            "reported": reported,
        })
    return out


def detect_stance_outside(text: str, quote: Dict[str, Any]) -> str:
    """用引号外的立场标记判断说话人态度：mock / agree / disagree / unknown。"""
    start = int(quote.get("start") or 0)
    end = int(quote.get("end") or 0)
    outside = (text[:start] + " " + text[end:]).strip()
    if _find_terms(outside, MOCK):
        return "mock"
    if _find_terms(outside, AGREE):
        return "agree"
    if _find_terms(outside, DISAGREE):
        return "disagree"
    return "unknown"


def context_signals(text: str, context: CommentContext) -> Dict[str, Any]:
    """上下文冲突先验：差评楼里突然褒奖，或同楼负面密集时褒奖。"""
    score = 0.0
    evidence: List[str] = []
    used = context.used()
    if not used:
        return {"score": 0.0, "used": [], "evidence": []}

    praises = praise_hits(text)
    if not praises or has_sincerity(text):
        return {"score": 0.0, "used": used, "evidence": []}

    targets = []
    if context.parent_text.strip():
        targets.append(("parent_text", context.parent_text))
    if context.root_text.strip() and context.root_text != context.parent_text:
        targets.append(("root_text", context.root_text))

    for name, value in targets:
        if is_negative_text(value):
            score += 0.20
            evidence.append(f"{'父评论' if name == 'parent_text' else '根评论'}偏负面，本条却出现褒奖“{praises[0][0]}”")
            break

    if context.thread_texts:
        neg_count = sum(1 for item in context.thread_texts if is_negative_text(item))
        if neg_count >= 2:
            score += 0.10
            evidence.append(f"同楼 {neg_count} 条上下文偏负面，本条褒奖可能是反讽")

    if context.video_title.strip() and _find_terms(context.video_title, VIDEO_NEGATIVE_HINT):
        score += 0.10
        evidence.append("视频标题本身偏负面，本条褒奖可能是在反讽")

    return {
        "score": round(min(0.4, score), 3),
        "used": used,
        "evidence": evidence,
    }


def uncertainty_score(
    *,
    literal: float,
    stance: float,
    irony: float,
    signal_count: int,
    engine_confidence: float,
    incongruity: float,
    quote_speaker: str,
    context_conflict: float,
) -> float:
    """输出 0–1 的不确定性；证据越弱、字面与立场越冲突，值越高。"""
    uncertainty = 0.52
    uncertainty -= min(0.22, max(0, signal_count) * 0.035)
    uncertainty -= min(0.12, engine_confidence * 0.18)
    if incongruity >= 0.3:
        uncertainty -= 0.08
    if context_conflict > 0:
        uncertainty -= 0.04

    gap = abs(stance - literal)
    if gap >= 0.3:
        uncertainty += 0.10
    if irony >= 0.5 and literal >= 0.05 and stance <= -0.05:
        uncertainty += 0.12
    if quote_speaker == "unknown":
        uncertainty += 0.14
    elif quote_speaker == "agree":
        # “我信了/确实”既可能是真赞同，也可能是反语，保留较高不确定性。
        uncertainty += 0.14
    if abs(stance) < 0.08 and signal_count == 0:
        uncertainty += 0.08

    return round(max(0.05, min(0.95, uncertainty)), 3)


def confidence_level(uncertainty: float) -> Tuple[str, str]:
    if uncertainty >= 0.6:
        return "low", "低置信"
    if uncertainty >= 0.35:
        return "medium", "中等置信"
    return "high", "高置信"


def drift_label(literal: float, stance: float) -> str:
    """字面与最终立场的偏移方向，便于报告层解释。"""
    delta = stance - literal
    if abs(delta) < 0.12:
        return "consistent"
    return "toward_negative" if delta < 0 else "toward_positive"
