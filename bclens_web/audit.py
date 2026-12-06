# -*- coding: utf-8 -*-
"""评论区体检：逐条判定结果的聚合层。

只做聚合，不碰网络、不写数据库。输入是 ``Comment`` 列表和逐条分析函数，
输出时间线、争议楼、圈层构成、反讽画像和基线对比。

争议口径与单条快检完全一致：直接复用 ``app.analyze_text`` 的
``controversy.score`` / ``sentiment.irony`` / ``signals``，避免两套分数。
"""

from __future__ import annotations

import collections
import datetime
import inspect
import math
import statistics
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

from bclens.models import Comment

GROUP_LABELS: Dict[str, str] = {
    "gender": "性别/婚恋",
    "fandom": "饭圈",
    "acg": "二次元/游戏",
    "region": "地域",
    "edu": "学历/职业",
    "general": "通用冲突",
    "other": "其他",
}
CIRCLE_ORDER = ["gender", "fandom", "acg", "region", "edu", "general", "other"]
CONCRETE_GROUPS = ("gender", "fandom", "acg", "region", "edu")

SENTIMENT_LABELS: Dict[str, str] = {"neg": "负面", "neu": "中性", "pos": "正面"}
SENTIMENT_COLORS: Dict[str, str] = {"neg": "#b91c1c", "neu": "#b8ab97", "pos": "#0f766e"}
INTENSITY_LABELS: Dict[str, str] = {
    "mild": "轻微",
    "medium": "中等",
    "strong": "强烈",
    "extreme": "极端",
}
INTENSITY_ORDER = ["mild", "medium", "strong", "extreme"]

# 圈层归类：优先使用词库的 group 字段；没有 group 的老词条按词表和释义兜底。
# 这些集合只用于聚合展示，不参与打分。
GENDER_TERMS = {
    "集美", "小仙女", "小仙男", "普信男", "普信女", "龟男", "龟楠", "女拳",
    "男拳", "拳师", "田园女", "田园女权", "婚驴", "娇妻", "雌竞", "下头男",
    "下头女", "国男", "国女", "幕刃", "母狗", "直男癌", "凤凰男", "扶弟魔",
    "孔雀女", "绿茶婊", "白莲花", "娘炮", "沸羊羊", "体重卡车", "金针菇",
    "男凝", "女凝", "顺直", "打拳", "彩礼", "生育机器", "子宫", "绝育",
    "普信", "媚男", "厌女", "男宝", "女宝",
}
FANDOM_TERMS = {
    "毒唯", "私生饭", "控评", "反黑", "打投", "拉踩", "提纯", "虐粉", "撕番",
    "塌房", "披皮", "对家", "粉籍", "开除粉籍", "挂黑", "数据女工", "饭圈",
    "唯粉", "团粉", "CP粉", "站姐", "代拍", "应援", "集资", "番位", "蹭热度",
}
ACG_TERMS = {
    "原批", "米孝子", "米卫兵", "粥批", "舟卫兵", "农批", "库狗", "鸣批",
    "麻辣仙人", "结晶粉", "查成分", "开盒", "盒武器", "塔照", "岁月史书",
    "赛博猎巫", "策划飞马", "二游", "二次元", "游戏", "玩家", "抽卡", "卡池",
    "米哈游", "库洛", "鹰角", "原神", "明日方舟", "鸣潮", "崩坏", "绝区零",
}
REGION_TERMS = {
    "地域黑", "地图炮", "偷井盖", "捞翔", "沙东", "东百", "白完", "京爷",
    "沪爷", "广坎达", "硬盘", "南蛮", "北佬", "乡巴佬", "小地方", "外地人",
}
EDU_TERMS = {
    "做题家", "985废物", "学历歧视", "第一学历", "厂妹", "厂狗", "工贼",
    "精神资本家", "砖家", "叫兽", "高华", "润人", "香蕉人", "三和大神",
    "全职儿女", "小镇做题家", "大专", "本科", "研究生", "考公", "考研",
}


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _truncate(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit] + "…"


def _ratio(part: int, whole: int) -> float:
    return round(part / whole, 4) if whole else 0.0


def group_for_signal(signal: Dict[str, Any]) -> str:
    """给一个信号归圈层；显式 group 优先，否则按词表和释义推断。"""
    explicit = (signal.get("group") or "").strip()
    if explicit in GROUP_LABELS:
        return explicit

    term = str(signal.get("label") or signal.get("term") or "")
    note = str(signal.get("note") or "")
    if term in GENDER_TERMS:
        return "gender"
    if term in FANDOM_TERMS:
        return "fandom"
    if term in ACG_TERMS:
        return "acg"
    if term in REGION_TERMS:
        return "region"
    if term in EDU_TERMS:
        return "edu"

    text = term + " " + note
    if any(k in text for k in ("性别", "女性", "男性", "婚恋", "彩礼", "生育", "厌女", "媚男")):
        return "gender"
    if any(k in text for k in ("饭圈", "粉丝", "偶像", "爱豆", "应援", "番位")):
        return "fandom"
    if any(k in text for k in ("游戏", "玩家", "二次元", "动漫", "抽卡", "卡池")):
        return "acg"
    if any(k in text for k in ("地域", "省份", "地图炮", "外地", "本地")):
        return "region"
    if any(k in text for k in ("学历", "职业", "学校", "考研", "考公", "工厂", "白领")):
        return "edu"
    category = signal.get("category")
    if category in ("identity", "generalization", "rhetoric"):
        return "general"
    return "other"


