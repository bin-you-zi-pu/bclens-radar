"""审计用：对真实语料跑全流程，输出阶段耗时与热点。

不属于交付物，仅用于定位优化点。
"""
from __future__ import annotations

import cProfile
import io
import json
import pathlib
import pstats
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bclens.models import Comment                      # noqa: E402
from bclens.nlp.tokenizer import build_default_tokenizer  # noqa: E402
from bclens.nlp.lexicon import load_default_lexicon    # noqa: E402
from bclens.nlp.sentiment import SentimentEngine       # noqa: E402
from bclens.analysis import aggregate, insight         # noqa: E402
from bclens.analysis.entities import extract_entities  # noqa: E402
from bclens.analysis.newword import known_terms_of     # noqa: E402
from bclens.analysis.rhythm import analyze_rhythm      # noqa: E402
from bclens.nlp.adapt import induce_polarity           # noqa: E402


def load(path: pathlib.Path) -> list[Comment]:
    out = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            out.append(Comment.from_dict(json.loads(line)))
    return out


def main(limit: int = 0) -> None:
    path = ROOT / "_all_labeled.jsonl"
    t0 = time.perf_counter()
    comments = load(path)
    if limit:
        comments = comments[:limit]
    t_load = time.perf_counter() - t0
    print(f"载入 {len(comments)} 条: {t_load*1000:.0f} ms")

    t0 = time.perf_counter()
    tk = build_default_tokenizer()
    lexicon = load_default_lexicon(include_general=True)
    engine = SentimentEngine(lexicon=lexicon, tokenizer=tk)
    t_init = time.perf_counter() - t0
    print(f"初始化分词器+词库: {t_init*1000:.0f} ms  "
          f"(词典 {len(tk)} 词 / 后端 {tk.backend} / 词条 {len(lexicon.entries)})")

    def reset() -> None:
        if hasattr(engine, "reset_stats"):
            reset()

    marks: list[tuple[str, float]] = []
    t = time.perf_counter()
    analyzed = engine.analyze_comments(comments, with_tokens=True)
    marks.append(("判定(第1遍)", time.perf_counter() - t))
    reset()

    t = time.perf_counter()
    overrides = induce_polarity(analyzed, lexicon)
    marks.append(("语料自适应诱导", time.perf_counter() - t))

    if overrides:
        t = time.perf_counter()
        applied = 0
        for item in overrides:
            entry = lexicon.entry_from_dict(item, source="induced")
            if entry is not None and lexicon.add(entry, replace=True):
                applied += 1
        t_add = time.perf_counter() - t
        t = time.perf_counter()
        analyzed = engine.analyze_comments(comments, with_tokens=True)
        reset()
        marks.append((f"判定(第2遍, 改{applied}词)", time.perf_counter() - t))
        print(f"  叠加诱导词耗时: {t_add*1000:.0f} ms")
    else:
        print("  自适应: 无 override，跳过第2遍")

    def stage(name, fn):
        t = time.perf_counter()
        r = fn()
        marks.append((name, time.perf_counter() - t))
        return r

    overview = stage("情绪概览", lambda: aggregate.sentiment_overview(analyzed))
    words = stage("词频", lambda: aggregate.word_frequencies(
        analyzed, tk, top_k=120, lexicon=lexicon))
    stage("受众结构", lambda: aggregate.audience_structure(analyzed))
    stage("时间分布", lambda: aggregate.time_distribution(analyzed))
    stage("词云数据", lambda: aggregate.build_wordcloud(words))
    stage("正负对照", lambda: aggregate.contrast_words(words))
    stage("黑话排行", lambda: aggregate.slang_ranking(analyzed))
    stage("正负术语", lambda: (aggregate.top_terms_by_label(analyzed, "neg", 20),
                              aggregate.top_terms_by_label(analyzed, "pos", 20)))
    stage("实体排行", lambda: aggregate.entity_ranking(analyzed, lexicon))
    stage("方面情绪", lambda: aggregate.aspect_sentiment(analyzed, lexicon))
    stage("属地分布", lambda: aggregate.location_distribution(analyzed))
    stage("代表样本", lambda: aggregate.representative_samples(analyzed))
    stage("高赞", lambda: aggregate.top_liked(analyzed))
    stage("来源分布", lambda: aggregate.source_breakdown(analyzed))
    raw = [(c.content or "").strip() for c in comments]
    sent_of = {a.comment.content: a.sentiment.normalized for a in analyzed}
    stage("被讨论对象", lambda: extract_entities(
        raw, known=known_terms_of(lexicon),
        sentiment_terms={e.term for e in lexicon.entries
                         if abs(getattr(e, "polarity", 0) or 0) > 0},
        sentiment_of=sent_of, top_k=20))
    stage("话题聚类", lambda: insight.topic_clusters(analyzed, tk))
    stage("争议楼层", lambda: insight.controversial_threads(analyzed))
    stage("情绪突变", lambda: insight.sentiment_shifts(analyzed))
    stage("节奏雷达", lambda: analyze_rhythm(comments))

    total = sum(x[1] for x in marks)
    print("\n=== 阶段耗时 ===")
    for name, sec in sorted(marks, key=lambda x: -x[1]):
        print(f"{sec*1000:9.0f} ms  {sec/total*100:5.1f}%  {name}")
    print(f"{total*1000:9.0f} ms  合计")


if __name__ == "__main__":
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    if "--prof" in sys.argv:
        pr = cProfile.Profile()
        pr.enable()
        main(limit)
        pr.disable()
        buf = io.StringIO()
        pstats.Stats(pr, stream=buf).sort_stats("cumulative").print_stats(35)
        print("\n=== cProfile (cumulative top 35) ===")
        print(buf.getvalue())
    else:
        main(limit)
