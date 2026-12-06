"""文本处理层：规范化、分词、词典与情绪判定。"""

from __future__ import annotations

__all__ = [
    "normalize",
    "Normalized",
    "Tokenizer",
    "build_default_tokenizer",
    "Lexicon",
    "Entry",
    "Match",
    "load_default_lexicon",
    "SentimentEngine",
]


def __getattr__(name: str):
    import importlib

    mapping = {
        "normalize": ("bclens.nlp.normalize", "normalize"),
        "Normalized": ("bclens.nlp.normalize", "Normalized"),
        "Tokenizer": ("bclens.nlp.tokenizer", "Tokenizer"),
        "build_default_tokenizer": ("bclens.nlp.tokenizer", "build_default_tokenizer"),
        "Lexicon": ("bclens.nlp.lexicon", "Lexicon"),
        "Entry": ("bclens.nlp.lexicon", "Entry"),
        "Match": ("bclens.nlp.lexicon", "Match"),
        "load_default_lexicon": ("bclens.nlp.lexicon", "load_default_lexicon"),
        "SentimentEngine": ("bclens.nlp.sentiment", "SentimentEngine"),
    }
    target = mapping.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(target[0])
    value = getattr(module, target[1])
    globals()[name] = value
    return value
