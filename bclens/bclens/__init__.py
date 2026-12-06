"""bclens —— B站视频评论情绪分析与词云统计组件。

设计目标
--------
1. **零第三方依赖**：仅用标准库即可完成「爬取 → 情绪判定 → 词云统计 → HTML 报告」全链路。
   可选安装 ``jieba``（更优分词）与 ``Pillow``（导出 PNG 词云）。
2. **双词典覆盖**：内置网络用语/黑话词典（识别通用情感模型看不懂的阴阳怪气、
   群体标签、圈层梗）与**评论口语评价词**（好吃、态度好、分量足、隔音差…），
   既覆盖二游社区，也覆盖影视 / 数码 / 生活 / 知识等通用领域的评论区。
3. **进阶洞察**：话题聚类、争议楼、情绪突变点（翻车/反转时刻）。
4. **可解释**：每条评论的情绪结论都能追溯到命中的具体词条与权重贡献。
5. **可离线复现**：爬取结果落地为 JSONL，分析与报告完全基于本地语料，便于反复调参与复核。

典型用法
--------
命令行::

    python -m bclens crawl BV1xx411c7mD --pages 5 --out data/
    python -m bclens analyze data/BV1xx411c7mD.jsonl --report report.html

代码内::

    from bclens import BiliClient, analyze_comments

    client = BiliClient()
    meta = client.get_video_meta("BV1xx411c7mD")
    comments = client.fetch_all_comments("BV1xx411c7mD", max_pages=5)
    result = analyze_comments(comments, meta=meta)
    print(result.summary())

子模块全部按需懒加载，因此只 import ``bclens.fetch`` 不会把分词与报告依赖一并拉起来。
"""

from __future__ import annotations

__version__ = "0.1.0"

_LAZY = {
    # 数据模型
    "Comment": ("bclens.models", "Comment"),
    "VideoMeta": ("bclens.models", "VideoMeta"),
    "SentimentResult": ("bclens.models", "SentimentResult"),
    "AnalyzedComment": ("bclens.models", "AnalyzedComment"),
    # 抓取
    "BiliClient": ("bclens.fetch.bili", "BiliClient"),
    "HttpClient": ("bclens.fetch.http", "HttpClient"),
    "load_cookie": ("bclens.fetch.http", "load_cookie"),
    # 情绪
    "SentimentEngine": ("bclens.nlp.sentiment", "SentimentEngine"),
    "Lexicon": ("bclens.nlp.lexicon", "Lexicon"),
    "tokenize": ("bclens.nlp.tokenizer", "tokenize"),
    # 分析
    "analyze_comments": ("bclens.analysis.pipeline", "analyze_comments"),
    "AnalysisResult": ("bclens.analysis.pipeline", "AnalysisResult"),
    # 存储
    "load_corpus": ("bclens.store.corpus", "load_corpus"),
    "save_corpus": ("bclens.store.corpus", "save_corpus"),
    # 报告
    "build_report": ("bclens.report.builder", "build_report"),
}

__all__ = ["__version__", *sorted(_LAZY)]


def __getattr__(name: str):
    target = _LAZY.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    module = importlib.import_module(target[0])
    value = getattr(module, target[1])
    globals()[name] = value  # 缓存，后续访问不再走 __getattr__
    return value


def __dir__():
    return sorted(set(list(globals()) + __all__))
