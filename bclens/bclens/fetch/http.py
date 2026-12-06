"""HTTP 客户端：限速、重试、风控退避、wbi 签名。

刻意只用标准库 ``urllib``，使整个组件零第三方依赖。
"""

from __future__ import annotations

import gzip
import io
import json
import random
import re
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

    def __init__(self, code: int, message: str, url: str = "",
                 detail: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(f"[{code}] {message} ({url})")
        self.code = code
        self.message = message
        self.url = url
        self.detail = detail or {}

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
        self._buvid3 = ""
        self._buvid4 = ""
        self._buvid_fetched_at = 0.0
        self._buvid_next_try = 0.0
        self._buvid_ttl = 86400.0
        self._buvid_lock = threading.Lock()
        self._refreshing_antibot = False
        self.last_error_detail: Dict[str, Any] = {}
        self.last_response_headers: Dict[str, str] = {}
        self.request_count = 0
        self.error_count = 0

    # ------------------------------------------------------------------
    # 基础请求
    # ------------------------------------------------------------------
    def _cookie_has(self, name: str) -> bool:
        return bool(re.search(rf"(?:^|;\s*){re.escape(name)}=", self.cookie or ""))

    def _cookie_header(self) -> str:
        parts = []
        if self.cookie:
            parts.append(self.cookie.strip().rstrip(";"))
        if self._buvid3 and not self._cookie_has("buvid3"):
            parts.append(f"buvid3={self._buvid3}")
        if self._buvid4 and not self._cookie_has("buvid4"):
            parts.append(f"buvid4={self._buvid4}")
        return "; ".join(part for part in parts if part)

    def _headers(self, extra: Optional[Mapping[str, str]] = None,
                 include_buvid: bool = True) -> Dict[str, str]:
        headers = {
            "User-Agent": self.user_agent,
            "Referer": "https://www.bilibili.com/",
            "Origin": "https://www.bilibili.com",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Accept-Encoding": "gzip, deflate",
            "Connection": "keep-alive",
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Site": "same-site",
            "Sec-Ch-Ua": '"Chromium";v="124", "Google Chrome";v="124", "Not-A.Brand";v="99"',
            "Sec-Ch-Ua-Mobile": "?0",
            "Sec-Ch-Ua-Platform": '"Windows"',
            "DNT": "1",
        }
        cookie = self._cookie_header() if include_buvid else self.cookie
        if cookie:
            headers["Cookie"] = cookie
        if extra:
            headers.update(extra)
        return headers

    def _ensure_buvid(self, force: bool = False) -> None:
        """获取并缓存 buvid3 / buvid4 指纹。

        B 站对无指纹的游客请求越来越敏感；``finger/spi`` 是公开接口，
        不需要登录。失败时做 5 分钟负缓存，避免每个请求都重试。
        """
        if not force:
            if self._cookie_has("buvid3") and self._cookie_has("buvid4"):
                return
            if (self._buvid3 and self._buvid4
                    and time.time() - self._buvid_fetched_at < self._buvid_ttl):
                return
            if time.time() < self._buvid_next_try:
                return
        with self._buvid_lock:
            if not force:
                if self._cookie_has("buvid3") and self._cookie_has("buvid4"):
                    return
                if (self._buvid3 and self._buvid4
                        and time.time() - self._buvid_fetched_at < self._buvid_ttl):
                    return
                if time.time() < self._buvid_next_try:
                    return
            try:
                self._limiter.wait()
                req = urllib.request.Request(
                    config.API_FINGER_SPI,
                    headers=self._headers(include_buvid=False),
                )
                with urllib.request.urlopen(req, timeout=min(self.timeout, 10),
                                            context=self._ssl_ctx) as resp:
                    self.request_count += 1
                    raw = self._decode(resp)
                data = json.loads(raw.decode("utf-8", "replace")).get("data") or {}
                buvid3 = str(data.get("b_3") or "")
                buvid4 = str(data.get("b_4") or "")
                if buvid3:
                    self._buvid3 = buvid3
                if buvid4:
                    self._buvid4 = buvid4
                if buvid3 or buvid4:
                    self._buvid_fetched_at = time.time()
                    self._buvid_next_try = 0.0
                else:
                    self._buvid_next_try = time.time() + 300.0
            except Exception:
                self._buvid_next_try = time.time() + 300.0

    def _refresh_antibot(self) -> None:
        """412 后刷新指纹与 wbi key，只允许一个线程执行。"""
        if self._refreshing_antibot:
            return
        self._refreshing_antibot = True
        try:
            self._ensure_buvid(force=True)
            try:
                self._wbi.get_keys(force=True)
            except Exception:
                pass
        finally:
            self._refreshing_antibot = False

    def _record_detail(self, url: str, status: int,
                       headers: Mapping[str, str], body: bytes = b"") -> None:
        keep: Dict[str, str] = {}
        for key, value in (headers or {}).items():
            lowered = key.lower()
            if lowered in ("set-cookie", "cookie"):
                continue
            if len(keep) < 20:
                keep[lowered] = value
        self.last_error_detail = {
            "url": url,
            "status": status,
            "headers": keep,
            "body": body[:500].decode("utf-8", "replace") if body else "",
            "at": int(time.time()),
        }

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
        risk_attempts = 0

        while attempt < max_attempts:
            attempt += 1
            self._ensure_buvid()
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
                    self.last_response_headers = {
                        key.lower(): value
                        for key, value in resp.headers.items()
                        if key.lower() not in ("set-cookie", "cookie")
                    }
                    return self._decode(resp)
            except urllib.error.HTTPError as exc:
                self.error_count += 1
                last_error = exc
                body = b""
                try:
                    body = exc.read()
                except Exception:
                    pass
                self._record_detail(full_url, exc.code, exc.headers, body)

                # 412 是 B 站风控的典型响应：先刷新 buvid/wbi，再短退避重试一次。
                # 若仍是 412，立即抛出，避免把请求拖到网关 60 秒超时。
                if exc.code == 412:
                    risk_attempts += 1
                    self._refresh_antibot()
                    if risk_attempts >= 2 or attempt >= max_attempts:
                        raise BiliApiError(
                            -412, f"HTTP 412: {body[:200]!r}",
                            full_url, self.last_error_detail,
                        ) from exc
                    self._backoff(attempt, "HTTP 412", base=1.5, cap=4.0)
                    continue

                if exc.code in (429, 503):
                    if attempt < max_attempts:
                        retry_after = None
                        try:
                            retry_after = float(exc.headers.get("Retry-After") or "")
                        except (TypeError, ValueError):
                            retry_after = None
                        self._backoff(attempt, f"HTTP {exc.code}",
                                      base=3.0, cap=15.0,
                                      retry_after=retry_after)
                        continue
                    raise BiliApiError(
                        -exc.code, f"HTTP {exc.code}: {body[:200]!r}",
                        full_url, self.last_error_detail,
                    ) from exc

                if 500 <= exc.code < 600 and attempt < max_attempts:
                    self._backoff(attempt, f"HTTP {exc.code}",
                                  base=2.0, cap=10.0)
                    continue

                raise BiliApiError(
                    -exc.code, f"HTTP {exc.code}: {body[:200]!r}",
                    full_url, self.last_error_detail,
                ) from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                self.error_count += 1
                last_error = exc
                if attempt < max_attempts:
                    self._backoff(attempt, f"{type(exc).__name__}")
                    continue
                raise RuntimeError(f"网络请求失败：{exc} ({full_url})") from exc

        if isinstance(last_error, urllib.error.HTTPError):
            raise BiliApiError(
                -last_error.code, f"HTTP {last_error.code}",
                url, self.last_error_detail,
            )
        raise RuntimeError(f"请求重试 {max_attempts} 次后仍失败：{last_error}")

    def _backoff(self, attempt: int, reason: str,
                 base: Optional[float] = None, cap: float = 30.0,
                 retry_after: Optional[float] = None) -> None:
        """指数退避；412 用短退避，429/503 尊重 Retry-After。"""
        if retry_after is not None:
            sleep_for = min(cap, max(0.0, retry_after))
        else:
            effective_base = float(
                getattr(config, "BACKOFF_BASE", 1.0) if base is None else base
            )
            sleep_for = min(cap, effective_base * (2 ** max(0, attempt - 1)))
        sleep_for += random.uniform(0.0, min(1.0, sleep_for * 0.3))
        if self.verbose:
            print(f"    · 触发限流/异常（{reason}），退避 {sleep_for:.1f}s…",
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
            # 风控或签名失效：刷新 buvid/wbi 后再试一次。
            # 注意 -403「访问权限不足」正是签名缺失/算错时返回的码（并非 -352），
            # 因此必须包含在这里，否则一次签名失误就会直接失败。
            self._refresh_antibot()
            raw = self.get_raw(url, params=params, signed=signed, retries=0)
            data = json.loads(raw.decode("utf-8", "replace"))
            code = int(data.get("code", -1))
            if code == 0:
                return data.get("data") or {}
        detail = {
            "url": url,
            "status": 200,
            "headers": self.last_response_headers,
            "body": json.dumps(data, ensure_ascii=False)[:500],
            "at": int(time.time()),
        }
        raise BiliApiError(code, str(data.get("message") or ""), url, detail)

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
