"""报告层：把分析结果渲染成自包含的 HTML。"""

from __future__ import annotations

__all__ = ["build_report"]


def __getattr__(name: str):
    if name != "build_report":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    module = importlib.import_module("bclens.report.builder")
    value = module.build_report
    globals()[name] = value
    return value
