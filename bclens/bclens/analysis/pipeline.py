"""分析流水线：把一堆评论变成一份完整的分析结果。

对外只暴露两个东西：:func:`analyze_comments` 和 :class:`AnalysisResult`。
"""

from __future__ import annotations

import collections
import dataclasses
import datetime
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence

from .. import config
from ..models import AnalyzedComment, Comment, VideoMeta
from ..nlp.lexicon import Lexicon, load_default_lexicon
from ..nlp.sentiment import SentimentEngine
from ..nlp.tokenizer import Tokenizer, build_default_tokenizer
from . import aggregate, insight
from .entities import extract_entities
from .newword import known_terms_of
from .rhythm import analyze_rhythm as rhythm_analysis


@dataclasses.dataclass
class AnalysisResult:
    """一次完整分析的产物，报告层直接消费这个对象。"""

    meta: Dict[str, Any] = dataclasses.field(default_factory=dict)
    overview: Dict[str, Any] = dataclasses.field(default_factory=dict)
    audience: Dict[str, Any] = dataclasses.field(default_factory=dict)
    timeline: Dict[str, Any] = dataclasses.field(default_factory=dict)
    words: List[Dict[str, Any]] = dataclasses.field(default_factory=list)
    wordcloud: List[Dict[str, Any]] = dataclasses.field(default_factory=list)
    contrast: Dict[str, List[Dict[str, Any]]] = dataclasses.field(default_factory=dict)
    slang: List[Dict[str, Any]] = dataclasses.field(default_factory=list)
    slang_neg: List[Dict[str, Any]] = dataclasses.field(default_factory=list)
    slang_pos: List[Dict[str, Any]] = dataclasses.field(default_factory=list)
    entities: Dict[str, List[Dict[str, Any]]] = dataclasses.field(default_factory=dict)
    # ---- 被讨论对象（从语料自身抽取，零领域词表；见 analysis/entities.py）----
    discovered: List[Dict[str, Any]] = dataclasses.field(default_factory=list)
    aspects: List[Dict[str, Any]] = dataclasses.field(default_factory=list)
    locations: List[Dict[str, Any]] = dataclasses.field(default_factory=list)
    samples: Dict[str, List[Dict[str, Any]]] = dataclasses.field(default_factory=dict)
    top_liked: List[Dict[str, Any]] = dataclasses.field(default_factory=list)
    sources: List[Dict[str, Any]] = dataclasses.field(default_factory=list)
    # ---- 进阶洞察（见 analysis/insight.py）----
    topics: List[Dict[str, Any]] = dataclasses.field(default_factory=list)
    # ---- 语料自适应（见 nlp/adapt.py）----
    adapted: List[Dict[str, Any]] = dataclasses.field(default_factory=list)
    controversy: List[Dict[str, Any]] = dataclasses.field(default_factory=list)
    shifts: List[Dict[str, Any]] = dataclasses.field(default_factory=list)
    # ---- 节奏：集体对抗行为，见 analysis/rhythm.py ----
    rhythm: Dict[str, Any] = dataclasses.field(default_factory=dict)
    lexicon_stats: Dict[str, Any] = dataclasses.field(default_factory=dict)
    # ---- 语料类型与阈值（决定结论口径，必须写进报告）----
    preset: str = ""
    thresholds: Dict[str, float] = dataclasses.field(default_factory=dict)
    preset_hint: str = ""
    backend: str = ""
    generated_at: str = ""
    comments: List[AnalyzedComment] = dataclasses.field(default_factory=list)

    # ------------------------------------------------------------------
    def summary(self) -> str:
        """控制台可读的中文摘要。"""
        o = self.overview
        name = self.meta.get("title") or self.meta.get("source") or "语料"

        # 受众结构（一级 vs 楼中楼）：两边都有样本才输出，避免除零与缺字段
        _depth = (self.audience or {}).get("by_depth") or {}
        _root, _reply = _depth.get("root") or {}, _depth.get("reply") or {}
        audience_line: List[str] = []
        if _root.get("count") and _reply.get("count"):
            audience_line.append(
                f"受众结构    : 一级评论 正面 {_root.get('pos_ratio', 0):.1%}"
                f" / 高强度 {_root.get('strong_ratio', 0):.1%}"
                f" ｜ 楼中楼 正面 {_reply.get('pos_ratio', 0):.1%}"
                f" / 高强度 {_reply.get('strong_ratio', 0):.1%}")

        # 方面级情绪：把情绪归因到具体话题，这是从「统计」到「洞察」的关键
        aspect_lines: List[str] = []
        solid = [a for a in (self.aspects or []) if a.get("count", 0) >= 6]
        if solid:
            worst = sorted(solid, key=lambda a: a["avg_score"])[:3]
            best = sorted(solid, key=lambda a: -a["avg_score"])[:3]
            aspect_lines.append(
                "痛点话题    : " + " / ".join(
                    f"{a['name']}({a['avg_score']:+.2f}, 负面{a['neg_ratio']:.0%})"
                    for a in worst if a["avg_score"] < 0) or "（无明显痛点）")
            aspect_lines.append(
                "亮点话题    : " + " / ".join(
                    f"{a['name']}({a['avg_score']:+.2f}, 正面{a['pos_ratio']:.0%})"
                    for a in best if a["avg_score"] > 0) or "（无明显亮点）")

        lines = [
            "=" * 62,
            f"分析对象：{name}",
            f"生成时间：{self.generated_at}",
            "=" * 62,
            f"评论总数    : {o.get('total', 0)}"
            f"（一级 {o.get('roots', 0)} / 回复 {o.get('replies', 0)}）",
            f"情绪分布    : 正面 {o.get('pos', 0)} "
            f"({o.get('pos_ratio', 0):.1%}) | "
            f"负面 {o.get('neg', 0)} ({o.get('neg_ratio', 0):.1%}) | "
            f"中性 {o.get('neu', 0)} ({o.get('neu_ratio', 0):.1%})",
            f"情绪极性指数: {o.get('polarity_index', 0):+.3f}  （-1 全负 ~ +1 全正，按点赞加权）",
            f"疑似阴阳怪气: {o.get('irony_count', 0)} 条 ({o.get('irony_ratio', 0):.1%})",
            # 覆盖率必须紧跟情绪分布出现。没有命中的评论只能按中性处理，
            # 它们不是「判断为中性」而是「没有证据」——不写出来，
            # 「中性 76%」会被直接读成「大家情绪平淡」。
            #
            # 三段口径（旧版只报一个数，把「命中但无极性」也算了进去，
            # 覆盖率会虚高一倍多）：
            #   有效证据   = 命中且带来非零贡献
            #   命中无极性 = 命中的是专名/领域词/引用/字面豁免
            #   完全无命中 = 连词条都没匹配上
            f"判定覆盖率  : {o.get('coverage', 0):.1%}"
            f"（有效证据 {o.get('covered', 0)} 条）",
            f"证据缺口    : 命中但无极性 {o.get('neutral_hit_count', 0)} 条"
            f" + 完全无命中 {o.get('no_hit_count', 0)} 条"
            f"  —— 这些评论不是「读出来是中性的」，而是没有证据，一律按中性计",
            f"褒贬并存    : {o.get('mixed_count', 0)} 条 ({o.get('mixed_ratio', 0):.1%})"
            + (f"  平均冲突度 {o.get('avg_conflict', 0):.2f}"
               if o.get("mixed_count") else ""),
            "情感强度    : " + " / ".join(
                f"{name} {o.get('level_dist', {}).get(key, 0)}"
                for key, name in (("extreme", "极端"), ("strong", "强烈"),
                                  ("medium", "中等"), ("mild", "轻微"))),
            *audience_line,
            *aspect_lines,
            f"参与用户数  : {o.get('unique_users', 0)}",
        ]
        if self.backend:
            lines.append(f"分词后端    : {self.backend}")
        if self.slang:
            top = "、".join(f"{x['term']}×{x['count']}" for x in self.slang[:8])
            lines.append(f"高频关键词  : {top}")
        # 被讨论对象：优先用**从语料自动抽取**的结果（零领域词表）。
        # 旧的领域实体表在跨领域时会张冠李戴（美食视频里出现二游角色），
        # 所以只在抽不出东西时才退回它。
        disc = [d for d in (self.discovered or []) if d.get("count", 0) >= 3]
        if disc:
            # 刻意**不显示类别**：jieba 的专名识别有误判（实测把「卡塞尔」
            # 标成人名、「长大」标成地名）。这类"看起来像数据的错误"比没有
            # 类别更糟，所以 kind 只写进 JSON 字段供后续使用，不进摘要行。
            lines.append("被讨论对象  : " + "、".join(
                f"{d['name']}×{d['count']}" for d in disc[:8]))
        else:
            for kind, label in (("游戏", "提及作品"), ("角色", "热议角色"),
                                ("厂商", "提及厂商")):
                items = self.entities.get(kind)
                if not items:
                    continue
                top = "、".join(f"{x['name']}×{x['count']}" for x in items[:6])
                lines.append(f"{label}    : {top}")

        # ---- 进阶洞察：在聊什么 / 哪里在吵 / 何时反转 ----
        if self.adapted:
            sample = "、".join(str(d.get("term")) for d in self.adapted[:5])
            lines.append(f"语料自适应  : 修正 {len(self.adapted)} 个词的极性"
                         f"（{sample}…）")
        if self.topics:
            lines.append("话题聚类    : " + " / ".join(
                f"{t['label']}({t['size']}条, {t['avg_score']:+.2f})"
                for t in self.topics[:3]))
        if self.controversy:
            c = self.controversy[0]
            lines.append(
                f"最争议楼层  : {c['reply_count']} 条回复"
                f"（正 {c['pos']} / 负 {c['neg']}，对立度 {c['opposition']:.2f}）")
        if self.shifts:
            s = self.shifts[0]
            arrow = "↑ 恶化" if s["direction"] == "worsen" else "↓ 好转"
            lines.append(
                f"情绪突变点  : {s['time']} 负面占比 "
                f"{s['before_neg_ratio']:.0%} → {s['after_neg_ratio']:.0%} {arrow}")
        # ---- 节奏：集体对抗行为（不经过情绪模型）----
        r = self.rhythm or {}
        if r.get("conflict_count"):
            pairs = "、".join(f"{p['a']}×{p['b']}"
                              for p in (r.get("opponent_pairs") or [])[:3])
            lines.append(
                f"节奏指数    : {r.get('index', 0):.2f}（{r.get('level', '')}）"
                f"  对抗型 {r['conflict_count']} 条 ({r.get('density', 0):.1%})"
                f"｜阵营 {r.get('diversity', 0)} 个"
                f"｜集中度 {r.get('concentration', 0):.2f}"
                + (f"｜主要对手：{pairs}" if pairs else ""))
            bh = (r.get("burst_hours") or [])
            if bh:
                lines.append(
                    f"节奏爆发点  : {bh[0]['hour']} 起 {bh[0]['total']} 条中对抗 "
                    f"{bh[0]['conflict']} 条（基线期望 {bh[0]['expected']:.1f}）")
        # 判定口径：语料类型决定阈值，不同口径的结论不可直接比较
        if self.preset:
            label = config.THRESHOLD_PRESETS.get(self.preset, {}).get(
                "label", self.preset)
            th = self.thresholds or {}
            lines.append(
                f"判定口径    : {label}（阈值 负 {th.get('neg', 0):.3f} / "
                f"正 {th.get('pos', 0):.3f}）")
        if self.preset_hint:
            lines.append(f"口径提示    : {self.preset_hint}")
        lines.append("=" * 62)
        return "\n".join(lines)

    def to_dict(self, include_comments: bool = False) -> Dict[str, Any]:
        data = {
            "meta": self.meta,
            "overview": self.overview,
            "audience": self.audience,
            "timeline": self.timeline,
            "words": self.words,
            "wordcloud": self.wordcloud,
            "contrast": self.contrast,
            "slang": self.slang,
            "slang_neg": self.slang_neg,
            "slang_pos": self.slang_pos,
            "entities": self.entities,
            "discovered": self.discovered,
            "aspects": self.aspects,
            "locations": self.locations,
            "samples": self.samples,
            "top_liked": self.top_liked,
            "sources": self.sources,
            "topics": self.topics,
            "adapted": self.adapted,
            "controversy": self.controversy,
            "shifts": self.shifts,
            "rhythm": self.rhythm,
            "lexicon_stats": self.lexicon_stats,
            "preset": self.preset,
            "thresholds": self.thresholds,
            "preset_hint": self.preset_hint,
            "backend": self.backend,
            "generated_at": self.generated_at,
        }
        if include_comments:
            data["comments"] = [a.to_dict() for a in self.comments]
        return data


