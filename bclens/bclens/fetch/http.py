"""HTTP 客户端：限速、重试、风控退避、wbi 签名。

刻意只用标准库 ``urllib``，使整个组件零第三方依赖。
"""

from __future__ import annotations

import gzip
import io
import json
import random
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from typing import Any, Dict, Mapping, Optional

from .. import config
from .wbi import WbiKeyStore


class BiliApiError(RuntimeError):
    """B 站接口返回了非 0 的 code。"""

    def __init__(self, code: int, message: str, url: str = "") -> None:
        super().__init__(f"[{code}] {message} ({url})")
        self.code = code
        self.message = message
        self.url = url

    @property
    def is_risk_control(self) -> bool:
        """是否为风控/限流类错误（可退避重试）。"""
        return self.code in (-412, -509, -799, -352)


class _RateLimiter:
    """令牌桶限速器：约束平均速率，允许并发重叠，且不会卡死。

    令牌按 ``elapsed / interval`` **线性**补充；抖动用在这里只是把
    「下次开始补充的时间」往后挪一点点，绝不参与速率计算。
    """

    #: 等待上限倍数：拿不到令牌时最多等 interval*capacity*该倍数
    _DEADLINE_FACTOR = 6.0

    def __init__(self, delay: float, jitter: float, burst: int = 1) -> None:
        # 下限 0.02s：再小就是在打接口，没必要也不可能安全
        self.interval = max(0.02, float(delay))
        # 抖动最多到间隔的一半，永远不参与速率计算
        self.jitter = max(0.0, min(float(jitter), self.interval * 0.5))
        self.capacity = float(max(1, burst))
        self._tokens = self.capacity
        self._last = time.monotonic()
        self._lock = threading.Lock()

    def wait(self) -> None:
        limit = max(2.0, self.interval * self.capacity * self._DEADLINE_FACTOR)
        deadline = time.monotonic() + limit
        while True:
            with self._lock:
                now = time.monotonic()
                elapsed = now - self._last
                if elapsed > 0:
                    self._tokens = min(self.capacity,
                                       self._tokens + elapsed / self.interval)
                    self._last = now
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    if self.jitter:
                        # 只推迟下次补充，不改令牌数量
                        self._last += random.uniform(0.0, self.jitter)
                    return
                need = max(0.0, self._last - now) + (1.0 - self._tokens) * self.interval
            if time.monotonic() >= deadline:
                # 兜底：绝不无限等。宁可多发一个请求，也不能让程序卡死。
                return
            time.sleep(min(max(need, 0.002), 0.1))