def _intensity_key(value: float) -> str:
    if value >= 0.85:
        return "extreme"
    if value >= 0.6:
        return "strong"
    if value >= 0.3:
        return "medium"
    return "mild"


def _comment_row(comment: Comment, result: Dict[str, Any]) -> Dict[str, Any]:
    signals = result.get("signals") or []
    sentiment = result.get("sentiment") or {}
    sent_label = str(sentiment.get("label") or "neu")
    if sent_label not in SENTIMENT_LABELS:
        sent_label = "neu"
    sent_norm = _safe_float(sentiment.get("normalized"))
    sent_literal = _safe_float(sentiment.get("literal"), sent_norm)
    sent_intensity = max(0.0, _safe_float(sentiment.get("intensity")))
    intensity_key = _intensity_key(sent_intensity)
    sent_uncertainty = max(0.0, min(1.0, _safe_float(sentiment.get("uncertainty"), 0.5)))
    context_used = sentiment.get("context_used") or []
    if not isinstance(context_used, list):
        context_used = []
    group_weight: Dict[str, float] = collections.defaultdict(float)
    group_hits: Dict[str, int] = collections.Counter()
    for signal in signals:
        group = group_for_signal(signal)
        if group not in GROUP_LABELS:
            group = "other"
        group_hits[group] += 1
        group_weight[group] += max(0.1, _safe_float(signal.get("weight"), 1.0))

    dominant = max(group_weight, key=group_weight.get) if group_weight else "other"
    irony_score = max(0.0, min(1.0, _safe_float((result.get("sentiment") or {}).get("irony"))))
    has_irony_signal = any(s.get("category") == "irony" for s in signals)
    ctime = int(comment.ctime or 0)
    if ctime <= 0:
        ctime = 0

    return {
        "rpid": int(comment.rpid or 0),
        "root": int(comment.root or 0),
        "parent": int(comment.parent or 0),
        "mid": int(comment.mid or 0),
        "uname": (comment.uname or "").strip(),
        "content": (comment.content or "").strip(),
        "ctime": ctime,
        "like": max(0, int(comment.like or 0)),
        "score": int((result.get("controversy") or {}).get("score") or 0),
        "level": (result.get("controversy") or {}).get("level") or "low",
        "level_label": (result.get("controversy") or {}).get("level_label") or "低风险",
        "irony_score": round(irony_score, 3),
        "irony": bool(irony_score >= 0.5 or has_irony_signal),
        "sentiment": sent_label,
        "sentiment_label": SENTIMENT_LABELS[sent_label],
        "sentiment_norm": round(sent_norm, 3),
        "literal_norm": round(sent_literal, 3),
        "literal_label": str(sentiment.get("literal_label") or ""),
        "sentiment_intensity": round(sent_intensity, 3),
        "sentiment_intensity_key": intensity_key,
        "sentiment_intensity_label": INTENSITY_LABELS[intensity_key],
        "sentiment_confidence": round(
            max(0.0, min(1.0, _safe_float(sentiment.get("confidence")))), 3
        ),
        "uncertainty": round(sent_uncertainty, 3),
        "confidence_level": str(sentiment.get("confidence_level") or "medium"),
        "confidence_label": str(sentiment.get("confidence_label") or "中等置信"),
        "reported": bool(sentiment.get("reported")),
        "context_used": [str(item) for item in context_used],
        "dominant_group": dominant,
        "group_hits": dict(group_hits),
        "signals": [
            {
                "term": s.get("term", ""),
                "label": s.get("label", ""),
                "category": s.get("category", ""),
                "group": group_for_signal(s),
                "weight": round(_safe_float(s.get("weight"), 1.0), 2),
                "note": s.get("note", ""),
            }
            for s in signals
        ],
    }


def _resolve_threads(rows: Sequence[Dict[str, Any]]) -> None:
    """给每条评论补上 thread_id（根评论 rpid）。容错缺失 root/parent 的 JSONL。"""
    by_id = {row["rpid"]: row for row in rows if row["rpid"] > 0}
    cache: Dict[int, int] = {}

    def find_root(rid: int, seen: Optional[set[int]] = None) -> int:
        if rid in cache:
            return cache[rid]
        seen = seen or set()
        if rid in seen or not rid:
            return rid or 0
        seen.add(rid)
        row = by_id.get(rid)
        if not row:
            cache[rid] = rid
            return rid
        nxt = int(row.get("root") or 0)
        if nxt and nxt != rid:
            root = find_root(nxt, seen)
        else:
            parent = int(row.get("parent") or 0)
            root = find_root(parent, seen) if parent and parent != rid else rid
        cache[rid] = root
        return root

    for row in rows:
        rid = int(row["rpid"] or 0)
        row["thread_id"] = find_root(rid) if rid else 0


