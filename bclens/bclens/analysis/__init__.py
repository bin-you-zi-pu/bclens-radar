"""分析层：统计聚合、词云、新词发现与流水线。"""

from __future__ import annotations

__all__ = [
    "AnalysisResult",
    "analyze_comments",
    "default_engine",
    "NewWordMiner",
    "Candidate",
    "mine_new_words",
    "known_terms_of",
]


def __getattr__(name: str):
    import importlib

    mapping = {
        "AnalysisResult": ("bclens.analysis.pipeline", "AnalysisResult"),
        "analyze_comments": ("bclens.analysis.pipeline", "analyze_comments"),
        "default_engine": ("bclens.analysis.pipeline", "default_engine"),
        "NewWordMiner": ("bclens.analysis.newword", "NewWordMiner"),
        "Candidate": ("bclens.analysis.newword", "Candidate"),
        "mine_new_words": ("bclens.analysis.newword", "mine_new_words"),
        "known_terms_of": ("bclens.analysis.newword", "known_terms_of"),
    }
    target = mapping.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    try:
        module = importlib.import_module(target[0])
    except ImportError as exc:      # 可选模块缺失时给出清晰提示
        raise AttributeError(
            f"{name} 不可用（{target[0]} 导入失败：{exc}）") from exc
    value = getattr(module, target[1])
    globals()[name] = value
    return value