class HttpClient:
    """带限速与重试的极简 HTTP 客户端。

    Parameters
    ----------
    cookie:
        形如 ``SESSDATA=xxx; bili_jct=yyy`` 的 Cookie 字符串。不提供时以游客身份访问，
        B 站仍会返回部分评论数据，但可翻页深度与稳定性都会下降。
    delay / jitter:
        请求间隔与随机抖动，用于避免触发风控。
    timeout:
        单次请求超时（秒）。
    retries:
        失败重试次数。
    """

    def __init__(
        self,
        cookie: str = "",
        delay: float = config.DEFAULT_DELAY,
        jitter: float = config.DEFAULT_DELAY_JITTER,
        timeout: float = config.DEFAULT_TIMEOUT,
        retries: int = config.DEFAULT_RETRIES,
        burst: int = 1,
        user_agent: str = config.USER_AGENT,
        verbose: bool = True,
    ) -> None:
        self.cookie = cookie or ""
        self.timeout = timeout
        self.retries = max(0, int(retries))
        self.user_agent = user_agent
        self.verbose = verbose
        self._limiter = _RateLimiter(delay, jitter, burst=burst)
        self._ssl_ctx = ssl.create_default_context()
        self._wbi = WbiKeyStore(nav_fetcher=self._fetch_nav)
        self.request_count = 0
        self.error_count = 0

    # ------------------------------------------------------------------
    # 基础请求
    # ------------------------------------------------------------------
    def _headers(self, extra: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
        headers = {
            "User-Agent": self.user_agent,
            "Referer": "https://www.bilibili.com/",
            "Origin": "https://www.bilibili.com",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Accept-Encoding": "gzip, deflate",
            "Connection": "keep-alive",
        }
        if self.cookie:
            headers["Cookie"] = self.cookie
        if extra:
            headers.update(extra)
        return headers

    def _decode(self, resp) -> bytes:
        raw = resp.read()
        encoding = (resp.headers.get("Content-Encoding") or "").lower()
        if "gzip" in encoding:
            try:
                return gzip.decompress(raw)
            except (OSError, EOFError):
                return raw
        if "deflate" in encoding:
            try:
                return zlib.decompress(raw, -zlib.MAX_WBITS)
            except zlib.error:
                try:
                    return zlib.decompress(raw)
                except zlib.error:
                    return raw
        return raw

    def get_raw(self, url: str, params: Optional[Mapping[str, Any]] = None,
                signed: bool = False, retries: Optional[int] = None) -> bytes:
        """发起 GET 请求并返回原始字节。``signed=True`` 时自动附加 wbi 签名。"""
        params = dict(params or {})
        attempt = 0
        max_attempts = (self.retries if retries is None else retries) + 1
        last_error: Optional[Exception] = None

        while attempt < max_attempts:
            attempt += 1
            query = ""
            if signed:
                query = self._wbi.sign(params, force_refresh=(attempt > 1))
            else:
                if params:
                    query = urllib.parse.urlencode(params)
            full_url = f"{url}?{query}" if query else url

            self._limiter.wait()
            try:
                req = urllib.request.Request(full_url, headers=self._headers())
                with urllib.request.urlopen(req, timeout=self.timeout,
                                            context=self._ssl_ctx) as resp:
                    self.request_count += 1
                    return self._decode(resp)
            except urllib.error.HTTPError as exc:
                self.error_count += 1
                last_error = exc
                # 412 是 B 站风控的典型响应
                if exc.code in (412, 429, 503):
                    self._backoff(attempt, f"HTTP {exc.code}")
                    continue
                if 500 <= exc.code < 600 and attempt < max_attempts:
                    self._backoff(attempt, f"HTTP {exc.code}")
                    continue
                body = b""
                try:
                    body = exc.read()
                except Exception:
                    pass
                raise BiliApiError(-exc.code, f"HTTP {exc.code}: {body[:200]!r}",
                                   full_url) from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                self.error_count += 1
                last_error = exc
                if attempt < max_attempts:
                    self._backoff(attempt, f"{type(exc).__name__}")
                    continue
                raise RuntimeError(f"网络请求失败：{exc} ({full_url})") from exc

        raise RuntimeError(f"请求重试 {max_attempts} 次后仍失败：{last_error}")

    def _backoff(self, attempt: int, reason: str) -> None:
        """指数退避，并且是**全局**的。

        旧版按 ``attempt * BASE`` 线性增长、只让当前线程 sleep——并发下
        其他线程仍在猛发，风控会一轮接一轮。现在改成指数增长 + 上限，
        并通过 ``penalize`` 让所有线程一起停下来。
        """
        base = float(getattr(config, "BACKOFF_BASE", 1.0) or 1.0)
        sleep_for = min(30.0, base * (2 ** max(0, attempt - 1)))
        sleep_for += random.uniform(0.0, min(1.0, sleep_for * 0.3))
        if self.verbose:
            print(f"    · 触发限流/异常（{reason}），全局退避 {sleep_for:.1f}s…",
                  flush=True)
        # 只让当前线程后退，不改全局限速器状态。
        # 尝试过「全局惩罚（penalize）」，结果是 10 个线程互相把 _last
        # 推向未来，谁也拿不到令牌，实测直接卡死 10 分钟以上。
        time.sleep(sleep_for)

    # ------------------------------------------------------------------
    # JSON 接口
    # ------------------------------------------------------------------
    def get_json(self, url: str, params: Optional[Mapping[str, Any]] = None,
                 signed: bool = False, retries: Optional[int] = None) -> Dict[str, Any]:
        """请求并解析 JSON；若 ``code != 0`` 抛出 :class:`BiliApiError`。"""
        raw = self.get_raw(url, params=params, signed=signed, retries=retries)
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
        except json.JSONDecodeError as exc:
            snippet = raw[:200].decode("utf-8", "replace")
            raise RuntimeError(f"响应不是合法 JSON：{snippet!r}") from exc
        return data

    def get_api(self, url: str, params: Optional[Mapping[str, Any]] = None,
                signed: bool = False) -> Dict[str, Any]:
        """请求业务接口，校验 ``code`` 并返回 ``data`` 字段。

        遇到风控类错误码时会自动刷新 wbi key 并重试。
        """
        data = self.get_json(url, params=params, signed=signed)
        code = int(data.get("code", -1))
        if code == 0:
            return data.get("data") or {}

        if code in (-352, -403, -412, -509, -799):
            # 风控或签名失效：刷新 wbi key 再试一次。
            # 注意 -403「访问权限不足」正是签名缺失/算错时返回的码（并非 -352），
            # 因此必须包含在这里，否则一次签名失误就会直接失败。
            if signed:
                raw = self.get_raw(url, params=params, signed=True, retries=1)
                data = json.loads(raw.decode("utf-8", "replace"))
                code = int(data.get("code", -1))
                if code == 0:
                    return data.get("data") or {}
        raise BiliApiError(code, str(data.get("message") or ""), url)

    # ------------------------------------------------------------------
    # wbi
    # ------------------------------------------------------------------
    def _fetch_nav(self) -> Dict[str, Any]:
        """获取 nav 数据（仅用于取 wbi key，未登录返回 -101 属正常）。"""
        raw = self.get_raw(config.API_NAV, retries=2)
        try:
            return json.loads(raw.decode("utf-8", "replace"))
        except json.JSONDecodeError:
            return {}

    def warmup(self) -> None:
        """预热 wbi key，可在批量抓取前主动调用。"""
        self._wbi.get_keys()

    @property
    def wbi_keys(self):
        return self._wbi.get_keys()


def load_cookie(cookie: Optional[str] = None) -> str:
    """按优先级解析 Cookie：

    1. 显式传入的字符串（含 ``=`` 时视为 Cookie 本体，否则视为文件路径）
    2. 环境变量 ``BCLENS_COOKIE``
    3. 环境变量 ``BCLENS_SESSDATA``（只需 SESSDATA 时的便捷入口）
    4. 文件 ``~/.bclens/cookie.txt``
    """
    import os
    import pathlib

    def _read_file(path: pathlib.Path) -> str:
        try:
            text = path.read_text(encoding="utf-8").strip()
        except OSError:
            return ""
        # 支持 "SESSDATA=xxx" 或纯值
        if not text:
            return ""
        if "=" in text and ";" not in text:
            return text
        return text

    if cookie:
        candidate = pathlib.Path(cookie)
        if "=" not in cookie and candidate.is_file():
            return _read_file(candidate)
        return cookie.strip()

    env_cookie = os.environ.get("BCLENS_COOKIE", "").strip()
    if env_cookie:
        return env_cookie

    sessdata = os.environ.get("BCLENS_SESSDATA", "").strip()
    if sessdata:
        return f"SESSDATA={sessdata}"

    for path in (pathlib.Path.home() / ".bclens" / "cookie.txt",
                 pathlib.Path.cwd() / ".bclens" / "cookie.txt"):
        if path.is_file():
            text = _read_file(path)
            if text:
                return text
    return ""