def _thread_ranking(rows: Sequence[Dict[str, Any]], limit: int = 10) -> List[Dict[str, Any]]:
    by_id = {row["rpid"]: row for row in rows if row["rpid"] > 0}
    groups: Dict[int, List[Dict[str, Any]]] = collections.defaultdict(list)
    for row in rows:
        groups[int(row.get("thread_id") or row["rpid"] or 0)].append(row)

    result: List[Dict[str, Any]] = []
    for tid, items in groups.items():
        items = sorted(items, key=lambda r: (r["ctime"] or 0, r["rpid"]))
        root_row = by_id.get(tid)
        if root_row is None:
            root_row = items[0]
        scores = [int(r["score"]) for r in items]
        max_score = max(scores) if scores else 0
        avg_score = round(sum(scores) / len(scores), 1) if scores else 0.0
        high_count = sum(1 for s in scores if s >= 45)
        extreme_count = sum(1 for s in scores if s >= 70)
        irony_count = sum(1 for r in items if r["irony"])
        likes = sum(int(r["like"]) for r in items)
        participants = len({
            (r["mid"] if r["mid"] else r["uname"] or f"row-{i}")
            for i, r in enumerate(items)
        })
        terms: collections.Counter = collections.Counter()
        for row in items:
            for signal in row["signals"]:
                if signal.get("category") == "structure":
                    continue
                term = signal.get("label") or signal.get("term")
                if term:
                    terms[term] += 1
        hottest = max(items, key=lambda r: (r["score"], r["like"]))

        result.append({
            "root_id": tid,
            "root_text": _truncate(root_row["content"] or "（根评论未包含在数据中）", 180),
            "root_uname": root_row["uname"],
            "root_like": int(root_row["like"]),
            "total": len(items),
            "reply_count": max(0, len(items) - 1),
            "max_score": max_score,
            "avg_score": avg_score,
            "high_count": high_count,
            "extreme_count": extreme_count,
            "irony_count": irony_count,
            "likes": likes,
            "participants": participants,
            "top_terms": [{"term": t, "count": n} for t, n in terms.most_common(5)],
            "sample": {
                "content": _truncate(hottest["content"], 150),
                "uname": hottest["uname"],
                "score": hottest["score"],
                "like": hottest["like"],
            },
            "score": max_score,
        })

    result.sort(key=lambda x: (-x["max_score"], -x["high_count"],
                               -x["total"], -x["likes"]))
    for index, item in enumerate(result[:limit], start=1):
        item["rank"] = index
    return result[:limit]


