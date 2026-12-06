"""网络抓取层：B 站视频评论。"""

from __future__ import annotations

from .http import BiliApiError, HttpClient, load_cookie
from .wbi import WbiKeyStore, get_mixin_key, sign_params

__all__ = [
    "HttpClient",
    "BiliApiError",
    "load_cookie",
    "WbiKeyStore",
    "sign_params",
    "get_mixin_key",
    "BiliClient",
    "parse_bvid",
]


def __getattr__(name: str):
    import importlib

    mapping = {
        "BiliClient": ("bclens.fetch.bili", "BiliClient"),
        "parse_bvid": ("bclens.fetch.bili", "parse_bvid"),
    }
    target = mapping.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(target[0])
    value = getattr(module, target[1])
    globals()[name] = value
    return value
