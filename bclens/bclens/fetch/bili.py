"""B 站视频与评论抓取。

对外主入口是 :class:`BiliClient`：

    client = BiliClient()
    meta = client.get_video_meta("BV1xx411c7mD")
    for comment in client.iter_comments(meta.aid, max_pages=5):
        ...

设计要点
--------
* 一级评论走 ``x/v2/reply/wbi/main``（带 wbi 签名），失败时自动回退到
  ``x/v2/reply/main``。两条链路都试过，能显著提升在网络策略变化时的存活率。
* 楼中楼走 ``x/v2/reply/reply``，按需展开（仅当 ``rcount > 0``）。
* 全程按 ``rpid`` 去重，翻页错位也不会产生重复数据。
* 所有网络等待都通过 :class:`HttpClient` 的限速器，避免触发 -412。
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Tuple

from .. import config
from ..models import Comment, VideoMeta
from .http import BiliApiError, HttpClient

_BV_RE = re.compile(r"(BV[0-9A-Za-z]{10})")
_AV_RE = re.compile(r"av(\d+)", re.IGNORECASE)


def is_hidden(item: Dict[str, Any]) -> bool:
    """是否为阿瓦隆系统隐藏的评论。

    B 站会把被折叠/隐藏的评论以 ``state == 17`` 混在返回列表里，
    它们的正文往往仍在，但已不对外展示，参与统计会污染结果。
    """
    try:
        return int(item.get("state", 0)) == 17
    except (TypeError, ValueError):
        return False


def parse_bvid(text: str) -> Tuple[str, int]:
    """从各种输入中解析出 ``(bvid, aid)``。

    支持 ``BV1xx411c7mD``、``av170001``、完整视频链接、以及 ``b23.tv`` 短链。
    """
    text = (text or "").strip()
    if not text:
        raise ValueError("视频标识不能为空")

    match = _BV_RE.search(text)
    if match:
        return match.group(1), 0

    match = _AV_RE.search(text)
    if match:
        return "", int(match.group(1))

    if text.isdigit():
        return "", int(text)

    # 短链或未识别的 URL：跟随重定向后再解析一次
    if text.startswith("http"):
        resolved = _follow_redirect(text)
        if resolved != text:
            return parse_bvid(resolved)

    raise ValueError(f"无法从 {text!r} 中解析出 BV 号或 av 号")


def _follow_redirect(url: str, timeout: float = 10.0) -> str:
    """跟随短链跳转，返回最终 URL。失败时返回原 URL。"""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": config.USER_AGENT})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.geturl()
    except Exception:
        return url


def av2bv(aid: int) -> str:
    """av 号转 BV 号（**仅对旧稿件可靠**）。

    .. warning::
       B 站新稿件的 aid 已进入 64 位区间（实测可达 114238815210394），
       而本算法源自 32 位时代的位运算规则，对新区间稿件**会算出错误结果**。
       因此仅把这个函数当作离线兜底，正经流程请以 ``view`` 接口返回的
       ``bvid`` / ``aid`` 为准。
    """
    table = "fZodR9XQDSUm21yCkr6zBqiveYah8bt4xsWpHnJE7jL5VG3guMTKNPAwcF"
    tr = {ch: i for i, ch in enumerate(table)}
    s = [11, 10, 3, 8, 4, 6]
    xor = 177451812
    add = 8728348608
    x = (aid ^ xor) + add
    r = list("BV1  4 1 7  ")
    for i in range(6):
        r[s[i]] = table[x // (58 ** i) % 58]
    return "".join(r).replace(" ", "0")


def bv2av(bvid: str) -> int:
    """BV 号转 av 号（**仅对旧稿件可靠**，新稿件会得到负数或错误值）。

    实测 ``BV16io9YTEqH`` 得到 ``-5362744358``，而接口返回的 aid 是
    ``114238815210394``。请勿在关键路径上依赖本函数，详见 :func:`av2bv` 的说明。
    """
    table = "fZodR9XQDSUm21yCkr6zBqiveYah8bt4xsWpHnJE7jL5VG3guMTKNPAwcF"
    tr = {ch: i for i, ch in enumerate(table)}
    s = [11, 10, 3, 8, 4, 6]
    xor = 177451812
    add = 8728348608
    r = 0
    for i in range(6):
        r += tr[bvid[s[i]]] * (58 ** i)
    return (r - add) ^ xor


class BiliClient:
    """B 站评论抓取客户端。

    Parameters
    ----------
    cookie:
        Cookie 字符串或 Cookie 文件路径。留空则依次尝试环境变量
        ``BCLENS_COOKIE`` / ``BCLENS_SESSDATA`` 与 ``~/.bclens/cookie.txt``。
    delay / jitter:
        请求间隔与抖动（秒）。默认 1.2s ± 0.6s，请勿为了速度调到 0.3 以下。
    include_replies:
        是否展开楼中楼。
    max_replies_per_root:
        每条根评论最多抓取的楼中楼数量上限（防止个别热评吞掉全部配额）。
    """

    def __init__(
        self,
        cookie: Optional[str] = None,
        delay: float = config.DEFAULT_DELAY,
        jitter: float = config.DEFAULT_DELAY_JITTER,
        timeout: float = config.DEFAULT_TIMEOUT,
        retries: int = config.DEFAULT_RETRIES,
        include_replies: bool = True,
        sub_workers: int = 4,
        min_sub_rcount: int = 0,
        max_replies_per_root: int = 60,
        verbose: bool = True,
    ) -> None:
        from .http import load_cookie as _load_cookie

        self.http = HttpClient(
            cookie=_load_cookie(cookie),
            delay=delay,
            jitter=jitter,
            timeout=timeout,
            burst=max(1, int(sub_workers)),
            retries=retries,
            verbose=verbose,
        )
        self.include_replies = include_replies
        #: 楼中楼并发度。6 路是实测的平衡点：再高收益很小，但更容易被限流。
        self.sub_workers = max(1, int(sub_workers))
        #: 只展开回复数达到该值的根评论。
        #: 楼中楼是抓取的主要瓶颈（每条根评论要一次请求，平均只换回 2 条回复）。
        #: 实测跑 164 条根评论要 95 秒、只得到 361 条；而一级评论能到 47 条/秒。
        #: 把门槛设到 3 能砍掉大部分零星回复，速度接近翻倍。
        self.min_sub_rcount = max(0, int(min_sub_rcount))
        self.max_replies_per_root = max(0, int(max_replies_per_root))
        self.verbose = verbose
        self._use_legacy_endpoint = False  # wbi 接口失败后置位，后续直接走老接口

    # ------------------------------------------------------------------
    # 日志
    # ------------------------------------------------------------------
    def _log(self, message: str) -> None:
        if self.verbose:
            print(message, flush=True)

    # ------------------------------------------------------------------
    # 视频信息
    # ------------------------------------------------------------------
    def get_video_meta(self, video: str) -> VideoMeta:
        """根据 BV 号 / av 号 / 链接获取视频元信息。"""
        bvid, aid = parse_bvid(video)
        params: Dict[str, Any] = {"bvid": bvid} if bvid else {"aid": aid}
        data = self._get_view(params)
        return VideoMeta.from_api(data)

    def _get_view(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """读取视频信息。

        ``x/web-interface/view`` 在部分网络/风控策略下也要求 wbi 签名；
        先带签名请求，遇到 -403/-352（签名不被接受）再回退到免签名。
        -412 属于风控，不重试免签名，直接交给上层快速失败。
        """
        try:
            return self.http.get_api(config.API_VIEW, params, signed=True)
        except BiliApiError as exc:
            if exc.code in (-403, -352):
                return self.http.get_api(config.API_VIEW, params)
            raise

    def get_aid(self, video: str) -> Tuple[str, int]:
        """返回 ``(bvid, aid)``，aid 一律以 view 接口返回为准。

        为什么不直接本地换算：BV→av 的位运算换算对个别新号并不可靠
        （实测 ``BV16io9YTEqH`` 会算出负数，随后接口报 ``-400 invalid oid``）。
        view 接口本来就要为元信息调用一次，多这一次请求换来的是稳定。
        """
        bvid, aid = parse_bvid(video)
        if aid > 0 and not bvid:
            return av2bv(aid), aid

        params: Dict[str, Any] = {"bvid": bvid} if bvid else {"aid": aid}
        data = self._get_view(params)
        real_bvid = str(data.get("bvid") or bvid)
        real_aid = int(data.get("aid") or 0)
        if real_aid <= 0 and real_bvid:
            # 接口异常时退回本地换算，并做正数校验
            try:
                real_aid = bv2av(real_bvid)
            except Exception:  # noqa: BLE001
                real_aid = 0
        if real_aid <= 0:
            raise RuntimeError(f"无法解析视频 {video!r} 的 aid，请检查 BV 号是否正确")
        return real_bvid, real_aid

    # ------------------------------------------------------------------
    # 一级评论
    # ------------------------------------------------------------------
    def _fetch_root_page(self, aid: int, mode: int, cursor_next: int,
                         page_no: int) -> Dict[str, Any]:
        """抓取一页一级评论，返回 ``data`` 段。

        注意：``x/v2/reply/wbi/main`` 的 ``next`` 参数**不是页码**，而是上一次响应中
        ``cursor.next`` 给出的游标值（第 1 页传 0，之后必须回传服务端给的 ``next``，
        否则会一直拿到同一页）。老接口 ``x/v2/reply`` 则使用 1 起的页码 ``pn``。
        """
        params: Dict[str, Any] = {
            "oid": aid,
            "type": 1,
            "mode": mode,
            "next": cursor_next,
            "ps": config.PAGE_SIZE,
            "plat": 1,
            "web_location": 1315875,
        }
        if not self._use_legacy_endpoint:
            try:
                return self.http.get_api(config.API_REPLY_WBI_MAIN, params, signed=True)
            except BiliApiError as exc:
                if exc.is_risk_control or exc.code in (-403, -404):
                    self._log(f"    · wbi 评论接口不可用（{exc.code} {exc.message}），"
                              f"回退到免签名接口 x/v2/reply/main")
                    self._use_legacy_endpoint = True
                else:
                    raise

        # 回退：x/v2/reply/main（免签名，实测返回的 rpid 序列与 wbi/main 逐条一致）。
        #
        # 千万不要退回 x/v2/reply —— 实测该接口**已失效**：它仍然返回
        # HTTP 200 + code=0 + message="OK"，但 data.replies 恒为空、page 全 0。
        # 旧教程大量用它，结果就是静默抓到 0 条还浑然不觉。
        fallback = {
            "oid": aid,
            "type": 1,
            "mode": mode,
            "next": cursor_next,
            "ps": config.PAGE_SIZE,
            "plat": 1,
        }
        data = self.http.get_api(config.API_REPLY_MAIN, fallback)
        if not (data.get("replies") or []):
            raise RuntimeError(
                "回退接口 x/v2/reply/main 未返回任何评论（data.replies 为空）。"
                "B 站接口变动频繁，请先确认 wbi 签名是否正常；"
                "也可通过 --cookie 或环境变量 BCLENS_COOKIE 提供 SESSDATA 后重试。"
            )
        return data

    def iter_root_comments(
        self,
        aid: int,
        mode: int = config.MODE_HOT,
        max_pages: int = 10,
        max_comments: int = 0,
    ) -> Iterator[Comment]:
        """迭代一级评论。

        Parameters
        ----------
        mode:
            :data:`config.MODE_HOT`（热度，默认）或 :data:`config.MODE_TIME`（时间）。
        max_pages:
            最多翻多少页，每页 20 条。
        max_comments:
            抓到这么多条就停（0 表示不限制）。
        """
        seen: set = set()
        yielded = 0
        empty_streak = 0
        cursor_next = 0

        for page in range(max_pages):
            page_no = page + 1
            try:
                data = self._fetch_root_page(aid, mode, cursor_next, page_no)
            except BiliApiError as exc:
                if exc.is_risk_control:
                    self._log(f"    · 第 {page_no} 页被风控拦截（{exc.code}），停止翻页")
                    if yielded == 0:
                        # 一条都没抓到时必须把 412 抛给上层，否则会退化成
                        # “抓取成功但 0 条”，线上无法判断是风控还是空评论区。
                        raise
                    break
                raise

            replies = data.get("replies") or []
            cursor = data.get("cursor") or {}
            total = cursor.get("all_count")

            if not replies:
                self._log(f"    · 第 {page_no} 页无数据，翻页结束")
                break

            page_new = 0
            for item in replies:
                if is_hidden(item):
                    continue                      # 阿瓦隆折叠评论，剔除
                comment = Comment.from_api(item, bvid="")
                if comment.rpid in seen:
                    continue
                seen.add(comment.rpid)
                page_new += 1
                yield comment
                yielded += 1
                if max_comments and yielded >= max_comments:
                    return

            self._log(
                f"    · 第 {page_no} 页 +{page_new} 条"
                + (f"（该视频一级评论共约 {total} 条）"
                   if page == 0 and total else "")
            )

            # 连续两页没有新内容说明翻页错位，停止
            empty_streak = empty_streak + 1 if page_new == 0 else 0
            if empty_streak >= 2:
                self._log("    · 连续无新评论，提前结束")
                break

            if cursor.get("is_end"):
                self._log("    · 已到最后一页")
                break

            # 用服务端返回的游标翻页；若接口没给，退化为页码递增
            new_cursor = cursor.get("next")
            if new_cursor is None or new_cursor == cursor_next:
                new_cursor = cursor_next + 1
            cursor_next = int(new_cursor)

    # ------------------------------------------------------------------
    # 楼中楼
    # ------------------------------------------------------------------
    def iter_sub_comments(self, aid: int, root_rpid: int,
                          max_items: int = 0) -> Iterator[Comment]:
        """迭代某条根评论下的楼中楼回复。"""
        page = 1
        seen: set = set()
        yielded = 0
        limit = max_items or self.max_replies_per_root or 10 ** 9

        while yielded < limit:
            params = {
                "oid": aid,
                "type": 1,
                "root": root_rpid,
                "ps": config.PAGE_SIZE,
                "pn": page,
                "web_location": 333.788,
            }
            try:
                data = self.http.get_api(config.API_REPLY_SUB, params)
            except BiliApiError as exc:
                if exc.is_risk_control:
                    self._log(f"      · 楼中楼被风控拦截（{exc.code}），跳过")
                    return
                raise

            replies = data.get("replies") or []
            if not replies:
                return

            # 本页新增条数：为 0 说明接口在重复吐同一批数据（或被折叠光了），
            # 再翻下去就是死循环。原来只看 yielded < limit，而 limit 默认是
            # 1e9，碰上重复页会一直转——实测能把一次抓取卡死 292 秒以上。
            added = 0
            for item in replies:
                if is_hidden(item):
                    continue                      # 阿瓦隆折叠评论，剔除
                comment = Comment.from_api(item, bvid="")
                if comment.rpid in seen:
                    continue
                seen.add(comment.rpid)
                yield comment
                yielded += 1
                added += 1
                if yielded >= limit:
                    return
            if added == 0:
                return

            # 硬上限：楼中楼翻页最多 60 页，防止任何形式的无限循环
            total = len(data.get("replies") or [])
            if total < config.PAGE_SIZE:
                return
            page += 1
            if page > 60:
                return

    # ------------------------------------------------------------------
    # 组合入口
    # ------------------------------------------------------------------
    def iter_comments(
        self,
        video: str,
        max_pages: int = 10,
        mode: int = config.MODE_HOT,
        max_comments: int = 0,
        progress: Optional[Callable[[str], None]] = None,
    ) -> Iterator[Comment]:
        """迭代视频下的评论（一级 + 楼中楼），按 ``rpid`` 全局去重。

        楼中楼是**边产出边抓取**的，因此这是一个真正的流式生成器，
        上层可以边收边落盘，长任务中断也不会丢数据。
        """
        bvid, aid = self.get_aid(video)
        log = progress or self._log
        log(f"  · 目标视频 aid={aid} bvid={bvid or '(未知)'}")

        seen: set = set()
        roots: List[Comment] = []

        for comment in self.iter_root_comments(aid, mode=mode, max_pages=max_pages,
                                               max_comments=max_comments):
            comment.bvid = bvid
            if comment.rpid in seen:
                continue
            seen.add(comment.rpid)
            roots.append(comment)
            yield comment

        if not self.include_replies:
            return

        pending = [c for c in roots
                   if c.rcount >= max(1, self.min_sub_rcount) and not c.is_up_top]
        if pending:
            log(f"  · 开始展开 {len(pending)} 条根评论的楼中楼"
                f"（{self.sub_workers} 路并发）")

        def fetch_one(root: Comment) -> List[Comment]:
            """抓一条根评论下的全部楼中楼。各线程独立，互不共享状态。"""
            out: List[Comment] = []
            for sub in self.iter_sub_comments(aid, root.rpid,
                                              max_items=self.max_replies_per_root):
                sub.bvid = bvid
                out.append(sub)
            return out

        # 楼中楼彼此独立，可以并发——这是上万条抓取的主要提速来源。
        # 每条根评论的请求数不多（通常 1~2 次），并发 6 路不会把接口打爆；
        # 真被限流时 iter_sub_comments 内部已有指数退避。
        done = 0
        with ThreadPoolExecutor(max_workers=self.sub_workers) as pool:
            futs = {pool.submit(fetch_one, r): r for r in pending}
            for fut in as_completed(futs):
                done += 1
                try:
                    subs = fut.result()
                except Exception:                       # noqa: BLE001
                    continue
                got = 0
                for sub in subs:
                    if sub.rpid in seen:
                        continue
                    seen.add(sub.rpid)
                    yield sub
                    got += 1
                if got and done % 20 == 0:
                    log(f"    · [{done}/{len(pending)}] 已展开 {len(seen)} 条")

    def fetch_all_comments(
        self,
        video: str,
        max_pages: int = 10,
        mode: int = config.MODE_HOT,
        max_comments: int = 0,
    ) -> List[Comment]:
        """一次性抓取全部评论（便捷方法，内存占用正比于评论数）。"""
        return list(self.iter_comments(video, max_pages=max_pages, mode=mode,
                                       max_comments=max_comments))
