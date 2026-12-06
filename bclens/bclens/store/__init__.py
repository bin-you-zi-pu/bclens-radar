"""存储层：语料读写与导入。"""

from __future__ import annotations

__all__ = [
    "save_corpus",
    "load_corpus",
    "load_text_lines",
    "iter_corpus",
    "merge_dedupe",
    "infer_format",
]


def __getattr__(name: str):
    import importlib

    mapping = {
        "save_corpus": "save_corpus",
        "load_corpus": "load_corpus",
        "load_text_lines": "load_text_lines",
        "iter_corpus": "iter_corpus",
        "merge_dedupe": "merge_dedupe",
        "infer_format": "infer_format",
    }
    if name not in mapping:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module("bclens.store.corpus")
    value = getattr(module, mapping[name])
    globals()[name] = value
    return value