def _engine_thresholds(engine: Any) -> Dict[str, float]:
    """读引擎实际生效的阈值（融合引擎要拆到内层规则引擎）。"""
    base = getattr(engine, "rule_engine", engine)
    return {
        "neg": float(getattr(base, "neutral_threshold",
                             config.NEUTRAL_THRESHOLD)),
        "pos": float(getattr(base, "positive_threshold",
                             config.POSITIVE_THRESHOLD)),
    }


def _preset_hint(preset: Optional[str], overview: Dict[str, Any]) -> str:
    """按实测中性率，提醒用户是不是选错了语料类型。

    阈值选错的代价很大：拿「评价型」的低阈值去判讨论区，会把大量中性
    评论打成负面；反过来则会把真负面漏成中性。所以这里主动给建议。
    """
    total = int(overview.get("total") or 0)
    if total < 100:
        return ""
    current = preset or config.DEFAULT_PRESET
    suggest = config.suggest_preset(float(overview.get("neu_ratio") or 0.0))
    if suggest is None or suggest == current:
        return ""
    want = config.THRESHOLD_PRESETS.get(suggest, {}).get("label", suggest)
    have = config.THRESHOLD_PRESETS.get(current, {}).get("label", current)
    return (f"本语料中性占 {float(overview.get('neu_ratio') or 0):.0%}，"
            f"更像「{want}」，当前用的是「{have}」，建议切换预设后重跑")


