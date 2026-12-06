"""B 站 wbi 签名实现。

自 2023 年起 B 站对部分 Web 接口启用了 ``w_rid`` 校验：请求参数需按规则排序拼接，
再用由 ``img_key`` / ``sub_key`` 重排得到的 ``mixin_key`` 做 MD5。

签名步骤
--------
1. 访问 ``https://api.bilibili.com/x/web-interface/nav``，从返回的
   ``data.wbi_img.img_url`` / ``sub_url`` 中取出文件名（去掉扩展名）即
   ``img_key`` 与 ``sub_key``。
2. ``raw = img_key + sub_key``，按 :data:`MIXIN_KEY_ENC_TAB` 重排后取前 32 位得到
   ``mixin_key``。
3. 把业务参数加上 ``wts``（当前时间戳），剔除值中的 ``!'()*`` 字符，按 key 升序
   做 URL 编码拼接。
4. ``w_rid = md5(query + mixin_key)``，最终 query 为 ``query + "&w_rid=..."``。

参考：bilibili-API-collect 的「WBI 签名」章节。
"""

from __future__ import annotations

import hashlib
import re
import threading
import time
import urllib.parse
from typing import Any, Dict, Mapping, Optional, Tuple

# 固定的重排索引表（64 项）
MIXIN_KEY_ENC_TAB: Tuple[int, ...] = (
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49,
    33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40,
    61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11,
    36, 20, 34, 44, 52,
)

_FILTER_RE = re.compile(r"[!'()*]")

# wbi key 的缓存有效期（秒）
KEY_TTL = 3600.0


def extract_key(url: str) -> str:
    """从 ``https://i0.hdslb.com/bfs/wbi/<key>.png`` 中取出 ``<key>``。"""
    if not url:
        return ""
    name = url.rsplit("/", 1)[-1]
    return name.split(".", 1)[0]


def get_mixin_key(img_key: str, sub_key: str) -> str:
    """由 img_key 与 sub_key 计算 mixin_key（32 位）。"""
    raw = f"{img_key}{sub_key}"
    if len(raw) < 64:
        # 长度不足时按可用长度重排，避免 IndexError（正常情况下不会走到这里）
        return "".join(raw[i] for i in MIXIN_KEY_ENC_TAB if i < len(raw))[:32]
    return "".join(raw[i] for i in MIXIN_KEY_ENC_TAB)[:32]


def sign_params(
    params: Mapping[str, Any],
    img_key: str,
    sub_key: str,
    wts: Optional[int] = None,
) -> str:
    """对参数签名，返回可直接拼到 URL 后的 query 字符串（含 ``w_rid``）。"""
    mixin_key = get_mixin_key(img_key, sub_key)

    signed: Dict[str, str] = {}
    for key, value in params.items():
        if value is None:
            continue
        text = value if isinstance(value, str) else str(value)
        signed[str(key)] = _FILTER_RE.sub("", text)
    signed["wts"] = str(wts if wts is not None else int(time.time()))

    # 按 key 的字典序排序后做 URL 编码。
    # 必须用 quote_via=quote：默认的 urlencode 走 quote_plus，会把空格编成「+」，
    # 而 B 站服务端按 encodeURIComponent 语义（空格 → %20、%XX 大写）校验签名。
    ordered = {k: signed[k] for k in sorted(signed)}
    query = urllib.parse.urlencode(ordered, quote_via=urllib.parse.quote)
    w_rid = hashlib.md5(f"{query}{mixin_key}".encode("utf-8")).hexdigest()
    return f"{query}&w_rid={w_rid}"


class WbiKeyStore:
    """负责获取并缓存 wbi key，线程安全。

    Parameters
    ----------
    nav_fetcher:
        一个无参可调用对象，返回 nav 接口的 JSON dict。由 HTTP 层注入，
        这样本模块无需自己发请求，便于测试。
    """

    def __init__(self, nav_fetcher=None, ttl: float = KEY_TTL) -> None:
        self._nav_fetcher = nav_fetcher
        self._ttl = ttl
        self._lock = threading.Lock()
        self._img_key = ""
        self._sub_key = ""
        self._fetched_at = 0.0

    @property
    def valid(self) -> bool:
        return bool(self._img_key and self._sub_key) and (
            time.time() - self._fetched_at < self._ttl
        )

    def set_keys(self, img_key: str, sub_key: str) -> None:
        with self._lock:
            self._img_key = img_key
            self._sub_key = sub_key
            self._fetched_at = time.time()

    def get_keys(self, force: bool = False) -> Tuple[str, str]:
        """返回 ``(img_key, sub_key)``，必要时刷新。"""
        if not force and self.valid:
            return self._img_key, self._sub_key

        with self._lock:
            # 双检：可能已被其他线程刷新
            if not force and self.valid:
                return self._img_key, self._sub_key
            if self._nav_fetcher is None:
                return self._img_key, self._sub_key
            try:
                data = self._nav_fetcher() or {}
            except Exception:
                return self._img_key, self._sub_key

            wbi_img = ((data.get("data") or {}).get("wbi_img")) or {}
            img_key = extract_key(wbi_img.get("img_url", ""))
            sub_key = extract_key(wbi_img.get("sub_url", ""))
            if img_key and sub_key:
                self._img_key = img_key
                self._sub_key = sub_key
                self._fetched_at = time.time()
            return self._img_key, self._sub_key

    def sign(self, params: Mapping[str, Any], force_refresh: bool = False) -> str:
        img_key, sub_key = self.get_keys(force=force_refresh)
        return sign_params(params, img_key, sub_key)