def _timeline(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    dated = [r for r in rows if int(r.get("ctime") or 0) > 0]
    if not dated:
        return {"points": [], "granularity": "none", "start": "", "end": "",
                "unknown_count": len(rows), "span_days": 0}

    lo = min(int(r["ctime"]) for r in dated)
    hi = max(int(r["ctime"]) for r in dated)
    span = max(0, hi - lo)
    days = span / 86400

    if span <= 2 * 86400:
        step, fmt, granularity = 3600, "%m-%d %H:%M", "hour"
    elif days <= 120:
        step, fmt, granularity = 86400, "%m-%d", "day"
    elif days <= 730:
        step, fmt, granularity = 7 * 86400, "%Y-%m-%d", "week"
    else:
        step, fmt, granularity = 30 * 86400, "%Y-%m", "month"

    buckets: Dict[int, List[Dict[str, Any]]] = collections.defaultdict(list)
    for row in dated:
        buckets[int(row["ctime"]) // step * step].append(row)

    points: List[Dict[str, Any]] = []
    for key in sorted(buckets):
        items = buckets[key]
        scores = [int(r["score"]) for r in items]
        high = sum(1 for s in scores if s >= 45)
        extreme = sum(1 for s in scores if s >= 70)
        neg = sum(1 for r in items if r["sentiment"] == "neg")
        neu = sum(1 for r in items if r["sentiment"] == "neu")
        pos = sum(1 for r in items if r["sentiment"] == "pos")
        norms = [float(r["sentiment_norm"]) for r in items]
        points.append({
            "ts": key,
            "label": time.strftime(fmt, time.localtime(key)),
            "total": len(items),
            "avg_score": round(sum(scores) / len(items), 1) if items else 0.0,
            "max_score": max(scores) if scores else 0,
            "high": high,
            "extreme": extreme,
            "hot_ratio": _ratio(high, len(items)),
            "irony_count": sum(1 for r in items if r["irony"]),
            "irony_ratio": _ratio(sum(1 for r in items if r["irony"]), len(items)),
            "neg": neg,
            "neu": neu,
            "pos": pos,
            "neg_share": _ratio(neg, len(items)),
            "neu_share": _ratio(neu, len(items)),
            "pos_share": _ratio(pos, len(items)),
            "avg_sentiment": round(sum(norms) / len(norms), 3) if norms else 0.0,
            "likes": sum(int(r["like"]) for r in items),
        })

    # 极端情况下合并到不超过 80 个点，避免横轴过密
    if len(points) > 80:
        merged: List[Dict[str, Any]] = []
        stride = math.ceil(len(points) / 80)
        for i in range(0, len(points), stride):
            chunk = points[i:i + stride]
            total = sum(p["total"] for p in chunk)
            high = sum(p["high"] for p in chunk)
            irony_count = sum(p["irony_count"] for p in chunk)
            neg = sum(p["neg"] for p in chunk)
            neu = sum(p["neu"] for p in chunk)
            pos = sum(p["pos"] for p in chunk)
            merged.append({
                "ts": chunk[0]["ts"],
                "label": chunk[0]["label"],
                "total": total,
                "avg_score": round(sum(p["avg_score"] * p["total"] for p in chunk) / total, 1) if total else 0.0,
                "max_score": max(p["max_score"] for p in chunk),
                "high": high,
                "extreme": sum(p["extreme"] for p in chunk),
                "hot_ratio": _ratio(high, total),
                "irony_count": irony_count,
                "irony_ratio": _ratio(irony_count, total),
                "neg": neg,
                "neu": neu,
                "pos": pos,
                "neg_share": _ratio(neg, total),
                "neu_share": _ratio(neu, total),
                "pos_share": _ratio(pos, total),
                "avg_sentiment": round(
                    sum(p["avg_sentiment"] * p["total"] for p in chunk) / total, 3
                ) if total else 0.0,
                "likes": sum(p["likes"] for p in chunk),
            })
        points = merged

    return {
        "points": points,
        "granularity": granularity,
        "start": points[0]["label"] if points else "",
        "end": points[-1]["label"] if points else "",
        "unknown_count": len(rows) - len(dated),
        "span_days": round(days, 1),
    }


def _circle_stats(rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """圈层构成只统计“能归到具体圈层”的评论。

    绝大多数评论只是普通表态，没有身份标签。把它们算成“其他”会把
    性别/饭圈/游戏等真正的圈层信号稀释到看不见，所以分母用
    ``labeled_total``，同时单独给出 ``coverage``。
    """
    total = len(rows)
    comment_counts: collections.Counter = collections.Counter()
    signal_counts: collections.Counter = collections.Counter()
    score_sums: Dict[str, float] = collections.defaultdict(float)
    terms: Dict[str, collections.Counter] = collections.defaultdict(collections.Counter)

    concrete_groups = {"gender", "fandom", "acg", "region", "edu"}
    for row in rows:
        group = row.get("dominant_group") or "other"
        comment_counts[group] += 1
        score_sums[group] += int(row["score"])
        for signal in row["signals"]:
            signal_group = signal.get("group") or "other"
            if signal_group not in GROUP_LABELS:
                signal_group = "other"
            signal_counts[signal_group] += 1
            term = signal.get("label") or signal.get("term")
            if term:
                terms[signal_group][term] += 1

    labeled_total = sum(comment_counts.get(g, 0) for g in concrete_groups)
    ordered = [g for g in CIRCLE_ORDER if comment_counts.get(g) or signal_counts.get(g)]
    rows_out: List[Dict[str, Any]] = []
    for group in ordered:
        count = int(comment_counts.get(group, 0))
        if group not in concrete_groups:
            # 通用/其他只作为“未识别圈层”的兜底，不参与圈层占比的分母。
            share = 0.0
        else:
            share = _ratio(count, labeled_total)
        rows_out.append({
            "key": group,
            "label": GROUP_LABELS[group],
            "comments": count,
            "share": share,
            "share_of_all": _ratio(count, total),
            "signal_hits": int(signal_counts.get(group, 0)),
            "avg_score": round(score_sums.get(group, 0.0) / count, 1) if count else 0.0,
            "top_terms": [{"term": t, "count": n} for t, n in terms[group].most_common(6)],
        })

    rows_out.sort(key=lambda x: (-x["comments"], CIRCLE_ORDER.index(x["key"])))
    return {
        "total": total,
        "labeled_total": labeled_total,
        "coverage": _ratio(labeled_total, total),
        "items": rows_out,
        "dominant_share": _ratio(max((comment_counts.get(g, 0) for g in concrete_groups), default=0),
                                 labeled_total),
    }


def _irony_stats(rows: Sequence[Dict[str, Any]], limit: int = 4) -> Dict[str, Any]:
    total = len(rows)
    ironic = [r for r in rows if r["irony"]]
    terms: collections.Counter = collections.Counter()
    for row in rows:
        for signal in row["signals"]:
            if signal.get("category") == "irony":
                term = signal.get("label") or signal.get("term")
                if term:
                    terms[term] += 1

    samples = sorted(ironic, key=lambda r: (-r["irony_score"], -r["like"]))[:limit]
    return {
        "count": len(ironic),
        "ratio": _ratio(len(ironic), total),
        "avg_score": round(sum(r["irony_score"] for r in rows) / total, 3) if total else 0.0,
        "signal_comment_ratio": _ratio(
            sum(1 for r in rows if any(s.get("category") == "irony" for s in r["signals"])),
            total,
        ),
        "top_terms": [{"term": t, "count": n} for t, n in terms.most_common(8)],
        "samples": [{
            "content": _truncate(r["content"], 180),
            "uname": r["uname"],
            "score": r["score"],
            "irony": r["irony_score"],
            "like": r["like"],
        } for r in samples],
    }


def _emotion_stats(rows: Sequence[Dict[str, Any]], limit: int = 8) -> Dict[str, Any]:
    """负面/中性/正面分布、情绪强度分布和高频情绪词。"""
    total = len(rows)
    counts = collections.Counter(r["sentiment"] for r in rows)
    norms = [float(r["sentiment_norm"]) for r in rows]
    intensities = [float(r["sentiment_intensity"]) for r in rows]
    intensity_counts = collections.Counter(r["sentiment_intensity_key"] for r in rows)
    uncertainties = [float(r.get("uncertainty") or 0.0) for r in rows]
    uncertain_count = sum(1 for value in uncertainties if value >= 0.6)
    confidence_counts = collections.Counter(
        r.get("confidence_level") or "medium" for r in rows
    )

    neg_terms: collections.Counter = collections.Counter()
    pos_terms: collections.Counter = collections.Counter()
    for row in rows:
        if row["sentiment"] == "neg":
            bucket = neg_terms
        elif row["sentiment"] == "pos":
            bucket = pos_terms
        else:
            continue
        for signal in row["signals"]:
            if signal.get("category") == "structure":
                continue
            term = signal.get("label") or signal.get("term")
            if term:
                bucket[term] += 1

    neg_rows = [r for r in rows if r["sentiment"] == "neg"]
    samples = sorted(
        neg_rows,
        key=lambda r: (r["sentiment_norm"], -r["irony_score"], -r["like"]),
    )[:limit]

    def share(key: str) -> float:
        return _ratio(int(counts.get(key, 0)), total)

    return {
        "total": total,
        "counts": {key: int(counts.get(key, 0)) for key in ("neg", "neu", "pos")},
        "shares": {key: share(key) for key in ("neg", "neu", "pos")},
        "labels": dict(SENTIMENT_LABELS),
        "colors": dict(SENTIMENT_COLORS),
        "avg_sentiment": round(sum(norms) / total, 3) if total else 0.0,
        "avg_intensity": round(sum(intensities) / total, 3) if total else 0.0,
        "avg_uncertainty": round(sum(uncertainties) / total, 3) if total else 0.0,
        "uncertain_count": uncertain_count,
        "uncertain_share": _ratio(uncertain_count, total),
        "confidence": [
            {"key": key, "count": int(confidence_counts.get(key, 0)),
             "share": _ratio(int(confidence_counts.get(key, 0)), total)}
            for key in ("high", "medium", "low")
        ],
        "intensity": [
            {
                "key": key,
                "label": INTENSITY_LABELS[key],
                "count": int(intensity_counts.get(key, 0)),
                "share": _ratio(int(intensity_counts.get(key, 0)), total),
            }
            for key in INTENSITY_ORDER
        ],
        "negative_terms": [{"term": t, "count": n} for t, n in neg_terms.most_common(8)],
        "positive_terms": [{"term": t, "count": n} for t, n in pos_terms.most_common(8)],
        "samples": [{
            "content": _truncate(r["content"], 160),
            "uname": r["uname"],
            "sentiment": r["sentiment"],
            "sentiment_label": r["sentiment_label"],
            "sentiment_norm": r["sentiment_norm"],
            "literal_label": r.get("literal_label") or "",
            "intensity_label": r["sentiment_intensity_label"],
            "uncertainty": r.get("uncertainty", 0.0),
            "confidence_label": r.get("confidence_label") or "",
            "irony": r["irony_score"],
            "like": r["like"],
        } for r in samples],
    }


def _row_group_terms(row: Dict[str, Any], group: str) -> List[str]:
    """返回一条评论里属于某个圈层的高频词（按权重降序）。"""
    items = [
        s for s in row["signals"]
        if (s.get("group") or "other") == group
        and s.get("category") != "structure"
        and (s.get("label") or s.get("term"))
    ]
    items.sort(key=lambda s: (-_safe_float(s.get("weight"), 1.0), s.get("start", 0)))
    out: List[str] = []
    for signal in items:
        term = signal.get("label") or signal.get("term")
        if term and term not in out:
            out.append(term)
    return out


def _opposition_stats(rows: Sequence[Dict[str, Any]], limit: int = 10) -> Dict[str, Any]:
    """圈层对立结构：谁在回复谁，以及跨圈层高频词对。

    矩阵口径：一条回复的 dominant_group -> 被回复根评论的 dominant_group。
    只有双方都能识别到具体圈层时才计入，避免“其他/通用”把结构冲淡。
    词对口径：同一条评论内跨圈层共现，或回复与根评论之间的跨圈层组合。
    """
    by_id = {row["rpid"]: row for row in rows if row["rpid"] > 0}
    dominant_counts: collections.Counter = collections.Counter()
    for row in rows:
        group = row.get("dominant_group") or "other"
        if group in CONCRETE_GROUPS:
            dominant_counts[group] += 1

    edges: collections.Counter = collections.Counter()
    labeled_replies = 0
    same_group = 0
    cross_group = 0
    pair_counts: Dict[tuple, Dict[str, Any]] = {}

    def add_pair(a: str, ga: str, b: str, gb: str, scope: str) -> None:
        if not a or not b or a == b or ga == gb:
            return
        if a < b:
            key = (a, b, ga, gb)
        else:
            key = (b, a, gb, ga)
        entry = pair_counts.get(key)
        if entry is None:
            entry = {
                "a": key[0],
                "b": key[1],
                "group_a": key[2],
                "group_b": key[3],
                "group_a_label": GROUP_LABELS.get(key[2], key[2]),
                "group_b_label": GROUP_LABELS.get(key[3], key[3]),
                "count": 0,
                "scopes": set(),
            }
            pair_counts[key] = entry
        entry["count"] += 1
        entry["scopes"].add(scope)

    # 同一条评论内的跨圈层共现
    for row in rows:
        groups = {
            (s.get("group") or "other")
            for s in row["signals"]
            if (s.get("group") or "other") in CONCRETE_GROUPS
        }
        if len(groups) < 2:
            continue
        top_terms = {g: _row_group_terms(row, g)[:1] for g in groups}
        ordered = [g for g in CIRCLE_ORDER if g in groups]
        for i, ga in enumerate(ordered):
            for gb in ordered[i + 1:]:
                ta = top_terms[ga][0] if top_terms[ga] else ""
                tb = top_terms[gb][0] if top_terms[gb] else ""
                add_pair(ta, ga, tb, gb, "comment")

    # 回复 -> 根评论的有向对立
    for row in rows:
        root_id = int(row.get("root") or 0)
        if not root_id or root_id == row["rpid"]:
            continue
        root = by_id.get(root_id)
        if root is None:
            continue
        g_from = row.get("dominant_group") or "other"
        g_to = root.get("dominant_group") or "other"
        if g_from not in CONCRETE_GROUPS or g_to not in CONCRETE_GROUPS:
            continue
        labeled_replies += 1
        edges[(g_from, g_to)] += 1
        if g_from == g_to:
            same_group += 1
            continue
        cross_group += 1
        terms_from = _row_group_terms(row, g_from)
        terms_to = _row_group_terms(root, g_to)
        add_pair(
            terms_from[0] if terms_from else "",
            g_from,
            terms_to[0] if terms_to else "",
            g_to,
            "thread",
        )

    nodes = [
        {
            "key": group,
            "label": GROUP_LABELS[group],
            "comments": int(dominant_counts.get(group, 0)),
        }
        for group in CIRCLE_ORDER
        if group in CONCRETE_GROUPS and (dominant_counts.get(group) or any(
            key[0] == group or key[1] == group for key in edges
        ))
    ]

    matrix_rows = [
        {
            "from": g_from,
            "from_label": GROUP_LABELS[g_from],
            "to": g_to,
            "to_label": GROUP_LABELS[g_to],
            "count": count,
            "same": g_from == g_to,
        }
        for (g_from, g_to), count in sorted(
            edges.items(), key=lambda item: (-item[1], item[0][0], item[0][1])
        )
    ]
    cross_edges = [item for item in matrix_rows if not item["same"]][:limit]

    pairs: List[Dict[str, Any]] = []
    for entry in pair_counts.values():
        pairs.append({
            "a": entry["a"],
            "b": entry["b"],
            "group_a": entry["group_a"],
            "group_a_label": entry["group_a_label"],
            "group_b": entry["group_b"],
            "group_b_label": entry["group_b_label"],
            "count": entry["count"],
            "scopes": sorted(entry["scopes"]),
        })
    pairs.sort(key=lambda item: (-item["count"], item["a"]))
    pairs = pairs[:12]

    return {
        "total": len(rows),
        "nodes": nodes,
        "matrix": matrix_rows,
        "edges": cross_edges,
        "term_pairs": pairs,
        "labeled_replies": labeled_replies,
        "same_group": same_group,
        "cross_group": cross_group,
        "cross_ratio": _ratio(cross_group, labeled_replies),
        "coverage": _ratio(labeled_replies, len(rows)),
    }


def _overview(rows: Sequence[Dict[str, Any]], circles: Dict[str, Any],
              irony: Dict[str, Any], emotion: Dict[str, Any],
              opposition: Dict[str, Any]) -> Dict[str, Any]:
    total = len(rows)
    scores = sorted(int(r["score"]) for r in rows)
    high = sum(1 for s in scores if s >= 45)
    extreme = sum(1 for s in scores if s >= 70)
    low = sum(1 for s in scores if s < 25)
    roots = sum(1 for r in rows if not r["root"] and not r["parent"])
    participants = len({
        (r["mid"] if r["mid"] else r["uname"] or f"row-{i}")
        for i, r in enumerate(rows)
    })
    total_likes = sum(int(r["like"]) for r in rows)
    metrics = {
        "total": total,
        "avg_score": round(sum(scores) / total, 1) if total else 0.0,
        "median_score": round(statistics.median(scores), 1) if scores else 0.0,
        "max_score": max(scores) if scores else 0,
        "high_ratio": _ratio(high, total),
        "extreme_ratio": _ratio(extreme, total),
        "low_ratio": _ratio(low, total),
        "irony_ratio": irony["ratio"],
        "avg_irony": irony["avg_score"],
        "root_ratio": _ratio(roots, total),
        "avg_likes": round(total_likes / total, 1) if total else 0.0,
        "circle_coverage": circles["coverage"],
        "negative_share": emotion["shares"]["neg"],
        "neutral_share": emotion["shares"]["neu"],
        "positive_share": emotion["shares"]["pos"],
        "avg_sentiment": emotion["avg_sentiment"],
        "avg_intensity": emotion["avg_intensity"],
        "avg_uncertainty": emotion["avg_uncertainty"],
        "uncertain_share": emotion["uncertain_share"],
        "reported_ratio": _ratio(sum(1 for r in rows if r.get("reported")), total),
        "cross_group_ratio": opposition["cross_ratio"],
        "circle_shares": {
            item["key"]: item["share"]
            for item in circles["items"]
            if item["key"] not in ("other", "general")
        },
    }
    return {
        "total": total,
        "roots": roots,
        "replies": total - roots,
        "high": high,
        "extreme": extreme,
        "low": low,
        "participants": participants,
        "total_likes": total_likes,
        "avg_score": metrics["avg_score"],
        "median_score": metrics["median_score"],
        "max_score": metrics["max_score"],
        "high_ratio": metrics["high_ratio"],
        "extreme_ratio": metrics["extreme_ratio"],
        "low_ratio": metrics["low_ratio"],
        "negative": emotion["counts"]["neg"],
        "neutral": emotion["counts"]["neu"],
        "positive": emotion["counts"]["pos"],
        "negative_share": metrics["negative_share"],
        "neutral_share": metrics["neutral_share"],
        "positive_share": metrics["positive_share"],
        "avg_sentiment": metrics["avg_sentiment"],
        "avg_intensity": metrics["avg_intensity"],
        "avg_uncertainty": metrics["avg_uncertainty"],
        "uncertain_share": metrics["uncertain_share"],
        "cross_group_ratio": metrics["cross_group_ratio"],
        "metrics": metrics,
    }


def compare_baseline(current_metrics: Dict[str, Any],
                     baseline: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not baseline:
        return None
    base_metrics = baseline.get("metrics") or {}
    if not base_metrics:
        return None
    keys = ["negative_share", "positive_share", "neutral_share", "avg_sentiment",
            "avg_intensity", "avg_uncertainty", "uncertain_share", "reported_ratio",
            "cross_group_ratio", "irony_ratio", "avg_score", "high_ratio",
            "extreme_ratio", "avg_irony", "avg_likes", "root_ratio"]
    deltas = {}
    for key in keys:
        if key in current_metrics and key in base_metrics:
            deltas[key] = round(_safe_float(current_metrics[key]) -
                                _safe_float(base_metrics[key]), 4)
    base_circles = base_metrics.get("circle_shares") or {}
    cur_circles = current_metrics.get("circle_shares") or {}
    circle_deltas = {
        key: round(_safe_float(cur_circles.get(key)) - _safe_float(base_circles.get(key)), 4)
        for key in set(base_circles) | set(cur_circles)
    }
    return {
        "name": baseline.get("name") or "历史基线",
        "source": baseline.get("source") or "",
        "updated": baseline.get("updated") or "",
        "total": baseline.get("total") or base_metrics.get("total") or 0,
        "metrics": base_metrics,
        "deltas": deltas,
        "circle_deltas": circle_deltas,
    }


def audit_comments(
    comments: Sequence[Comment],
    analyze_func: Callable[[str], Dict[str, Any]],
    meta: Optional[Dict[str, Any]] = None,
    baseline: Optional[Dict[str, Any]] = None,
    max_threads: int = 10,
    max_samples: int = 6,
) -> Dict[str, Any]:
    """把评论列表跑成一份体检报告。"""
    started = time.perf_counter()
    rows: List[Dict[str, Any]] = []
    errors = 0
    skipped_empty = 0
    comments = list(comments)

    by_id = {int(c.rpid or 0): c for c in comments if c.rpid}
    thread_map: Dict[int, List[Comment]] = collections.defaultdict(list)
    for comment in comments:
        tid = int(comment.root or comment.parent or comment.rpid or 0)
        thread_map[tid].append(comment)

    try:
        accepts_context = len(inspect.signature(analyze_func).parameters) >= 2
    except (TypeError, ValueError):
        accepts_context = False

    video_title = str((meta or {}).get("title") or (meta or {}).get("video_title") or "")
    for comment in comments:
        text = (comment.content or "").strip()
        if not text:
            skipped_empty += 1
            continue

        parent = by_id.get(int(comment.parent or 0))
        root = by_id.get(int(comment.root or 0))
        tid = int(comment.root or comment.parent or comment.rpid or 0)
        siblings = [c for c in thread_map.get(tid, []) if c.rpid != comment.rpid]
        siblings.sort(key=lambda c: abs(int(c.ctime or 0) - int(comment.ctime or 0)))
        thread_texts = [
            (c.content or "").strip() for c in siblings[:5] if (c.content or "").strip()
        ]
        context = {
            "parent_text": (parent.content or "").strip() if parent else "",
            "root_text": (root.content or "").strip() if root else "",
            "thread_texts": thread_texts,
            "video_title": video_title,
            "reply_to_user": (parent.uname or "").strip() if parent else "",
        }

        try:
            result = analyze_func(text, context) if accepts_context else analyze_func(text)
        except Exception:  # noqa: BLE001 - 单条失败不应中断整片体检
            errors += 1
            continue
        rows.append(_comment_row(comment, result))

    if not rows:
        raise RuntimeError("没有可分析的评论：请检查 JSONL 是否包含 content/text 字段，或 BV 号是否有效。")

    _resolve_threads(rows)
    timeline = _timeline(rows)
    circles = _circle_stats(rows)
    irony = _irony_stats(rows)
    emotion = _emotion_stats(rows)
    opposition = _opposition_stats(rows)
    overview = _overview(rows, circles, irony, emotion, opposition)
    threads = _thread_ranking(rows, limit=max_threads)

    samples = sorted(
        rows,
        key=lambda r: (r["sentiment"] != "neg", r["sentiment_norm"],
                       -r["score"], -r["like"]),
    )[:max_samples]
    sample_rows = [{
        "content": _truncate(r["content"], 200),
        "uname": r["uname"],
        "score": r["score"],
        "level": r["level"],
        "level_label": r["level_label"],
        "sentiment": r["sentiment"],
        "sentiment_label": r["sentiment_label"],
        "sentiment_norm": r["sentiment_norm"],
        "literal_label": r.get("literal_label") or "",
        "intensity_label": r["sentiment_intensity_label"],
        "uncertainty": r.get("uncertainty", 0.0),
        "confidence_label": r.get("confidence_label") or "",
        "reported": bool(r.get("reported")),
        "irony": r["irony_score"],
        "like": r["like"],
        "time": time.strftime("%Y-%m-%d %H:%M", time.localtime(r["ctime"])) if r["ctime"] else "",
        "signals": [
            {"term": s["term"], "category": s["category"], "group": s["group"]}
            for s in sorted(r["signals"], key=lambda x: -x["weight"])[:5]
        ],
    } for r in samples]

    elapsed = int((time.perf_counter() - started) * 1000)
    out_meta = dict(meta or {})
    out_meta.update({
        "engine": "bclens-rule + trigger_lexicon",
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed_ms": elapsed,
        "analyzed": len(rows),
        "errors": errors,
        "skipped_empty": skipped_empty,
    })

    warnings: List[str] = []
    if errors:
        warnings.append(f"{errors} 条评论分析失败，已跳过。")
    if skipped_empty:
        warnings.append(f"{skipped_empty} 条评论正文为空，已跳过。")
    if timeline["unknown_count"]:
        warnings.append(f"{timeline['unknown_count']} 条评论没有 ctime，未进入时间线。")
    if emotion["uncertain_count"]:
        warnings.append(
            f"{emotion['uncertain_count']} 条评论证据不足，已单独统计，建议人工复核。"
        )
    reported_count = sum(1 for r in rows if r.get("reported"))
    if reported_count:
        warnings.append(
            f"{reported_count} 条评论含引用/转述，已按“被引用极性 + 引号外立场”归因。"
        )
    if opposition["labeled_replies"]:
        warnings.append(
            f"{opposition['labeled_replies']} 条回复可识别双方圈层，"
            f"其中跨圈层 {opposition['cross_group']} 条。"
        )

    return {
        "meta": out_meta,
        "overview": overview,
        "timeline": timeline,
        "threads": threads,
        "circles": circles,
        "irony": irony,
        "emotion": emotion,
        "opposition": opposition,
        "samples": sample_rows,
        "baseline": compare_baseline(overview["metrics"], baseline),
        "warnings": warnings,
    }