_prewarm_thread: Optional[threading.Thread] = None


def prewarm_sklearn() -> None:
    """在后台线程里预先 import sklearn。

    ``insight._tfidf_matrix`` 会在函数内部 ``import sklearn``，而首次导入
    实测要 **4.26 秒**（numpy + scipy + joblib 一串），这笔钱直接算在用户
    等待时间里。sklearn 只用于话题聚类的加速（导入失败会回退到纯 Python
    实现），所以提前在后台悄悄导好，等真正用到时已经是热态。

    重复调用是安全的：只会真正启动一次。
    """
    global _prewarm_thread
    if _prewarm_thread is not None:
        return

    def _run() -> None:
        try:
            import sklearn.cluster                            # noqa: F401
            import sklearn.decomposition                      # noqa: F401
            import sklearn.feature_extraction.text            # noqa: F401
        except Exception:                                     # pragma: no cover
            pass

    _prewarm_thread = threading.Thread(
        target=_run, name="bclens-sklearn-prewarm", daemon=True)
    _prewarm_thread.start()


def default_engine(tokenizer: Optional[Tokenizer] = None,
                   include_general: bool = True,
                   strategy: Optional[str] = None,
                   preset: Optional[str] = None):
    """构造默认引擎（词库 + 分词器 + 判定）。

    Parameters
    ----------
    include_general:
        是否加载通用情感词典，默认开启。关掉会得到一份残缺词典
        （连「好看」「诋毁」都不认识），详见 ``Lexicon.load_default``。
    strategy:
        ``None``（默认）返回纯规则 :class:`SentimentEngine`；传
        ``rule`` / ``bert`` / ``bert_first`` / ``blend`` 则返回融合引擎
        :class:`bclens.ml.hybrid.HybridEngine`。若本地没有微调模型或缺少
        torch / transformers，融合引擎会自动退化为纯规则，不报错。
    preset:
        语料类型预设（``discussion`` / ``review``），决定正负阈值。
        见 :data:`bclens.config.THRESHOLD_PRESETS`。
    """
    if tokenizer is None:
        tokenizer = build_default_tokenizer()
    lexicon = load_default_lexicon(include_general=include_general)
    th = config.preset_thresholds(preset)
    rule = SentimentEngine(lexicon=lexicon, tokenizer=tokenizer,
                           neutral_threshold=th["neg"],
                           positive_threshold=th["pos"])
    if strategy:
        from ..ml.hybrid import HybridEngine
        return HybridEngine(rule_engine=rule, tokenizer=tokenizer,
                            strategy=strategy)
    return rule


