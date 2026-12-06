#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""bclens 争议雷达 P1：整片评论区体检 + 单条快检入口。

主链路：BV 号 / 评论 JSONL -> 逐条判定 -> 争议时间线、争议楼、圈层构成、
反讽占比、历史基线对比。单条快检只作为入口保留。
不写数据库、不调用外部模型；评论正文只在请求内存中处理。

运行：
    python bclens_web/app.py
    python bclens_web/app.py --port 9000
"""

from __future__ import annotations

import argparse
import datetime
import json
import logging
import os
import re
import sys
import threading
import time
import traceback
from collections import defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

BASE = Path(__file__).resolve().parent
ROOT = BASE.parent
STATIC = BASE / "static"
LEXICON_PATH = BASE / "data" / "trigger_lexicon.json"
BASELINE_PATH = BASE / "data" / "baseline.json"
MAX_AUDIT_BODY_BYTES = 64 * 1024 * 1024
# 实测 10k 条约 3.5 秒（纯本机规则分析），兼顾响应时间与内存占用。
MAX_AUDIT_COMMENTS = 10000
MAX_BV_PAGES = 20
MAX_BV_COMMENTS = MAX_AUDIT_COMMENTS
# 抓取总时长上限。CloudBase 云托管的网关只给 60 秒，默认预算必须低于它，
# 否则成功抓取也会被网关截成 504。本地/轻量服务器可用环境变量
# BCLENS_BV_BUDGET_SECONDS 调大（例如 210）。
try:
    BV_FETCH_BUDGET_SECONDS = float(
        os.environ.get("BCLENS_BV_BUDGET_SECONDS", "50")
    )
except ValueError:
    BV_FETCH_BUDGET_SECONDS = 50.0
BV_FETCH_BUDGET_SECONDS = max(5.0, min(600.0, BV_FETCH_BUDGET_SECONDS))
# 楼中楼按回复数从多到少展开，最多展开这么多条根评论。
# 20 页通常有数百条根评论，全展开会让请求数翻数倍且极易触发风控。
MAX_BV_SUB_ROOTS = 240

# 复用项目内的规则引擎。bclens/ 是包的父目录。
sys.path.insert(0, str(ROOT / "bclens"))
sys.path.insert(0, str(BASE))
logging.getLogger("jieba").setLevel(logging.WARNING)

try:
    from bclens.analysis.pipeline import default_engine
    from bclens.fetch.bili import BiliClient
    from bclens.fetch.http import BiliApiError
    from bclens.models import Comment
except Exception as exc:  # pragma: no cover - 启动期直接给出可读错误
    print("无法导入 bclens 引擎：", exc, file=sys.stderr)
    print("请确认 bclens_web 与 bclens 目录同级。", file=sys.stderr)
    raise

import semantics  # noqa: E402
from audit import audit_comments, group_for_signal  # noqa: E402

with LEXICON_PATH.open("r", encoding="utf-8") as fh:
    LEXICON = json.load(fh)

try:
    with BASELINE_PATH.open("r", encoding="utf-8") as fh:
        BASELINE = json.load(fh)
except (OSError, json.JSONDecodeError):
    BASELINE = None

CATEGORIES: dict[str, dict] = LEXICON["categories"]
ENTRIES: list[dict] = LEXICON["entries"]
PATTERNS: list[dict] = LEXICON["patterns"]
for _p in PATTERNS:
    _p["_re"] = re.compile(_p["regex"], re.IGNORECASE)

CATEGORY_ORDER = [
    "aggression",
    "identity",
    "irony",
    "rhetoric",
    "generalization",
    "meta",
    "emoji",
    "structure",
]

LEVELS = [
    (70, "extreme", "极高", "#b91c1c", "极高风险"),
    (45, "high", "高", "#dc2626", "高风险"),
    (25, "watch", "关注", "#d97706", "需关注"),
    (0, "low", "低", "#0f766e", "低风险"),
]

INTENSITY_LABELS = {
    "mild": "轻微",
    "medium": "中等",
    "strong": "强烈",
    "extreme": "极端",
}
SENTIMENT_LABELS = {"neg": "负面", "neu": "中性", "pos": "正面"}

CJK_RE = re.compile(r"[\u3400-\u9fff]")
DEGREE_CHARS = set("太真很好就又纯最更挺怪属实有点难别满")
SUFFIX_CHARS = set("了死子味中到爆完麻")
ENGINE_CATEGORY_MAP = (
    (("阴阳", "反讽"), "irony"),
    (("群体", "标签"), "identity"),
    (("攻击", "脏", "侮辱", "辱骂"), "aggression"),
)
ENGINE_STOPWORDS = {
    "建议", "确实", "真的", "其实", "可以", "应该", "希望", "毕竟", "反而",
    "居然", "竟然", "简直", "直接", "明显", "反正", "至少", "有点", "什么",
    "怎么", "这样", "那样", "就是", "不是", "没有", "可能", "觉得", "认为",
}
# 出现这些词时，不论上下文如何，争议指数至少判为“高风险”。
SLUR_TERMS = {
    "nmsl", "cnm", "mdzz", "傻逼", "煞笔", "sb", "脑残", "弱智", "智障",
    "去死", "杂种", "死妈", "4000+", "婊", "狗东西", "畜生", "唐氏", "司马",
}
# 开盒、人肉、身体羞辱、地域黑等信号一旦出现，单独命中就应进入高风险。
SEVERE_TERMS = {
    "开盒", "盒武器", "塔照", "人肉搜索",
    "体重卡车", "金针菇", "偷井盖", "捞翔", "广坎达",
}

_engine = None
_engine_lock = threading.Lock()


def get_engine():
    global _engine
    if _engine is None:
        _engine = default_engine()
    return _engine


def _is_cjk(ch: str) -> bool:
    return bool(ch) and bool(CJK_RE.match(ch))


def _utf16_index(text: str, index: int) -> int:
    """Python 的字符下标 -> JS 的 UTF-16 下标（emoji 占 2 个）。"""
    return len(text[:index].encode("utf-16-le")) // 2


def _find_literal(text: str, term: str, boundary: bool) -> list[tuple[int, int]]:
    """返回 term 在 text 中的 (start, end)；boundary 用于单字梗和英文缩写。"""
    if not term:
        return []
    haystack = text.lower() if term.isascii() else text
    needle = term.lower() if term.isascii() else term
    hits: list[tuple[int, int]] = []
    start = 0
    while True:
        idx = haystack.find(needle, start)
        if idx < 0:
            break
        end = idx + len(needle)
        if boundary:
            prev = text[idx - 1] if idx > 0 else ""
            nxt = text[end] if end < len(text) else ""
            if term.isascii():
                if prev and (prev.isalnum() or prev == "_"):
                    start = idx + 1
                    continue
                if nxt and (nxt.isalnum() or nxt == "_"):
                    start = idx + 1
                    continue
            else:
                # 单字梗只在“太/真/好…”之后，或“了/死/子…”之前才算。
                if _is_cjk(prev) and prev not in DEGREE_CHARS:
                    start = idx + 1
                    continue
                if _is_cjk(nxt) and nxt not in SUFFIX_CHARS:
                    start = idx + 1
                    continue
        hits.append((idx, end))
        start = idx + 1
    return hits


def collect_signals(text: str) -> list[dict]:
    found: list[dict] = []

    for entry in ENTRIES:
        category = entry["category"]
        weight = float(entry.get("weight", CATEGORIES[category]["weight"]))
        for start, end in _find_literal(text, entry["term"], bool(entry.get("boundary"))):
            found.append({
                "term": text[start:end],
                "label": entry["term"],
                "category": category,
                "weight": weight,
                "start": start,
                "end": end,
                "note": entry.get("note", ""),
                "group": entry.get("group", ""),
                "origin": entry.get("origin", "lexicon"),
            })

    for pattern in PATTERNS:
        category = pattern["category"]
        weight = float(pattern.get("weight", CATEGORIES[category]["weight"]))
        max_hits = int(pattern.get("max_hits") or 0)
        for idx, match in enumerate(pattern["_re"].finditer(text)):
            if max_hits and idx >= max_hits:
                break
            start, end = match.span()
            if end <= start:
                continue
            found.append({
                "term": match.group(0),
                "label": pattern.get("label") or match.group(0),
                "category": category,
                "weight": weight,
                "start": start,
                "end": end,
                "note": pattern.get("note", ""),
                "group": pattern.get("group", ""),
                "origin": pattern.get("origin", "pattern"),
            })

    # 长词优先，重叠的短词不再重复计分（如“孝子”里的“孝”）。
    found.sort(key=lambda item: (item["start"], -(item["end"] - item["start"])))
    accepted: list[dict] = []
    for item in found:
        if any(item["start"] < other["end"] and item["end"] > other["start"] for other in accepted):
            continue
        accepted.append(item)
    return accepted


def _engine_category(raw: str) -> str | None:
    raw = raw or ""
    for keys, category in ENGINE_CATEGORY_MAP:
        if any(key in raw for key in keys):
            return category
    return None


def add_engine_signals(text: str, sentiment, signals: list[dict]) -> list[dict]:
    """把引擎命中的群体标签/反讽/攻击词并入信号，补上词典未覆盖的部分。"""
    merged = list(signals)
    for hit in sentiment.hits or []:
        category = _engine_category(getattr(hit, "category", ""))
        if not category:
            continue
        if hit.term in ENGINE_STOPWORDS or len(hit.term) < 2:
            continue
        if not (hit.contribution < 0 or getattr(hit, "irony", False)):
            continue
        start, end = int(hit.start), int(hit.end)
        if not (0 <= start < end <= len(text)) or text[start:end] != hit.term:
            idx = text.find(hit.term)
            if idx < 0:
                continue
            start, end = idx, idx + len(hit.term)
        if any(start < other["end"] and end > other["start"] for other in merged):
            continue
        contribution = float(hit.contribution)
        min_abs = 0.3 if category == "irony" else 0.15
        if abs(contribution) < min_abs:
            continue
        weight = max(1.0, min(2.5, abs(contribution) * 1.5))
        merged.append({
            "term": text[start:end],
            "label": hit.term,
            "category": category,
            "weight": weight,
            "start": start,
            "end": end,
            "note": f"引擎命中：{getattr(hit, 'category', '')}，贡献 {hit.contribution:+.2f}"
                    + ("，反讽" if getattr(hit, "irony", False) else ""),
            "origin": "engine",
        })
    merged.sort(key=lambda item: (item["start"], -(item["end"] - item["start"])))
    return merged


def compute_score(
    text: str,
    sentiment,
    signals: list[dict],
    irony: float,
    *,
    label: str | None = None,
    norm: float | None = None,
    semantic_irony: float = 0.0,
    context_conflict: float = 0.0,
) -> tuple[int, dict[str, float]]:
    """0–100 争议分。

    原有分量保持不变；新增 ``semantic_irony``（褒奖×负面事实/引用反讽）
    与 ``context_conflict``（上下文冲突）两个可消融分量，无上下文时均为 0。
    """
    label = label or sentiment.label
    norm = float(sentiment.normalized or 0.0) if norm is None else float(norm)

    if label == "neg":
        semantic = 12 + abs(norm) * 16
    elif label == "pos":
        semantic = 2 + (8 if irony >= 0.5 else 0)
    else:
        semantic = 3
    semantic = min(semantic, 28)

    by_category: dict[str, list[float]] = defaultdict(list)
    for signal in signals:
        by_category[signal["category"]].append(float(signal["weight"]))

    parts: dict[str, float] = {}
    for category, weights in by_category.items():
        cap = float(CATEGORIES[category]["cap"])
        parts[category] = min(cap, sum(weights) * 2.2)

    score = semantic + irony * 14 + semantic_irony * 16 + context_conflict * 12 + sum(parts.values())
    score += min(8, max(0, len(by_category) - 1) * 2)
    if "aggression" in by_category:
        score += 10
    if sum(1 for s in signals if s["category"] == "identity") >= 2:
        score += 8
    if "identity" in by_category and "rhetoric" in by_category:
        score += 6
    if label == "pos" and irony >= 0.5 and "rhetoric" in by_category:
        score += 4
    if len(text) <= 50 and signals:
        score += 3
    if any(s["term"] in SLUR_TERMS for s in signals):
        score = max(score, 50)
    if any(s["term"] in SEVERE_TERMS for s in signals):
        score = max(score, 60)

    return int(round(max(2, min(97, score)))), parts


def _level(score: int):
    for threshold, key, label, color, badge in LEVELS:
        if score >= threshold:
            return key, label, color, badge
    return "low", "低", "#0f766e", "低风险"


def _top_terms(signals: list[dict], category: str, limit: int = 3) -> list[str]:
    items = [s for s in signals if s["category"] == category]
    items.sort(key=lambda s: (-s["weight"], s["start"]))
    seen: list[str] = []
    for item in items:
        if item["term"] not in seen:
            seen.append(item["term"])
        if len(seen) >= limit:
            break
    return seen


def build_reasons(text: str, sentiment, signals: list[dict], irony: float,
                  extra: dict | None = None) -> list[str]:
    reasons: list[str] = []
    extra = extra or {}
    literal = float(extra.get("literal", sentiment.normalized or 0.0))
    stance = float(extra.get("stance", literal))
    final_label = extra.get("label") or sentiment.label
    intensity = INTENSITY_LABELS.get(sentiment.level, "中等")

    if not signals:
        if final_label == "neg":
            return [
                f"引擎语义判定为负面（{stance:+.2f}），但没有命中具体冲突词；风险主要来自语义强度。"
            ]
        return ["未命中冲突词，语义也没有明显负面，按低风险处理。"]

    if final_label == "neg":
        reasons.append(
            f"语义判定为负面（字面 {literal:+.2f} → 立场 {stance:+.2f}），"
            f"反讽概率 {irony:.0%}，情绪强度“{intensity}”。"
        )
    elif irony >= 0.45:
        reasons.append(
            f"字面不算激烈，但反讽概率 {irony:.0%}，属于“笑着骂人”的表达，比直接负面更难识别。"
        )
    else:
        reasons.append("字面情绪不算强负面，但措辞层面出现了下面的冲突信号。")

    inc = extra.get("incongruity") or {}
    if float(inc.get("score") or 0) >= 0.3:
        reasons.append(
            f"出现褒奖“{inc.get('praise', '')}”与负面事实“{inc.get('fact', '')}”"
            + ("同句" if inc.get("same_clause") else "跨小句")
            + "同现，属于典型的字面褒奖、实际否定。"
        )

    quote = extra.get("quote") or {}
    if quote:
        speaker = quote.get("speaker")
        if speaker == "mock":
            reasons.append(
                f"引用“{quote.get('text', '')}”后，引号外出现嘲讽标记；"
                "被引用内容保留原极性，但说话人立场按反讽处理。"
            )
        elif speaker == "agree":
            reasons.append(
                f"引用“{quote.get('text', '')}”后出现赞同标记；"
                "被引用内容的极性归因给原说话人，本条立场只作弱继承。"
            )
        elif speaker == "disagree":
            reasons.append(f"引用“{quote.get('text', '')}”后出现反对标记，说话人立场与引用内容相反。")

    if float(extra.get("context_conflict") or 0) > 0:
        reasons.append(
            extra.get("context_evidence")
            or "父评论或同楼上下文偏负面，本条突然褒奖，反讽先验已上调。"
        )

    if float(extra.get("uncertainty") or 0) >= 0.6:
        reasons.append("字面与立场存在冲突或证据不足，本条标记为低置信，建议人工复核。")

    templates = {
        "aggression": "出现人身攻击词：{terms}。讨论已经从观点冲突转成对人的攻击。",
        "identity": "命中身份标签：{terms}。这类词把观点分歧转成“你是谁”的群体对立。",
        "irony": "命中反讽梗：{terms}。字面中性或褒义，实际是否定和嘲讽，通用模型容易看漏。",
        "rhetoric": "出现反问/预设句式：{terms}。先否定对方，再逼对方自证，是典型引战开场。",
        "generalization": "出现对象定性/群体泛化：{terms}。不讨论具体观点，直接给对方或群体贴属性，容易升级为站队。",
        "meta": "出现引战行为词：{terms}。讨论目标从“讲清问题”变成“打赢对方”。",
        "emoji": "出现高冲突表情：{terms}。在这类语境里通常表达无语、嘲讽，而不是友好。",
        "structure": "排版信号：{terms}。连续标点会放大质问和情绪。",
    }

    present = {s["category"] for s in signals}
    for category in CATEGORY_ORDER:
        if category not in present:
            continue
        terms = _top_terms(signals, category)
        if not terms:
            continue
        reasons.append(templates[category].format(terms="、".join(terms)))
        if len(reasons) >= 6:
            break

    categories_present = len({s["category"] for s in signals})
    if categories_present >= 3:
        reasons.append(f"共叠加 {categories_present} 类信号，冲突升级风险高于单一措辞。")

    return reasons[:7]


def build_suggestions(score: int, signals: list[dict], block_terms: list[str]) -> list[str]:
    suggestions: list[str] = []
    categories = {s["category"] for s in signals}

    if "aggression" in categories:
        suggestions.append("涉及人身攻击：不要对骂；截图保存证据，必要时举报，避免把冲突扩大到更多人。")
    if score >= 70:
        suggestions.append("风险很高：如果你是旁观者，不回复、不转发、不截屏扩散；如果被 @，先离开 10 分钟再处理。")
    elif score >= 45:
        suggestions.append("先降温：只回应事实点，不接身份标签；用“我观察到…”替代“你就是…”。")
    else:
        suggestions.append("暂未发现强引战信号；正常交流即可，注意别把分歧写成对整个群体的判断。")

    if block_terms:
        suggestions.append("可加入屏蔽/过滤：" + "、".join(block_terms[:8]) + "。")
    if "emoji" in categories:
        suggestions.append("表情容易被误读；正式讨论建议用文字把态度说清楚，别只回一个表情。")
    if score >= 45:
        suggestions.append("如果你是创作者或管理员：把上述词加入评论区关键词过滤，并开启评论防护。")

    return suggestions[:5]


def analyze_text(text: str, context: dict | None = None) -> dict:
    """单条判定的完整输出。

    ``context`` 是可选上下文信封（父评论/根评论/同线程/视频标题）。
    不传时行为保持向后兼容；传入后只影响反讽先验、立场与不确定性，
    不改变词库命中本身。
    """
    started = time.perf_counter()
    ctx = semantics.CommentContext.from_dict(context)
    with _engine_lock:
        sentiment = get_engine().analyze(text)

    signals = collect_signals(text)
    signals = add_engine_signals(text, sentiment, signals)
    raw_irony = float(sentiment.irony_score or 0.0)
    has_irony_signal = any(s["category"] == "irony" for s in signals)
    # 引擎的反讽值在“无任何信号”时容易误报（如普通差评），只在有依据时采信。
    base_irony = raw_irony if (sentiment.label == "neg" or has_irony_signal) else 0.0

    literal = float(sentiment.normalized or 0.0)
    literal_label = sentiment.label

    # A. 上下文信封：父评论/同楼偏负面时，突然褒奖的反讽先验上调。
    ctx_result = semantics.context_signals(text, ctx)
    context_conflict = float(ctx_result["score"])

    # B. 褒奖 × 负面事实的不一致检测。
    inc = semantics.incongruity_score(text)
    inc_score = float(inc["score"])

    # C. 引用/转述归因：保留被引用极性，用引号外立场判断说话人态度。
    quotes = semantics.find_quotes(text)
    quote_info: dict | None = None
    quote_speaker = ""
    quote_stance: float | None = None
    quote_irony = 0.0
    if quotes:
        quote = quotes[0]
        with _engine_lock:
            quoted_sent = get_engine().analyze(quote["text"])
        quoted_polarity = float(quoted_sent.normalized or 0.0)
        quote_speaker = semantics.detect_stance_outside(text, quote)
        quote_info = {
            "text": quote["text"],
            "raw": quote["raw"],
            "speaker": quote_speaker,
            "reported": bool(quote["reported"]),
            "quoted_polarity": round(quoted_polarity, 3),
            "quoted_label": quoted_sent.label,
        }
        if quote_speaker == "mock":
            quote_irony = 0.35
            quote_stance = -max(0.3, abs(quoted_polarity) + 0.1)
        elif quote_speaker == "agree":
            quote_stance = quoted_polarity * 0.5
        elif quote_speaker == "disagree":
            quote_stance = -max(0.2, abs(quoted_polarity))
        if quote_speaker in ("mock", "disagree"):
            signals.append({
                "term": quote["raw"],
                "label": "转述/引用",
                "category": "irony",
                "weight": 1.5,
                "start": quote["start"],
                "end": quote["end"],
                "note": f"引用后说话人态度：{quote_speaker}",
                "origin": "quote",
                "group": "general",
            })

    # 语义反讽先验：词表反讽、褒奖×负面事实、引用嘲讽取最大值。
    semantic_irony = max(inc_score, quote_irony)
    irony = max(base_irony, semantic_irony)

    # 立场：先保留字面极性，再用不一致/引用/上下文调整。
    stance = literal
    if inc_score >= 0.3 and literal_label != "neg":
        stance = -max(0.25, abs(literal) + 0.15)
    if quote_stance is not None:
        stance = quote_stance
    if context_conflict > 0 and literal_label == "pos":
        stance = min(stance, 0.12)
    # 反讽分与标签解耦后再耦合：高反讽但字面中性时，立场向负面轻推。
    if irony >= 0.6 and literal_label == "neu" and stance > -0.08:
        stance = -0.15
    stance = max(-1.0, min(1.0, stance))
    if stance <= -0.08:
        final_label = "neg"
    elif stance >= 0.08:
        final_label = "pos"
    else:
        final_label = "neu"

    if inc_score >= 0.3 and inc.get("fact_span"):
        start, end = inc["fact_span"]
        signals.append({
            "term": text[start:end],
            "label": inc.get("fact") or text[start:end],
            "category": "irony",
            "weight": 1.4,
            "start": start,
            "end": end,
            "note": "褒奖与负面事实同现，疑似反讽",
            "origin": "incongruity",
            "group": "general",
        })

    uncertainty = semantics.uncertainty_score(
        literal=literal,
        stance=stance,
        irony=irony,
        signal_count=len(signals),
        engine_confidence=float(sentiment.confidence or 0.0),
        incongruity=inc_score,
        quote_speaker=quote_speaker,
        context_conflict=context_conflict,
    )
    confidence_key, confidence_label = semantics.confidence_level(uncertainty)
    semantic_extra = max(0.0, semantic_irony - base_irony)

    score, _parts = compute_score(
        text, sentiment, signals, irony,
        label=final_label, norm=stance,
        semantic_irony=semantic_extra, context_conflict=context_conflict,
    )
    level_key, level_label, color, badge = _level(score)

    block = sorted(
        [
            s for s in signals
            if s["category"] != "structure"
            and not (s["origin"] == "pattern" and s["category"] != "irony")
        ],
        key=lambda s: (-s["weight"], s["start"]),
    )
    block_terms: list[str] = []
    for signal in block:
        if signal["term"] not in block_terms:
            block_terms.append(signal["term"])
        if len(block_terms) >= 8:
            break

    categories_present = {s["category"] for s in signals}
    category_meta = {
        key: {
            "label": CATEGORIES[key]["label"],
            "color": CATEGORIES[key]["color"],
            "explain": CATEGORIES[key]["explain"],
        }
        for key in CATEGORY_ORDER
        if key in categories_present
    }

    output_signals = []
    for signal in signals:
        output_signals.append({
            "term": signal["term"],
            "label": signal["label"],
            "category": signal["category"],
            "category_label": CATEGORIES[signal["category"]]["label"],
            "color": CATEGORIES[signal["category"]]["color"],
            "weight": round(float(signal["weight"]), 2),
            "start": _utf16_index(text, signal["start"]),
            "end": _utf16_index(text, signal["end"]),
            "note": signal["note"],
            "group": signal.get("group") or group_for_signal(signal),
            "origin": signal["origin"],
        })

    evidence = []
    for hit in sorted(sentiment.hits or [], key=lambda h: -abs(float(h.contribution)))[:12]:
        evidence.append({
            "term": hit.term,
            "category": getattr(hit, "category", ""),
            "polarity": round(float(getattr(hit, "polarity", 0.0)), 3),
            "weight": round(float(getattr(hit, "weight", 0.0)), 3),
            "contribution": round(float(getattr(hit, "contribution", 0.0)), 3),
            "irony": bool(getattr(hit, "irony", False)),
            "origin": "engine",
        })
    for line in inc.get("evidence") or []:
        evidence.append({
            "term": line,
            "category": "incongruity",
            "polarity": -1 if inc_score >= 0.3 else 0,
            "weight": round(inc_score, 3),
            "contribution": round(inc_score, 3),
            "irony": True,
            "origin": "semantics",
        })
    if quote_info:
        evidence.append({
            "term": f"引用：{quote_info['text']}",
            "category": "quote",
            "polarity": quote_info["quoted_polarity"],
            "weight": 1.0,
            "contribution": round(quote_irony, 3),
            "irony": quote_speaker in ("mock", "disagree"),
            "origin": "semantics",
        })
    for line in ctx_result.get("evidence") or []:
        evidence.append({
            "term": line,
            "category": "context",
            "polarity": -1,
            "weight": round(context_conflict, 3),
            "contribution": round(context_conflict, 3),
            "irony": True,
            "origin": "semantics",
        })

    top = sorted(signals, key=lambda s: (-s["weight"], s["start"]))[:3]
    top_text = "、".join(s["label"] for s in top)
    if score >= 45 and signals:
        summary = f"检测到 {len(categories_present)} 类 {len(signals)} 个冲突信号"
        if top_text:
            summary += f"，主要包括 {top_text}"
        if final_label == "neg" and irony >= 0.5:
            summary += "；语义负面且反讽概率高"
    elif score >= 25 and signals:
        summary = f"检测到 {len(categories_present)} 类 {len(signals)} 个冲突信号，已具备明显对立色彩"
        if top_text:
            summary += f"，主要包括 {top_text}"
    elif signals:
        summary = f"检测到 {len(signals)} 个轻度信号，暂未形成明显对立"
        if top_text:
            summary += f"（{top_text}）"
    else:
        summary = "未检测到明显的引战信号"

    if semantic_irony >= 0.3 and final_label == "neg":
        summary += "；字面褒奖/引用与负面事实冲突，疑似反讽"
    if context_conflict > 0 and final_label == "pos":
        summary += "；上下文偏负面，这条褒奖建议人工复核"
    if uncertainty >= 0.6:
        summary += "；证据不足，标记为低置信"

    elapsed = int((time.perf_counter() - started) * 1000)
    return {
        "controversy": {
            "score": score,
            "level": level_key,
            "level_label": level_label,
            "badge": badge,
            "color": color,
            "summary": summary,
        },
        "sentiment": {
            "label": final_label,
            "label_label": SENTIMENT_LABELS.get(final_label, final_label),
            "normalized": round(stance, 3),
            "literal": round(literal, 3),
            "literal_label": SENTIMENT_LABELS.get(literal_label, literal_label),
            "stance": round(stance, 3),
            "stance_label": SENTIMENT_LABELS.get(final_label, final_label),
            "drift": semantics.drift_label(literal, stance),
            "confidence": round(float(sentiment.confidence or 0.0), 3),
            "uncertainty": uncertainty,
            "confidence_level": confidence_key,
            "confidence_label": confidence_label,
            "intensity": round(float(sentiment.intensity or 0.0), 3),
            "intensity_label": INTENSITY_LABELS.get(sentiment.level, "中等"),
            "irony": round(irony, 3),
            "irony_raw": round(raw_irony, 3),
            "reported": bool(quote_info),
            "quote": quote_info,
            "context_used": ctx_result.get("used") or [],
            "context_conflict": round(context_conflict, 3),
            "incongruity": {
                "score": inc_score,
                "praise": inc.get("praise", ""),
                "fact": inc.get("fact", ""),
                "same_clause": bool(inc.get("same_clause")),
                "sincerity": bool(inc.get("sincerity")),
                "evidence": inc.get("evidence") or [],
            },
            "mixed": bool(getattr(sentiment, "mixed", False)),
        },
        "signals": output_signals,
        "categories": category_meta,
        "reasons": build_reasons(text, sentiment, signals, irony, {
            "literal": literal,
            "stance": stance,
            "label": final_label,
            "incongruity": inc,
            "quote": quote_info,
            "context_conflict": context_conflict,
            "context_evidence": "；".join(ctx_result.get("evidence") or []),
            "uncertainty": uncertainty,
        }),
        "suggestions": build_suggestions(score, signals, block_terms),
        "block_terms": block_terms,
        "evidence": evidence,
        "meta": {
            "engine": "bclens-rule",
            "char_count": len(text),
            "elapsed_ms": elapsed,
            "stored": False,
        },
    }


# ---------------------------------------------------------------------------
# P1：整片评论区体检
# ---------------------------------------------------------------------------
_BV_RE = re.compile(r"BV[0-9A-Za-z]{10}")


def _parse_ctime(value) -> int:
    if isinstance(value, (int, float)):
        return max(0, int(value))
    text = str(value or "").strip()
    if not text:
        return 0
    if text.isdigit():
        return int(text)
    try:
        return int(datetime.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return 0


def _coerce_comment(obj: dict, bvid_hint: str = "", index: int = 0) -> Comment | None:
    """把 B 站原始 JSON 或扁平 JSONL 统一成 Comment。"""
    if not isinstance(obj, dict):
        return None

    raw_content = obj.get("content")
    member = obj.get("member") if isinstance(obj.get("member"), dict) else {}
    # 只有 content 是 B 站原始对象时才走 from_api。
    # 扁平格式里 content 是字符串；即使同时带了 member，也不能按原始结构解析。
    if isinstance(raw_content, dict):
        api_obj = dict(obj)
        if not isinstance(api_obj.get("member"), dict):
            api_obj["member"] = {}
        if not isinstance(api_obj.get("reply_control"), dict):
            api_obj["reply_control"] = {}
        comment = Comment.from_api(api_obj, bvid=bvid_hint)
    else:
        data = dict(obj)
        if not isinstance(raw_content, str):
            data["content"] = data.get("text") or data.get("message") or ""
        if not isinstance(data.get("content"), str):
            return None
        aliases = {
            "uname": ("user", "nickname", "name"),
            "mid": ("uid",),
            "root": ("root_id", "root_rpid"),
            "parent": ("parent_id", "parent_rpid"),
            "like": ("likes",),
            "ctime": ("created_at", "time"),
            "rcount": ("reply_count",),
        }
        for target, sources in aliases.items():
            if data.get(target) not in (None, ""):
                continue
            for source in sources:
                if obj.get(source) not in (None, ""):
                    data[target] = obj[source]
                    break
        # 混合格式：content 是字符串、同时带 member 对象时，仍取 member 里的用户信息。
        if member:
            if data.get("uname") in (None, ""):
                data["uname"] = member.get("uname") or ""
            if data.get("mid") in (None, ""):
                data["mid"] = member.get("mid") or 0
        if data.get("ctime") not in (None, ""):
            data["ctime"] = _parse_ctime(data["ctime"])
        comment = Comment.from_dict(data)

    if not comment.bvid:
        comment.bvid = bvid_hint
    if not comment.ctime:
        comment.ctime = _parse_ctime(obj.get("ctime") or obj.get("created_at"))
    if not comment.rpid:
        comment.rpid = -(index + 1)       # 无 rpid 时用负数占位，保证可分组
    if not (comment.content or "").strip():
        return None
    return comment


def parse_jsonl_comments(text: str, bvid_hint: str = "") -> tuple[list[Comment], dict]:
    """解析 JSONL/JSON 数组；兼容 B 站原始评论对象和扁平落盘格式。"""
    raw = (text or "").lstrip("\ufeff").strip()
    if not raw:
        raise ValueError("JSONL 内容为空")

    objects: list[tuple[int, dict]] = []
    skipped = 0
    reasons: list[str] = []

    def note(message: str) -> None:
        if len(reasons) < 10:
            reasons.append(message)
    if raw.startswith("["):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"JSON 解析失败：第 {exc.lineno} 行第 {exc.colno} 列，{exc.msg}"
            ) from exc
        if not isinstance(parsed, list):
            raise ValueError("JSON 顶层必须是数组，或改为每行一个 JSON 对象")
        for item_index, item in enumerate(parsed, 1):
            if isinstance(item, dict):
                objects.append((item_index, item))
            else:
                skipped += 1
                note(f"第 {item_index} 项不是 JSON 对象")
    else:
        for line_no, line in enumerate(raw.splitlines(), 1):
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError as exc:
                skipped += 1
                note(f"第 {line_no} 行不是合法 JSON：{exc.msg}")
                continue
            if isinstance(item, dict):
                objects.append((line_no, item))
            else:
                skipped += 1
                note(f"第 {line_no} 行不是 JSON 对象")

    comments: list[Comment] = []
    seen: set[int] = set()
    duplicates = 0
    truncated = False
    for index, (line_no, obj) in enumerate(objects):
        try:
            comment = _coerce_comment(obj, bvid_hint=bvid_hint, index=index)
        except Exception as exc:  # noqa: BLE001 - 单行异常不应拖垮整份文件
            skipped += 1
            note(f"第 {line_no} 行解析失败：{type(exc).__name__}")
            continue
        if comment is None:
            skipped += 1
            note(
                f"第 {line_no} 行缺少可识别正文（需要 content/text/message 字符串）"
            )
            continue
        if comment.rpid in seen:
            duplicates += 1
            continue
        seen.add(comment.rpid)
        comments.append(comment)
        if len(comments) >= MAX_AUDIT_COMMENTS:
            truncated = index < len(objects) - 1
            break

    if not comments:
        shown = reasons[:5]
        detail = "；".join(shown) if shown else "没有可识别正文"
        remaining = skipped - len(shown)
        if remaining > 0:
            detail += f"；另有 {remaining} 行类似问题"
        raise ValueError(
            f"JSONL 中没有可用的评论：{detail}。"
            "需要每行一个 JSON 对象，并包含 content/text/message 字符串。"
        )

    return comments, {
        "objects": len(objects),
        "skipped": skipped,
        "duplicates": duplicates,
        "truncated": truncated,
        "limit": MAX_AUDIT_COMMENTS,
        "reasons": reasons[:5],
    }


def _fetch_error_text(exc: BaseException) -> str:
    """把抓取异常翻译成用户能看懂的一句话。"""
    if isinstance(exc, BiliApiError):
        if exc.is_risk_control:
            return (f"云端 IP 被 B 站风控（{exc.code}），"
                    "请改用 JSONL 上传，或在本地运行版本。")
        return f"B 站接口返回错误（{exc.code}）：{exc.message}"
    text = str(exc) or exc.__class__.__name__
    lowered = text.lower()
    if "timed out" in lowered or "timeout" in lowered:
        return "请求 B 站接口超时，请减少页数或改用 JSONL。"
    return text


def fetch_bv_comments(bv: str, pages: int, include_replies: bool,
                      max_comments: int,
                      budget_seconds: float = BV_FETCH_BUDGET_SECONDS,
                      ) -> tuple[list[Comment], str, dict]:
    """用项目内 BiliClient 抓评论，并遵守总时长预算。

    抓取是整条链路里最慢的一步：默认限速下 20 页一级评论 + 楼中楼要几分钟。
    这里做三件事，保证大评论区不会把请求拖到前端超时后整单失败：

    1. 总时长预算 ``budget_seconds``：到点就停，带着已抓到的评论继续分析；
    2. 楼中楼按回复数从多到少展开，最多 ``MAX_BV_SUB_ROOTS`` 条根评论；
    3. 单条根评论/楼中楼失败只跳过自己，不中断整片体检。

    返回 ``(comments, title, info)``，``info`` 记录是否超时、失败原因和展开数量。
    """
    client = BiliClient(
        include_replies=include_replies,
        delay=0.55,
        jitter=0.15,
        timeout=10,
        retries=1,
        sub_workers=5,
        min_sub_rcount=1,
        max_replies_per_root=20,
        verbose=False,
    )
    deadline = time.monotonic() + max(1.0, float(budget_seconds))
    info = {
        "timed_out": False,
        "error": "",
        "error_detail": {},
        "budget_seconds": int(budget_seconds),
        "sub_roots_total": 0,
        "sub_roots_expanded": 0,
        "sub_roots_skipped": 0,
    }

    title = ""
    bvid = bv
    aid = 0
    try:
        meta = client.get_video_meta(bv)
        title = str(meta.title or "").strip()
        bvid = str(meta.bvid or bv)
        aid = int(meta.aid or 0)
    except BiliApiError as exc:
        if exc.is_risk_control:
            # 视频信息接口就被风控时，不再调用同一个 view 接口重试，
            # 直接把 412 和响应头证据返回给上层，避免拖到网关超时。
            info["error"] = _fetch_error_text(exc)
            info["error_detail"] = getattr(exc, "detail", {})
            return [], title, info
        title = ""
    except Exception:  # noqa: BLE001 - 标题只是上下文，失败不影响体检
        title = ""
    if aid <= 0:
        # 标题接口失败时，仍尝试用 view 接口拿 aid；再失败就给出可读错误。
        try:
            bvid, aid = client.get_aid(bv)
        except BiliApiError as exc:
            if exc.is_risk_control:
                info["error"] = _fetch_error_text(exc)
                info["error_detail"] = getattr(exc, "detail", {})
                return [], title, info
            info["error_detail"] = getattr(exc, "detail", {})
            raise RuntimeError(
                f"无法读取视频信息：{_fetch_error_text(exc)}"
            ) from exc
        except RuntimeError as exc:
            info["error_detail"] = getattr(exc, "detail", {})
            raise RuntimeError(
                f"无法读取视频信息：{_fetch_error_text(exc)}"
            ) from exc

    out: list[Comment] = []
    roots: list[Comment] = []
    seen: set[int] = set()

    try:
        for comment in client.iter_root_comments(aid, max_pages=pages,
                                                 max_comments=max_comments):
            if time.monotonic() >= deadline:
                info["timed_out"] = True
                break
            comment.bvid = bvid
            if comment.rpid in seen:
                continue
            seen.add(comment.rpid)
            roots.append(comment)
            out.append(comment)
            if len(out) >= max_comments:
                break
    except (BiliApiError, RuntimeError) as exc:
        # 一级评论阶段失败：已抓到的照样返回；一条都没有时交给上层报错。
        info["error"] = _fetch_error_text(exc)
        info["error_detail"] = getattr(exc, "detail", {})
        if not out:
            return out, title, info

    if not include_replies or len(out) >= max_comments:
        return out, title, info
    if time.monotonic() >= deadline:
        info["timed_out"] = True
        return out, title, info

    pending = [c for c in roots
               if c.rcount >= max(1, client.min_sub_rcount) and not c.is_up_top]
    pending.sort(key=lambda c: -int(c.rcount or 0))
    info["sub_roots_total"] = len(pending)
    if len(pending) > MAX_BV_SUB_ROOTS:
        info["sub_roots_skipped"] = len(pending) - MAX_BV_SUB_ROOTS
        pending = pending[:MAX_BV_SUB_ROOTS]
    if not pending:
        return out, title, info

    def fetch_one(root: Comment) -> list[Comment]:
        return list(client.iter_sub_comments(
            aid, root.rpid, max_items=client.max_replies_per_root,
        ))

    pool = ThreadPoolExecutor(max_workers=client.sub_workers)
    futures = {pool.submit(fetch_one, root): root for root in pending}
    remaining = set(futures)
    try:
        while remaining:
            left = deadline - time.monotonic()
            if left <= 0:
                info["timed_out"] = True
                break
            done, remaining = wait(remaining, timeout=min(1.0, left),
                                   return_when=FIRST_COMPLETED)
            if not done:
                if time.monotonic() >= deadline:
                    info["timed_out"] = True
                    break
                continue
            for future in done:
                info["sub_roots_expanded"] += 1
                try:
                    subs = future.result()
                except Exception:  # noqa: BLE001 - 单条根评论失败不影响整片
                    continue
                for sub in subs:
                    if sub.rpid in seen:
                        continue
                    seen.add(sub.rpid)
                    sub.bvid = bvid
                    out.append(sub)
                    if len(out) >= max_comments:
                        break
                if len(out) >= max_comments:
                    break
            if len(out) >= max_comments:
                break
    finally:
        # 到点/到量后不能再等排队中的任务，否则会白等到全部请求结束。
        for future in futures:
            future.cancel()
        pool.shutdown(wait=False, cancel_futures=True)

    return out, title, info


def comments_to_jsonl(comments: list[Comment], bv: str, title: str = "") -> str:
    """把评论导出成云端可直接上传的 JSONL（每行一个扁平对象）。"""
    lines: list[str] = []
    for comment in comments:
        data = comment.to_dict()
        data["bvid"] = comment.bvid or bv
        if title:
            data["thread_title"] = title
        lines.append(json.dumps(data, ensure_ascii=False))
    return "\n".join(lines)


class RadarHandler(BaseHTTPRequestHandler):
    server_version = "bclens-radar/0.1"
    protocol_version = "HTTP/1.1"

    def _security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; "
            "style-src 'self' 'unsafe-inline'; script-src 'self'; "
            "base-uri 'none'; form-action 'none'",
        )

    def _send_json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self._security_headers()
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # 前端已超时/关闭连接；服务端不再把这类情况当成 500 打日志。
            pass

    def _send_file(self, path: Path) -> None:
        try:
            data = path.read_bytes()
        except OSError:
            self._send_json(404, {"error": "文件不存在"})
            return
        suffix = path.suffix.lower()
        mime = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".svg": "image/svg+xml",
            ".png": "image/png",
            ".ico": "image/x-icon",
            ".woff2": "font/woff2",
        }.get(suffix, "application/octet-stream")
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self._security_headers()
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        path = unquote(urlparse(self.path).path)
        if path in ("/", "/index.html"):
            self._send_file(STATIC / "index.html")
            return
        if path == "/api/health":
            self._send_json(200, {
                "ok": True,
                "engine": "bclens-rule",
                "version": LEXICON.get("meta", {}).get("version", "0.1.0"),
                "entries": len(ENTRIES),
                "patterns": len(PATTERNS),
                "audit": True,
                "export_bv": True,
                "max_audit_comments": MAX_AUDIT_COMMENTS,
                "baseline": bool(BASELINE),
                "stored": False,
                "bili_antibot": "wbi",
            })
            return
        if path == "/api/baseline":
            if not BASELINE:
                self._send_json(200, {"available": False})
                return
            self._send_json(200, {
                "available": True,
                "meta": {k: v for k, v in BASELINE.items() if k != "metrics"},
                "metrics": BASELINE.get("metrics") or {},
            })
            return
        if path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self._security_headers()
            self.end_headers()
            return
        if path.startswith("/static/"):
            rel = path[len("/static/"):]
            candidate = (STATIC / rel).resolve()
            if STATIC.resolve() not in candidate.parents and candidate != STATIC.resolve():
                self._send_json(403, {"error": "禁止访问"})
                return
            self._send_file(candidate)
            return
        self._send_json(404, {"error": "未找到"})

    def _read_json_body(self, limit: int) -> dict | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0:
            self._send_json(400, {
                "error": "请求体为空，请提交 JSON 对象（mode=jsonl 或 mode=bv）"
            })
            return None
        if length > limit:
            self._send_json(413, {
                "error": f"请求体过大，上限 {limit // (1024 * 1024)} MB"
            })
            return None
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._send_json(400, {
                "error": f"请求不是有效的 UTF-8 JSON：{getattr(exc, 'msg', '解码失败')}"
            })
            return None
        if not isinstance(payload, dict):
            self._send_json(400, {
                "error": "请求 JSON 必须是对象，例如 {\"mode\":\"jsonl\",...}"
            })
            return None
        return payload

    def _handle_audit(self) -> None:
        payload = self._read_json_body(MAX_AUDIT_BODY_BYTES)
        if payload is None:
            return
        mode = str(payload.get("mode") or "").strip().lower()
        warnings: list[str] = []
        if not mode:
            self._send_json(400, {"error": "缺少 mode 字段，必须是 jsonl 或 bv"})
            return
        if mode not in ("jsonl", "bv"):
            self._send_json(400, {
                "error": f"不支持的 mode：{mode!r}，必须是 jsonl 或 bv"
            })
            return

        try:
            if mode == "jsonl":
                if "content" not in payload:
                    self._send_json(400, {
                        "error": "mode=jsonl 时缺少 content 字段，请提供 JSONL 文本"
                    })
                    return
                content = payload.get("content")
                if not isinstance(content, str):
                    self._send_json(400, {
                        "error": "mode=jsonl 时 content 必须是字符串"
                    })
                    return
                if not content.strip():
                    self._send_json(400, {
                        "error": "mode=jsonl 时 content 不能为空，请提供 JSONL 文本"
                    })
                    return
                if len(content.encode("utf-8")) > MAX_AUDIT_BODY_BYTES:
                    self._send_json(413, {"error": "JSONL 内容过大"})
                    return
                name = str(payload.get("name") or "上传的 JSONL")
                hint_match = _BV_RE.search(name)
                bvid_hint = hint_match.group(0) if hint_match else ""
                comments, stats = parse_jsonl_comments(content, bvid_hint=bvid_hint)
                if not comments:
                    self._send_json(400, {"error": "JSONL 中没有可用的评论"})
                    return
                if stats["skipped"]:
                    reason = (
                        f"（例如：{stats['reasons'][0]}）"
                        if stats.get("reasons") else ""
                    )
                    warnings.append(
                        f"{stats['skipped']} 行无法解析或正文为空，已跳过{reason}。"
                    )
                if stats["duplicates"]:
                    warnings.append(f"{stats['duplicates']} 条 rpid 重复，已去重。")
                if stats["truncated"]:
                    warnings.append(f"评论数超过上限，只分析前 {MAX_AUDIT_COMMENTS} 条。")
                title = str(payload.get("title") or "").strip()
                if not bvid_hint:
                    bvid_hint = next(
                        (c.bvid for c in comments if c.bvid), ""
                    )
                if not title:
                    title = next(
                        (c.thread_title for c in comments if c.thread_title), ""
                    )
                meta = {
                    "source": "jsonl",
                    "name": name,
                    "bvid": bvid_hint,
                    "title": title,
                    "objects": stats["objects"],
                    "truncated": stats["truncated"],
                }
            elif mode == "bv":
                bv_text = str(payload.get("bv") or "").strip()
                if not bv_text:
                    self._send_json(400, {
                        "error": "mode=bv 时 bv 不能为空，请输入 BV 号，例如 BV1xx411c7mD"
                    })
                    return
                match = _BV_RE.search(bv_text)
                if not match:
                    self._send_json(400, {
                        "error": f"无法识别 BV 号：{bv_text[:40]!r}，请检查格式"
                    })
                    return
                bv = match.group(0)
                try:
                    pages = int(payload.get("pages") or 2)
                except (TypeError, ValueError):
                    pages = 2
                try:
                    max_comments = int(payload.get("max_comments") or 2000)
                except (TypeError, ValueError):
                    max_comments = 2000
                pages = max(1, min(MAX_BV_PAGES, pages))
                max_comments = max(50, min(MAX_BV_COMMENTS, max_comments))
                include_replies = bool(payload.get("include_replies", True))
                comments, video_title, fetch_info = fetch_bv_comments(
                    bv, pages, include_replies, max_comments,
                )
                if not comments:
                    detail = fetch_info.get("error") or (
                        "BV 号可能无效、评论区关闭，或接口被风控。"
                    )
                    message = f"没有抓到评论：{detail}"
                    if "JSONL" not in detail:
                        message += " 可改用 JSONL 上传。"
                    body = {"error": message}
                    if fetch_info.get("error_detail"):
                        body["detail"] = fetch_info["error_detail"]
                    self._send_json(502, body)
                    return
                meta = {
                    "source": "bilibili",
                    "name": bv,
                    "bvid": bv,
                    "title": str(payload.get("title") or video_title or "").strip(),
                    "pages": pages,
                    "include_replies": include_replies,
                    "requested": max_comments,
                    "fetch_budget_seconds": fetch_info["budget_seconds"],
                    "sub_roots_expanded": fetch_info["sub_roots_expanded"],
                    "sub_roots_skipped": fetch_info["sub_roots_skipped"],
                    "truncated": (
                        len(comments) >= max_comments or bool(fetch_info["timed_out"])
                    ),
                }
                if not include_replies:
                    warnings.append("未展开楼中楼，本次只分析一级评论。")
                if fetch_info["timed_out"]:
                    warnings.append(
                        f"抓取达到 {fetch_info['budget_seconds']} 秒上限，"
                        f"本次只分析已抓到的 {len(comments)} 条；"
                        "可减少页数或关闭楼中楼后重试。"
                    )
                if fetch_info["sub_roots_skipped"]:
                    warnings.append(
                        f"评论量较大，楼中楼只展开了回复最多的 "
                        f"{fetch_info['sub_roots_expanded']} 条根评论，"
                        f"另有 {fetch_info['sub_roots_skipped']} 条未展开。"
                    )
                if fetch_info["error"]:
                    warnings.append(
                        f"抓取过程中断：{fetch_info['error']}"
                        f"结果基于已抓到的 {len(comments)} 条评论。"
                    )
                if len(comments) >= max_comments:
                    warnings.append(f"达到抓取上限 {max_comments} 条，结果只覆盖这部分评论。")
            else:
                self._send_json(400, {
                    "error": f"不支持的 mode：{mode!r}，必须是 jsonl 或 bv"
                })
                return

            result = audit_comments(
                comments, analyze_text, meta=meta, baseline=BASELINE,
            )
            result["warnings"] = warnings + list(result.get("warnings") or [])
            self._send_json(200, result)
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})
        except RuntimeError as exc:
            logging.warning("audit failed: %s", exc)
            self._send_json(502, {"error": str(exc)})
        except Exception:
            logging.error("audit failed\n%s", traceback.format_exc())
            self._send_json(500, {
                "error": "服务端内部错误（已记录日志），请稍后重试；"
                         "如果持续出现，请改用 JSONL 上传。"
            })

    def _handle_export_bv(self) -> None:
        """本地抓取 BV 评论并返回可上传云端的 JSONL 文本。"""
        payload = self._read_json_body(1024 * 1024)
        if payload is None:
            return
        bv_text = str(payload.get("bv") or "").strip()
        match = _BV_RE.search(bv_text)
        if not match:
            self._send_json(400, {
                "error": f"无法识别 BV 号：{bv_text[:40]!r}，请检查格式"
            })
            return
        bv = match.group(0)

        try:
            pages = int(payload.get("pages") or MAX_BV_PAGES)
        except (TypeError, ValueError):
            pages = MAX_BV_PAGES
        try:
            max_comments = int(payload.get("max_comments") or MAX_BV_COMMENTS)
        except (TypeError, ValueError):
            max_comments = MAX_BV_COMMENTS
        pages = max(1, min(MAX_BV_PAGES, pages))
        max_comments = max(50, min(MAX_BV_COMMENTS, max_comments))
        include_replies = bool(payload.get("include_replies", True))

        try:
            comments, title, info = fetch_bv_comments(
                bv, pages, include_replies, max_comments,
            )
        except RuntimeError as exc:
            self._send_json(502, {"error": str(exc)})
            return
        except Exception:  # noqa: BLE001 - 导出失败给出可读提示
            logging.error("export failed\n%s", traceback.format_exc())
            self._send_json(500, {
                "error": "导出失败（已记录日志），请稍后重试。"
            })
            return

        if not comments:
            detail = info.get("error") or (
                "BV 号可能无效、评论区关闭，或接口被风控。"
            )
            body = {"error": f"没有抓到评论：{detail}"}
            if info.get("error_detail"):
                body["detail"] = info["error_detail"]
            self._send_json(502, body)
            return

        warnings: list[str] = []
        if info.get("timed_out"):
            warnings.append(
                f"抓取达到 {info['budget_seconds']} 秒上限，"
                f"只导出了已抓到的 {len(comments)} 条。"
            )
        if info.get("sub_roots_skipped"):
            warnings.append(
                f"楼中楼只展开了回复最多的 {info['sub_roots_expanded']} 条根评论，"
                f"另有 {info['sub_roots_skipped']} 条未展开。"
            )
        if info.get("error"):
            warnings.append(
                f"抓取过程中断：{info['error']}只导出已抓到的部分。"
            )

        filename = f"bclens-{bv}-{pages}p-{len(comments)}.jsonl"
        self._send_json(200, {
            "bvid": bv,
            "title": title,
            "count": len(comments),
            "pages": pages,
            "include_replies": include_replies,
            "truncated": (
                len(comments) >= max_comments or bool(info.get("timed_out"))
            ),
            "filename": filename,
            "content": comments_to_jsonl(comments, bv, title),
            "warnings": warnings,
        })

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/api/audit":
            self._handle_audit()
            return
        if path == "/api/export_bv":
            self._handle_export_bv()
            return
        self._send_json(404, {"error": "未找到"})

    def log_message(self, fmt: str, *args) -> None:
        # 只记录请求行与状态码，不记录任何正文。
        sys.stderr.write("[radar] " + (fmt % args) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="bclens 争议雷达 P1 评论区体检")
    default_host = os.environ.get("HOST", "127.0.0.1")
    try:
        default_port = int(os.environ.get("PORT", "8765"))
    except ValueError:
        default_port = 8765
    parser.add_argument("--host", default=default_host, help="监听地址（默认读 HOST，否则 127.0.0.1）")
    parser.add_argument("--port", type=int, default=default_port, help="端口（默认读 PORT，否则 8765）")
    parser.add_argument("--no-preload", action="store_true", help="启动时不预加载引擎")
    args = parser.parse_args()

    if not args.no_preload:
        print("正在预加载 bclens 规则引擎……", flush=True)
        get_engine()

    httpd = ThreadingHTTPServer((args.host, args.port), RadarHandler)
    httpd.daemon_threads = True
    print(f"bclens 争议雷达已启动：http://{args.host}:{args.port}", flush=True)
    print("评论只在请求内存中处理，不落库；Ctrl+C 停止。", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