def analyze_comments(
    comments: Sequence[Comment],
    meta: Optional[VideoMeta | Dict[str, Any]] = None,
    engine: Optional[SentimentEngine] = None,
    tokenizer: Optional[Tokenizer] = None,
    top_words: int = 120,
    with_tokens: bool = True,
    include_general: bool = True,
    adapt: bool = True,
    preset: Optional[str] = None,
) -> AnalysisResult:
    """判定并汇总一批评论。

    Parameters
    ----------
    comments:
        评论列表（来自 B 站视频评论区，模型统一）。
    meta:
        视频元信息，或自定义的来源描述字典。
    engine / tokenizer:
        复用已有实例可避免重复加载词库（批量分析多个视频时很有用）。
    include_general:
        是否加载通用情感词典，默认开启（完整能力）。
    adapt:
        是否启用**语料自适应极性**（默认开启）。用第一遍判定结果诱导出
        本语料内的词极性并重判一次，专门纠正「话题词被当成情感词」这类
        固定词典的盲区（详见 ``bclens/nlp/adapt.py``）。
        语料不足 60 条、或没有词的极性需要修正时自动跳过。
    preset:
        语料类型预设（``discussion`` / ``review``）。只在 ``engine`` 为
        ``None``（由本函数自建引擎）时生效；结果里会记录实际使用的预设。
    """
    if tokenizer is None:
        tokenizer = build_default_tokenizer()
    if engine is None:
        th = config.preset_thresholds(preset)
        engine = SentimentEngine(
            lexicon=load_default_lexicon(include_general=include_general),
            tokenizer=tokenizer,
            neutral_threshold=th["neg"],
            positive_threshold=th["pos"])

    # 融合引擎（HybridEngine）同样提供 analyze_comments / analyze，可直接替换；
    # 它没有 weight_rows，下面按需退化。
    comments = list(comments)

    # sklearn 首次 import 要 4.26 秒，而它只用于话题聚类的加速。
    # 让它在后台线程里和判定并行导入，把这段时间从用户等待里抹掉。
    prewarm_sklearn()

    def _judge() -> List[Any]:
        rows = engine.analyze_comments(comments, with_tokens=with_tokens)
        if hasattr(engine, "reset_stats"):
            engine.reset_stats()          # 自适应会重判，避免统计翻倍
        return rows

    analyzed = _judge()

    # ---- 语料自适应极性（第二遍）----
    # 固定词典解决不了「同一个词在不同语料里极性相反」（例如「儿子」在
    # 《大头儿子》影评里是片名、在别处是称呼）。这里用第一遍的判定结果
    # 诱导出**本语料内**的词极性，覆盖词典后重判一次。
    # 见 bclens/nlp/adapt.py 的算法说明；语料太小或改动不明显时自动跳过。
    adapted: List[Dict[str, Any]] = []
    lexicon = getattr(engine, "lexicon", None)
    if adapt and lexicon is not None:
        from ..nlp.adapt import induce_polarity
        overrides = induce_polarity(analyzed, lexicon)
        if overrides:
            ok_items: List[Dict[str, Any]] = []
            for item in overrides:
                entry = lexicon.entry_from_dict(item, source="induced")
                if entry is not None and lexicon.add(entry, replace=True):
                    ok_items.append(item)
            if ok_items:
                # 只重判**文本里含被改写词**的评论。
                # 原实现是改一个词就把全量重跑一遍，9371 条语料改 11 个词
                # 要多花 2.5 秒，而真正受影响的往往只有几十条。
                # 判定阈值是逐条自适应的（只看该条自身的 intensity），
                # 不依赖任何全量统计，所以跳过的评论结果必然不变。
                changed = {str(it.get("term") or "") for it in ok_items}
                changed.discard("")
                idx = [i for i, c in enumerate(comments)
                       if any(t in (c.content or "") for t in changed)] if changed else []
                if idx and len(idx) * 4 < len(comments):
                    rebuilt = engine.analyze_comments(
                        [comments[i] for i in idx], with_tokens=with_tokens)
                    for slot, row in zip(idx, rebuilt):
                        analyzed[slot] = row
                    if hasattr(engine, "reset_stats"):
                        engine.reset_stats()
                else:
                    # 命中面过大时局部重判没有意义（固定开销反而更高）
                    analyzed = _judge()
                adapted = ok_items

    # ---- meta ----
    meta_dict: Dict[str, Any] = {}
    if isinstance(meta, VideoMeta):
        meta_dict = meta.to_dict()
        meta_dict["source"] = "bilibili"
    elif isinstance(meta, dict):
        meta_dict = dict(meta)

    if not meta_dict:
        containers = collections.Counter(c.container for c in comments)
        sources = collections.Counter(c.source for c in comments)
        meta_dict = {
            "source": (sources.most_common(1)[0][0] if sources else "unknown"),
            "title": "、".join(k for k, _ in containers.most_common(3)) or "未命名语料",
            "containers": dict(containers),
        }

    # ---- 聚合 ----
    overview = aggregate.sentiment_overview(analyzed)
    words = aggregate.word_frequencies(analyzed, tokenizer, top_k=top_words,
                                       lexicon=engine.lexicon)
    # 节奏：只依赖词表与时间戳，不经过情绪判定（见 analysis/rhythm.py）
    rhythm_report = rhythm_analysis(comments) if comments else None
    # 被讨论对象：从语料自身抽，**不用领域实体表**（见 analysis/entities.py）。
    # 旧做法内置二游角色表，在美食/社会热点视频上会张冠李戴。
    raw_texts = [(c.content or "").strip() for c in comments]
    # 键必须与 raw_texts 用同样的规整方式，否则前后带空格的评论查不到自己
    # 的情绪分，「提及情绪」会静默丢失。
    sent_of = {(a.comment.content or "").strip(): a.sentiment.normalized
               for a in analyzed}
    discovered = extract_entities(
        raw_texts,
        known=known_terms_of(engine.lexicon),
        sentiment_terms={e.term for e in engine.lexicon.entries
                         if abs(getattr(e, "polarity", 0) or 0) > 0},
        sentiment_of=sent_of,
        top_k=20)
    result = AnalysisResult(
        meta=meta_dict,
        overview=overview,
        audience=aggregate.audience_structure(analyzed),
        timeline=aggregate.time_distribution(analyzed),
        words=words,
        wordcloud=aggregate.build_wordcloud(words),
        contrast=aggregate.contrast_words(words),
        slang=aggregate.slang_ranking(analyzed),
        slang_neg=aggregate.top_terms_by_label(analyzed, config.LABEL_NEG, 20),
        slang_pos=aggregate.top_terms_by_label(analyzed, config.LABEL_POS, 20),
        entities=aggregate.entity_ranking(analyzed, engine.lexicon),
        discovered=[e.to_dict() for e in discovered],
        aspects=aggregate.aspect_sentiment(analyzed, engine.lexicon),
        locations=aggregate.location_distribution(analyzed),
        samples=aggregate.representative_samples(analyzed),
        top_liked=aggregate.top_liked(analyzed),
        sources=aggregate.source_breakdown(analyzed),
        adapted=adapted,
        topics=insight.topic_clusters(analyzed, tokenizer),
        controversy=insight.controversial_threads(analyzed),
        shifts=insight.sentiment_shifts(analyzed),
        rhythm=rhythm_report.to_dict() if rhythm_report is not None else {},
        lexicon_stats=engine.lexicon.stats(),
        preset=preset or config.DEFAULT_PRESET,
        thresholds=_engine_thresholds(engine),
        preset_hint=_preset_hint(preset, overview),
        backend=tokenizer.backend,
        generated_at=datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        comments=analyzed,
    )
    return result
