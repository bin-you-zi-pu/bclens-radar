#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P0 离线同步：CNMemeWiki -> bclens 争议信号词库候选。

只读公开 API，不提交内容、不直接修改词库。产出：

  candidates.jsonl   全部候选（释义、用法、例句、变体关系、建议分类/权重）
  review.csv         人工复核表（UTF-8 BOM，可直接用 Excel 打开）
  excluded.csv       被自动排除的 NSFW/风险词条（便于抽查）
  patch.json         待审核补丁（additions / updates / source_additions）
  patch.diff         补丁的 unified diff 预览
  summary.json       本次运行统计
  state.json         增量同步状态
  raw_items.json     已发现条目的轻量快照（无正文）

API 原始响应缓存在系统临时目录，不进入交付物；交付物只保留短摘要/释义。

用法：
  python scripts/cnmeme_sync.py
  python scripts/cnmeme_sync.py --skip-tags --skip-incremental
  python scripts/cnmeme_sync.py --refresh-cache

注意：
  - 站点 robots.txt: Content-Signal: search=yes, ai-train=no, use=reference
  - 仅保存短摘要/释义，不落全文，不用于模型训练，保留来源链接。
"""

from __future__ import annotations

import argparse
import concurrent.futures as futures
import csv
import difflib
import hashlib
import html
import json
import re
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

BASE_URL = "https://cnmeme.wiki"
SEARCH_PATH = "/api/v1/public/memes"
DETAIL_PATH = "/api/v1/public/memes/{slug}"
UA = "CNMemeWikiPlugin/1.0 (bclens offline lexicon sync; contact: local)"
SNAPSHOT_NAME = "raw_items.json"

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LEXICON = ROOT / "bclens_web" / "data" / "trigger_lexicon.json"
DEFAULT_OUT = ROOT / "bclens_web" / "data" / "cnmeme_sync"

# 与争议信号最相关的标签。前 10 个是核心，后 2 个用于补充圈层黑话。
TAG_SCAN = [
    "嘲讽", "反讽", "讽刺", "骂人", "脏话规避", "避讳",
    "黑称", "性别争议", "网络回怼", "抽象文化", "引战", "反串",
]

STRONG_TAGS = {
    "黑称", "骂人", "脏话规避", "避讳", "性别争议",
    "网络回怼", "引战", "挂人", "反串", "群体标签",
}
# 能说明“词条本身是争议用语”的标签；引战/挂人/反串常描述事件，不足以单独入库。
TERM_STRONG_TAGS = {
    "黑称", "骂人", "脏话规避", "避讳", "性别争议",
    "网络回怼", "群体标签",
}
MEDIUM_TAGS = {
    "嘲讽", "反讽", "讽刺", "争议", "双标", "刻板印象",
    "嘴硬", "破防", "抽象文化",
}
NSFW_TAGS = {"食雪系", "淫梦", "inmu", "成人", "R18", "色情"}
NSFW_RE = re.compile(r"食雪|淫梦|inmu|R18|成人视频|色情|裸体|性行为", re.I)
POLITICS_RE = re.compile(r"习近平|共产党|台独|港独|六四|法轮|政治|时政|两岸")
CONFLICT_TEXT_RE = re.compile(
    r"嘲讽|反讽|讽刺|贬称|黑称|骂人|脏话|谐音|缩写|引战|对线|挂人|"
    r"反串|性别|对立|群体|回怼|嘴硬|破防|争议|避讳|绕开审核"
)
VARIANT_MARKER_RE = re.compile(r"谐音|缩写|简称|代称|别称|首字母|避讳|绕开.{0,6}审核")
UNVERIFIED_RE = re.compile(r"据称|据说|未经核实|尚不明确|流传较广|具体出处")

CATEGORY_WEIGHT = {
    "identity": 3.0,
    "irony": 2.4,
    "rhetoric": 2.0,
    "emoji": 1.0,
    "generalization": 2.0,
    "aggression": 3.2,
    "meta": 2.2,
}
CATEGORY_PRIORITY = [
    "aggression", "identity", "meta", "rhetoric",
    "irony", "generalization", "emoji",
]

QUOTE_RE = re.compile(r"[「“\"]([^」”\"\n]{1,80})[」”\"]")
SECTION_NAMES = [
    "来源", "含义", "释义", "用法", "示例", "例子", "群聊用法",
    "背景", "使用场景", "注意事项", "争议", "补充说明",
]
SECTION_RE = re.compile(
    r"(?:^|(?<=[\n。；！？\s]))(" + "|".join(map(re.escape, SECTION_NAMES)) + r")\s*[:：]?\s*",
    re.M,
)
SENTENCE_SPLIT_RE = re.compile(r"[。；;\n]")


def norm(text: str) -> str:
    """归一化：NFKC、小写、去空白。用于精确比对，不做繁简转换。"""
    text = unicodedata.normalize("NFKC", text or "")
    text = text.lower()
    return re.sub(r"\s+", "", text).strip()


def parse_dt(value: str | None):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def html_to_text(raw: str) -> str:
    if not raw:
        return ""
    text = re.sub(r"<br\s*/?>", "\n", raw, flags=re.I)
    text = re.sub(r"</(?:p|div|li|ul|ol|h[1-6]|tr|table)\s*>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    text = text.replace("\u3000", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def clean_summary(text: str) -> str:
    text = re.sub(r"^\s*(?:来源|用法|含义|释义)\s*", "", text or "").strip()
    return re.sub(r"\s+", " ", text)


def first_sentence(text: str, limit: int = 90) -> str:
    text = re.sub(r"^\s*(?:来源|用法|含义|释义)\s*", "", text or "").strip()
    text = re.sub(r"\s+", " ", text)
    # 有些条目把“标题 用法 ……”压成一行，先去掉标题和“用法”前缀
    text = re.sub(r"^[^。；\n]{1,20}?\s+用法\s+", "", text)
    if not text:
        return ""
    part = SENTENCE_SPLIT_RE.split(text, maxsplit=1)[0].strip()
    return part[:limit]


def parse_sections(text: str) -> dict[str, str]:
    matches = list(SECTION_RE.finditer(text or ""))
    if not matches:
        return {}
    out: dict[str, str] = {}
    for i, match in enumerate(matches):
        start = match.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        name = match.group(1)
        body = text[start:end].strip(" \n:：")
        if body and name not in out:
            out[name] = body
    return out


def extract_examples(text: str, term: str) -> list[str]:
    out: list[str] = []
    for match in QUOTE_RE.finditer(text or ""):
        value = match.group(1).strip()
        if 2 <= len(value) <= 80 and norm(value) != norm(term):
            out.append(value)
    for line in (text or "").splitlines():
        line = line.strip()
        match = re.match(r"^(?:例如|比如|示例|例子)[：:，,\s]+(.+)$", line)
        if match:
            value = match.group(1).strip()
            if 2 <= len(value) <= 100:
                out.append(value)
    seen: set[str] = set()
    result = []
    for item in out:
        key = norm(item)
        if key and key not in seen:
            seen.add(key)
            result.append(item)
    return result[:5]


def extract_variant_pairs(text: str, title: str) -> list[tuple[str, str]]:
    """只抽取明确的“A 是 B 的谐音/缩写/代称”关系，避免把同段共现词误判为变体。"""
    if not text or not title:
        return []
    escaped = re.escape(title)
    patterns = [
        # A 是/为/就是 B 的（拼音/首字母）谐音、缩写、代称……
        re.compile(
            r"[「“\"]" + escaped + r"[」”\"]\s*"
            r"(?:不是[^，。；]{0,12}[，,；;]\s*)?"
            r"(?:是|为|即|就是)\s*"
            r"[「“\"]([^」”\"\n]{1,20})[」”\"]\s*"
            r"的?\s*(?:拼音)?(?:首字母)?\s*"
            r"(?:谐音|缩写|简称|代称|别称|替代|变体|说法)"
        ),
        # B 的谐音/缩写/代称……是 A
        re.compile(
            r"[「“\"]([^」”\"\n]{1,20})[」”\"]\s*"
            r"的?\s*(?:拼音)?(?:首字母)?\s*"
            r"(?:谐音|缩写|简称|代称|别称|替代|变体|说法)\s*"
            r"(?:是|为|即|就是)?\s*"
            r"[「“\"]" + escaped + r"[」”\"]"
        ),
        # A 读起来像 B；中间必须出现谐音/避讳/读音类标记
        re.compile(
            r"[「“\"]" + escaped + r"[」”\"](?P<gap>.{0,50}?)"
            r"(?:读起来|读作|听起来|发音)?(?:像|音近|近似)\s*"
            r"[「“\"]([^」”\"\n]{1,20})[」”\"]"
        ),
        # B 读起来像 A
        re.compile(
            r"[「“\"]([^」”\"\n]{1,20})[」”\"](?P<gap>.{0,50}?)"
            r"(?:读起来|读作|听起来|发音)?(?:像|音近|近似)\s*"
            r"[「“\"]" + escaped + r"[」”\"]"
        ),
    ]
    pairs: list[tuple[str, str]] = []
    for index, pattern in enumerate(patterns):
        for match in pattern.finditer(text):
            if index in (2, 3):
                other = (match.group(2) or "").strip()
                gap = match.groupdict().get("gap") or ""
                if not re.search(r"谐音|缩写|简称|代称|别称|避讳|替代|读起来|读作|发音", gap):
                    continue
            else:
                other = (match.group(1) or "").strip()
            if norm(other) == norm(title) or not (1 <= len(other) <= 20):
                continue
            pairs.append((title, other))
    seen: set[str] = set()
    result = []
    for pair in pairs:
        key = norm(pair[1])
        if key not in seen:
            seen.add(key)
            result.append(pair)
    return result[:3]


def variant_parent_from_item(item: dict, term: str) -> str | None:
    """搜索阶段只做“是否值得抓详情”的宽松提示，最终关系以详情正文为准。"""
    title = item.get("title") or ""
    if not title or norm(title) == norm(term) or len(title) > 14:
        return None
    text = " ".join(
        [title, item.get("summary") or ""]
        + [str(x) for x in (item.get("aliases") or [])]
        + [str(x) for x in (item.get("keywords") or [])]
    )
    for _, other in extract_variant_pairs(text, title):
        if norm(other) == norm(term):
            return term
    return None


def risk_flags_for(item: dict) -> list[str]:
    tags = set(item.get("tags") or [])
    text = " ".join([item.get("title") or "", item.get("summary") or ""])
    flags = []
    if tags & NSFW_TAGS or NSFW_RE.search(text):
        flags.append("nsfw")
    if tags & {"政治", "时政", "两岸"} or POLITICS_RE.search(text):
        flags.append("politics")
    if UNVERIFIED_RE.search(item.get("content_text") or ""):
        flags.append("unverified")
    return flags


def is_relevant(item: dict) -> bool:
    tags = set(item.get("tags") or [])
    if tags & (STRONG_TAGS | MEDIUM_TAGS):
        return True
    text = " ".join([item.get("title") or "", item.get("summary") or ""])
    return bool(CONFLICT_TEXT_RE.search(text))


def guess_category(tags: list[str], text: str) -> tuple[str | None, float]:
    scores: dict[str, float] = defaultdict(float)
    tagset = set(tags or [])
    for tag in tagset:
        if tag in {"黑称", "性别争议", "群体标签"}:
            scores["identity"] += 3
        if tag in {"骂人", "脏话规避", "避讳"}:
            scores["aggression"] += 3
        if tag in {"反讽", "讽刺"}:
            scores["irony"] += 2
        if tag == "嘲讽":
            scores["irony"] += 1
            scores["aggression"] += 0.5
        if tag in {"网络回怼", "嘴硬"}:
            scores["rhetoric"] += 2.5
        if tag in {"引战", "挂人", "反串", "对线"}:
            scores["meta"] += 3
        if tag in {"表情包", "emoji"}:
            scores["emoji"] += 3
        if tag == "群体泛化":
            scores["generalization"] += 3

    lowered = text or ""
    if re.search(r"贬称|黑称|群体|标签|称呼|女性|男性", lowered):
        scores["identity"] += 1
    if re.search(r"骂|脏话|侮辱|攻击", lowered):
        scores["aggression"] += 1
    if re.search(r"反讽|讽刺|嘲讽|阴阳", lowered):
        scores["irony"] += 1
    if re.search(r"回怼|反问|顶撞|嘴硬|不服", lowered):
        scores["rhetoric"] += 1
    if re.search(r"引战|对线|挂人|反串", lowered):
        scores["meta"] += 1

    if not scores:
        return None, 0.0
    best = max(scores, key=lambda key: (scores[key], -CATEGORY_PRIORITY.index(key)))
    if scores[best] < 1.5:
        return None, scores[best]
    return best, scores[best]


def need_boundary(term: str) -> bool:
    if re.fullmatch(r"[\x00-\x7F]+", term or ""):
        return True
    if len(term or "") == 1 and not re.match(r"[\U0001F300-\U0001FAFF]", term):
        return True
    return False


def guess_group(tags: list[str]) -> str:
    tagset = set(tags or [])
    if tagset & {"游戏梗", "电竞梗", "二次元", "虚拟主播", "玩家社群", "动漫"}:
        return "acg"
    return "general"


class RateLimiter:
    def __init__(self, min_interval: float = 0.12):
        self.min_interval = min_interval
        self.lock = threading.Lock()
        self.next_at = 0.0

    def wait(self):
        with self.lock:
            now = time.monotonic()
            delay = max(0.0, self.next_at - now)
            self.next_at = max(now, self.next_at) + self.min_interval
        if delay:
            time.sleep(delay)


class Client:
    def __init__(self, cache_dir: Path, ttl_hours: float, min_interval: float, verbose: bool):
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.ttl = ttl_hours * 3600
        self.limiter = RateLimiter(min_interval)
        self.verbose = verbose
        self.lock = threading.Lock()
        self.requests = 0
        self.cache_hits = 0
        self.errors: list[str] = []

    def _cache_path(self, url: str) -> Path:
        return self.cache_dir / (hashlib.sha1(url.encode("utf-8")).hexdigest() + ".json")

    def _read_cache(self, path: Path):
        if not path.exists():
            return None, False
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None, False
        age = time.time() - float(payload.get("fetched_at", 0))
        return payload.get("data"), age <= self.ttl

    def get_json(self, path: str, params: dict | None = None):
        url = BASE_URL + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        cache_path = self._cache_path(url)
        data, fresh = self._read_cache(cache_path)
        if fresh:
            with self.lock:
                self.cache_hits += 1
            return data

        for attempt in range(4):
            self.limiter.wait()
            try:
                request = urllib.request.Request(url, headers={
                    "User-Agent": UA,
                    "Accept": "application/json",
                })
                with urllib.request.urlopen(request, timeout=25) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                with self.lock:
                    self.requests += 1
                cache_path.write_text(json.dumps({
                    "url": url,
                    "fetched_at": time.time(),
                    "data": payload,
                }, ensure_ascii=False), encoding="utf-8")
                return payload
            except urllib.error.HTTPError as exc:
                with self.lock:
                    self.requests += 1
                if exc.code == 404:
                    return None
                if exc.code == 429:
                    retry = exc.headers.get("Retry-After")
                    wait = float(retry) if retry and retry.isdigit() else 2 ** attempt
                    time.sleep(min(wait, 30))
                    continue
                with self.lock:
                    self.errors.append(f"{exc.code} {url}")
                if attempt == 3:
                    return None
                time.sleep(1 + attempt)
            except Exception as exc:  # noqa: BLE001 - 网络错误统一降级
                with self.lock:
                    self.requests += 1
                    self.errors.append(f"{type(exc).__name__} {url}")
                if attempt == 3:
                    return None
                time.sleep(1 + attempt)
        return None

    def search(self, q: str = "", tag: str = "", limit: int = 30, offset: int = 0):
        params = {"q": q, "limit": limit, "offset": offset}
        if tag:
            params["tag"] = tag
        payload = self.get_json(SEARCH_PATH, params)
        if not payload:
            return [], False
        return payload.get("items") or [], bool(payload.get("has_more"))

    def detail(self, slug: str):
        payload = self.get_json(DETAIL_PATH.format(slug=urllib.parse.quote(slug, safe="")))
        return (payload or {}).get("item")


def merge_raw(raw: dict, item: dict, matched_by: str, variant_parent: str | None = None):
    slug = item.get("slug")
    if not slug:
        return
    entry = raw.setdefault(slug, {
        "item": item,
        "matched_by": set(),
        "variant_of": set(),
        "existing_term": None,
    })
    entry["matched_by"].add(matched_by)
    if variant_parent:
        entry["variant_of"].add(variant_parent)
    # 更新时间更晚的版本优先；否则保留信息更全的摘要
    incoming_dt = parse_dt(item.get("updated_at"))
    current_dt = parse_dt(entry["item"].get("updated_at"))
    if incoming_dt and (current_dt is None or incoming_dt > current_dt):
        entry["item"].update(item)
    elif len(item.get("summary") or "") > len(entry["item"].get("summary") or ""):
        entry["item"].update({k: v for k, v in item.items() if v not in (None, "", [], {})})


def load_lexicon(path: Path):
    data = json.loads(path.read_text(encoding="utf-8"))
    index: dict[str, dict] = {}
    for entry in data.get("entries") or []:
        key = norm(entry.get("term") or "")
        if key:
            index.setdefault(key, entry)
    return data, index


def reverse_lexicon(client: Client, entries: list[dict], raw: dict, workers: int, verbose: bool):
    """444 条词库反查：精确命中 + 变体发现。"""
    def task(entry: dict):
        term = entry.get("term") or ""
        if not term:
            return entry, []
        items, _ = client.search(q=term, limit=10)
        return entry, items

    exact_count = 0
    variant_count = 0
    done = 0
    with futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for entry, items in pool.map(task, entries):
            term = entry.get("term") or ""
            matched_exact = False
            for item in items:
                names = [item.get("title") or ""] + [str(x) for x in (item.get("aliases") or [])]
                if any(norm(name) == norm(term) for name in names):
                    merge_raw(raw, item, f"lexicon_reverse:{term}")
                    raw[item["slug"]]["existing_term"] = term
                    matched_exact = True
                    exact_count += 1
            if not matched_exact:
                for item in items[:5]:
                    parent = variant_parent_from_item(item, term)
                    if parent and norm(item.get("title") or "") not in {norm(term)}:
                        merge_raw(raw, item, f"variant_search:{term}", parent)
                        variant_count += 1
                        break
            done += 1
            if verbose and done % 50 == 0:
                print(f"  [reverse] {done}/{len(entries)}  raw={len(raw)}", flush=True)
    return exact_count, variant_count


def scan_tags(client: Client, tags: list[str], pages: int, raw: dict, workers: int, verbose: bool):
    def task(tag: str):
        found = []
        for page in range(pages):
            items, has_more = client.search(tag=tag, limit=30, offset=page * 30)
            found.extend(items)
            if not has_more:
                break
        return tag, found

    total = 0
    with futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for tag, items in pool.map(task, tags):
            kept = 0
            for item in items:
                if is_relevant(item):
                    merge_raw(raw, item, f"tag:{tag}")
                    kept += 1
            total += kept
            if verbose:
                print(f"  [tag] {tag}: {len(items)} seen, {kept} kept", flush=True)
    return total


def scan_incremental(client: Client, pages: int, state: dict, raw: dict, state_path: Path, verbose: bool):
    last_raw = state.get("last_incremental_updated_at")
    last_dt = parse_dt(last_raw)
    added = 0
    max_dt = last_dt
    seen = set(state.get("seen_slugs") or [])
    stopped = False
    for page in range(pages):
        items, has_more = client.search(q="", limit=30, offset=page * 30)
        if not items:
            break
        for item in items:
            item_dt = parse_dt(item.get("updated_at"))
            if last_dt and item_dt and item_dt <= last_dt:
                stopped = True
                break
            seen.add(item.get("slug"))
            if is_relevant(item):
                merge_raw(raw, item, "incremental")
                added += 1
            if item_dt and (max_dt is None or item_dt > max_dt):
                max_dt = item_dt
        if stopped or not has_more:
            break
    new_state = {
        "last_run_at": datetime.now(timezone.utc).isoformat(),
        "last_incremental_updated_at": max_dt.isoformat() if max_dt else last_raw,
        "seen_slugs": sorted(x for x in seen if x)[-5000:],
    }
    state_path.write_text(json.dumps(new_state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if verbose:
        print(f"  [incremental] added={added} stopped_early={stopped}", flush=True)
    return added, new_state


def build_candidate(raw_entry: dict, lex_index: dict[str, dict], detail: dict | None, has_detail: bool):
    item = dict(raw_entry["item"])
    if detail:
        item.update(detail)

    title = (item.get("title") or "").strip()
    slug = item.get("slug") or ""
    tags = [str(x) for x in (item.get("tags") or [])]
    aliases = [str(x).strip() for x in (item.get("aliases") or []) if str(x).strip()]
    keywords = [str(x).strip() for x in (item.get("keywords") or []) if str(x).strip()]

    content_text = html_to_text(item.get("content_html") or "")
    item["content_text"] = content_text
    sections = parse_sections(content_text)
    summary = clean_summary(item.get("summary") or "")
    definition = sections.get("含义") or sections.get("释义") or first_sentence(summary, 300)
    usage = sections.get("用法") or sections.get("群聊用法") or ""
    examples = extract_examples("\n".join([
        usage,
        sections.get("示例") or "",
        sections.get("例子") or "",
    ]), title)

    variant_of: set[str] = set()
    for a, b in extract_variant_pairs(content_text, title):
        other = b if norm(a) == norm(title) else a
        if norm(other) in lex_index and norm(title) not in lex_index:
            variant_of.add(lex_index[norm(other)].get("term") or other)
    for alias in aliases:
        if norm(alias) in lex_index and norm(alias) != norm(title):
            variant_of.add(lex_index[norm(alias)].get("term") or alias)

    existing_term = raw_entry.get("existing_term")
    if existing_term:
        kind = "existing_enrich"
    elif variant_of:
        kind = "new_variant"
    else:
        kind = "new"

    text_for_category = " ".join([title, summary, definition, " ".join(tags)])
    category, category_score = guess_category(tags, text_for_category)
    existing_entry = lex_index.get(norm(existing_term)) if existing_term else None
    if existing_entry:
        # 已存在词条展示原分类/权重，避免复核表建议值与词库不一致
        category = existing_entry.get("category") or category
        category_score = 9.0
    risk = risk_flags_for(item)

    confidence = 0.2
    if existing_term:
        confidence += 0.3
    if kind == "new_variant":
        confidence += 0.35
    if set(tags) & STRONG_TAGS:
        confidence += 0.25
    elif set(tags) & MEDIUM_TAGS:
        confidence += 0.1
    if category:
        confidence += 0.1
    if len(definition or "") >= 15:
        confidence += 0.1
    if examples:
        confidence += 0.05
    if "nsfw" in risk or "politics" in risk:
        confidence -= 0.6
    if "unverified" in risk:
        confidence -= 0.05
    if not tags:
        confidence -= 0.1
    if len(summary) < 20 and not definition:
        confidence -= 0.15
    confidence = max(0.0, min(0.95, confidence))

    weight = CATEGORY_WEIGHT.get(category, 2.2) if category else None
    if existing_entry and existing_entry.get("weight") is not None:
        weight = float(existing_entry.get("weight"))
    elif weight is not None:
        if kind == "new_variant":
            weight -= 0.4
        if not (set(tags) & STRONG_TAGS):
            weight -= 0.2
        weight = round(max(1.0, min(3.2, weight)), 1)

    if kind == "new_variant" and variant_of:
        note = f"{'、'.join(sorted(variant_of))}的缩写/谐音变体，常见于规避审核或圈层黑话"
    elif category == "rhetoric" and usage:
        note = first_sentence(usage, 90)
    else:
        note = first_sentence(definition or summary, 90)

    source_video = item.get("source_video") or {}
    candidate = {
        "candidate_id": f"cnmeme:{slug}",
        "term": title,
        "kind": kind,
        "cnmeme_slug": slug,
        "aliases": aliases,
        "keywords": keywords[:20],
        "tags": tags,
        "summary": summary[:300],
        "definition": definition[:500],
        "usage": usage[:500],
        "examples": examples,
        "updated_at": item.get("updated_at"),
        "source_video": {
            "bvid": source_video.get("bvid"),
            "title": source_video.get("title"),
            "creator_name": source_video.get("creator_name"),
            "published_at": source_video.get("published_at"),
        } if source_video else None,
        "matched_by": sorted(raw_entry.get("matched_by") or []),
        "existing_term": existing_term,
        "variant_of": sorted(variant_of),
        "suggest": {
            "category": category,
            "category_score": round(category_score, 2),
            "weight": weight,
            "boundary": need_boundary(title),
            "group": guess_group(tags),
            "note": note,
            "aliases": aliases,
        },
        "risk_flags": risk,
        "confidence": round(confidence, 2),
        "content_excerpt": content_text[:600],
        "detail_fetched": has_detail,
        "review": {"decision": "", "note": ""},
    }
    candidate["patch_eligible"] = is_patch_eligible(candidate, lex_index)
    return candidate


def is_patch_eligible(candidate: dict, lex_index: dict[str, dict]) -> bool:
    if candidate["kind"] not in {"new", "new_variant"}:
        return False
    if norm(candidate["term"]) in lex_index:
        return False
    if set(candidate["risk_flags"]) & {"nsfw", "politics"}:
        return False
    if candidate["confidence"] < 0.55:
        return False
    if not candidate["suggest"]["category"]:
        return False
    if len(candidate["definition"] or "") < 10:
        return False
    term = candidate["term"]
    if not (1 <= len(term) <= 12):
        return False
    if candidate["kind"] == "new_variant":
        return True
    return bool(set(candidate["tags"]) & TERM_STRONG_TAGS)


def enrich_details(client: Client, raw: dict, workers: int, max_details: int, verbose: bool):
    targets = [
        (slug, entry) for slug, entry in raw.items()
        if not risk_flags_for(entry["item"])
    ]
    # 已有词条/变体/强标签优先
    def priority(pair):
        _, entry = pair
        score = 0
        if entry.get("existing_term"):
            score += 4
        if entry.get("variant_of"):
            score += 3
        if set(entry["item"].get("tags") or []) & STRONG_TAGS:
            score += 2
        return -score

    targets.sort(key=priority)
    targets = targets[:max_details]
    details: dict[str, dict] = {}
    done = 0

    def task(pair):
        slug, _ = pair
        return slug, client.detail(slug)

    with futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for slug, detail in pool.map(task, targets):
            if detail:
                details[slug] = detail
            done += 1
            if verbose and done % 50 == 0:
                print(f"  [detail] {done}/{len(targets)}", flush=True)
    return details, len(targets)


def build_patch(base: dict, candidates: list[dict], today: str):
    additions = []
    updates = []
    seen_additions: set[str] = set()
    for candidate in candidates:
        if not candidate["patch_eligible"]:
            continue
        if norm(candidate["term"]) in seen_additions:
            continue
        seen_additions.add(norm(candidate["term"]))
        suggest = candidate["suggest"]
        entry = {
            "term": candidate["term"],
            "category": suggest["category"],
            "weight": suggest["weight"],
            "boundary": suggest["boundary"],
            "note": suggest["note"],
            "source": "CNMemeWiki 中文网络梗百科",
            "origin": "cnmeme",
        }
        if suggest["aliases"]:
            entry["aliases"] = suggest["aliases"][:10]
        if candidate["variant_of"]:
            entry["variant_of"] = candidate["variant_of"][0]
        if candidate["definition"]:
            entry["definition"] = candidate["definition"]
        if candidate["usage"]:
            entry["usage"] = candidate["usage"]
        if candidate["examples"]:
            entry["examples"] = candidate["examples"][:3]
        if candidate["tags"]:
            entry["tags"] = candidate["tags"][:15]
        entry["group"] = suggest["group"]
        entry["cnmeme"] = {
            "slug": candidate["cnmeme_slug"],
            "updated_at": candidate["updated_at"],
            "source_bvid": (candidate.get("source_video") or {}).get("bvid"),
        }
        additions.append(entry)

    existing_by_term = {norm(e.get("term") or ""): e for e in base.get("entries") or []}
    for candidate in candidates:
        if candidate["kind"] != "existing_enrich":
            continue
        # 别名命中（如 Doge -> 狗头）语义可能偏移，只对主名称完全一致的词条补元数据
        if norm(candidate["term"]) != norm(candidate.get("existing_term") or ""):
            continue
        existing = existing_by_term.get(norm(candidate["existing_term"] or ""))
        if not existing or not candidate["definition"]:
            continue
        after = {
            "definition": candidate["definition"][:500],
            "cnmeme": {
                "slug": candidate["cnmeme_slug"],
                "updated_at": candidate["updated_at"],
                "source_bvid": (candidate.get("source_video") or {}).get("bvid"),
            },
        }
        if candidate["usage"]:
            after["usage"] = candidate["usage"][:500]
        if candidate["examples"]:
            after["examples"] = candidate["examples"][:3]
        if candidate["tags"]:
            after["tags"] = candidate["tags"][:15]
        updates.append({
            "term": existing.get("term"),
            "change_kind": "metadata_enrichment",
            "before": {"note": existing.get("note") or ""},
            "after": after,
            "reason": "CNMemeWiki 释义/用法/例句补充；不改权重与分类，待人工复核。",
        })

    source_addition = {
        "id": "cnmeme",
        "name": "CNMemeWiki 中文网络梗百科",
        "url": "https://cnmeme.wiki/developers/api",
        "license": (
            "站内投稿内容未声明统一许可；robots.txt 声明 "
            "Content-Signal: search=yes, ai-train=no, use=reference"
        ),
        "usage": "仅用于离线候选发现与释义/用法参考；保留词条链接，不复制全文，不用于模型训练。",
        "assessment": (
            "梗百科而非毒性词表；普通争议词的精确覆盖率有限，"
            "谐音/缩写变体与圈层黑称价值较高；需人工复核并过滤 NSFW/时政内容。"
        ),
    }

    patch = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "target": "bclens_web/data/trigger_lexicon.json",
        "base_version": (base.get("meta") or {}).get("version"),
        "base_entry_count": len(base.get("entries") or []),
        "meta_updates": {
            "version": "0.3.0-proposed",
            "updated": today,
            "entry_count": len(base.get("entries") or []) + len(additions),
        },
        "source_additions": [source_addition],
        "additions": additions,
        "updates": updates,
        "review_required": True,
    }
    return patch


def write_patch_diff(base: dict, patch: dict, out_path: Path):
    proposed = json.loads(json.dumps(base, ensure_ascii=False))
    proposed.setdefault("entries", []).extend(patch["additions"])
    by_term = {norm(e.get("term") or ""): e for e in proposed.get("entries") or []}
    for update in patch["updates"]:
        target = by_term.get(norm(update["term"] or ""))
        if target:
            target.update(update["after"])
    if patch.get("source_additions"):
        sources = proposed.setdefault("sources", [])
        existing_ids = {s.get("id") for s in sources}
        for source in patch["source_additions"]:
            if source.get("id") not in existing_ids:
                sources.append(source)
    meta = proposed.setdefault("meta", {})
    meta.update(patch.get("meta_updates") or {})

    before = json.dumps(base, ensure_ascii=False, indent=2) + "\n"
    after = json.dumps(proposed, ensure_ascii=False, indent=2) + "\n"
    diff = difflib.unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        fromfile="bclens_web/data/trigger_lexicon.json (base)",
        tofile="bclens_web/data/trigger_lexicon.json (proposed)",
    )
    out_path.write_text("".join(diff), encoding="utf-8")


def review_priority(candidate: dict) -> str:
    if candidate["patch_eligible"]:
        return "A"
    if candidate["kind"] in {"new_variant", "existing_enrich"}:
        return "B"
    if set(candidate.get("tags") or []) & STRONG_TAGS:
        return "B"
    return "C"


def write_outputs(
    out_dir: Path,
    candidates: list[dict],
    excluded: list[dict],
    base: dict,
    patch: dict,
    summary: dict,
):
    out_dir.mkdir(parents=True, exist_ok=True)

    with (out_dir / "candidates.jsonl").open("w", encoding="utf-8") as handle:
        for candidate in candidates:
            handle.write(json.dumps(candidate, ensure_ascii=False) + "\n")

    columns = [
        "candidate_id", "term", "kind", "patch_eligible", "review_priority",
        "confidence", "suggested_category", "suggested_weight", "variant_of",
        "note", "definition", "usage", "example_1", "example_2", "tags",
        "matched_by", "cnmeme_slug", "updated_at", "source_bvid",
        "risk_flags", "decision", "reviewer_note",
    ]
    with (out_dir / "review.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        for candidate in candidates:
            suggest = candidate["suggest"]
            video = candidate.get("source_video") or {}
            writer.writerow({
                "candidate_id": candidate["candidate_id"],
                "term": candidate["term"],
                "kind": candidate["kind"],
                "patch_eligible": "yes" if candidate["patch_eligible"] else "no",
                "review_priority": review_priority(candidate),
                "confidence": candidate["confidence"],
                "suggested_category": suggest.get("category") or "",
                "suggested_weight": suggest.get("weight") if suggest.get("weight") is not None else "",
                "variant_of": "|".join(candidate.get("variant_of") or []),
                "note": suggest.get("note") or "",
                "definition": (candidate.get("definition") or "")[:300],
                "usage": (candidate.get("usage") or "")[:300],
                "example_1": (candidate.get("examples") or [""])[0],
                "example_2": (candidate.get("examples") or ["", ""])[1] if len(candidate.get("examples") or []) > 1 else "",
                "tags": "|".join(candidate.get("tags") or []),
                "matched_by": "|".join(candidate.get("matched_by") or []),
                "cnmeme_slug": candidate["cnmeme_slug"],
                "updated_at": candidate.get("updated_at") or "",
                "source_bvid": video.get("bvid") or "",
                "risk_flags": "|".join(candidate.get("risk_flags") or []),
                "decision": "",
                "reviewer_note": "",
            })

    with (out_dir / "excluded.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["term", "slug", "reason", "tags", "updated_at"],
            lineterminator="\n",
        )
        writer.writeheader()
        for item in excluded:
            writer.writerow(item)

    (out_dir / "patch.json").write_text(
        json.dumps(patch, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    write_patch_diff(base, patch, out_dir / "patch.diff")
    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def main():
    parser = argparse.ArgumentParser(description="CNMemeWiki -> bclens 词库候选离线同步")
    parser.add_argument("--lexicon", type=Path, default=DEFAULT_LEXICON)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--pages", type=int, default=8, help="增量扫描页数，每页 30 条")
    parser.add_argument("--tag-pages", type=int, default=3, help="每个标签最多扫描页数")
    parser.add_argument("--max-details", type=int, default=600)
    parser.add_argument("--cache-ttl-hours", type=float, default=24)
    parser.add_argument("--cache-dir", type=Path, default=None)
    parser.add_argument("--min-interval", type=float, default=0.12)
    parser.add_argument("--refresh-cache", action="store_true")
    parser.add_argument("--skip-tags", action="store_true")
    parser.add_argument("--skip-lexicon", action="store_true")
    parser.add_argument("--skip-incremental", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    lexicon_path = args.lexicon.resolve()
    out_dir = args.out.resolve()
    if not lexicon_path.exists():
        raise SystemExit(f"词库不存在: {lexicon_path}")
    out_dir.mkdir(parents=True, exist_ok=True)

    base, lex_index = load_lexicon(lexicon_path)
    cache_dir = args.cache_dir or (Path(tempfile.gettempdir()) / "cnmeme_sync_cache")
    if args.refresh_cache and cache_dir.exists():
        for child in cache_dir.glob("*.json"):
            child.unlink()
    client = Client(cache_dir, args.cache_ttl_hours, args.min_interval, args.verbose)

    raw: dict[str, dict] = {}
    exact_count = variant_count = tag_kept = incremental_added = 0

    print(f"词库: {lexicon_path} ({len(base.get('entries') or [])} 条)")
    print(f"输出: {out_dir}")

    # 复用上一次的快照，避免增量模式因提前停止而丢掉已发现的候选
    snapshot_path = out_dir / SNAPSHOT_NAME
    if snapshot_path.exists():
        try:
            snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
        except ValueError:
            snapshot = {}
        for slug, record in snapshot.items():
            if not isinstance(record, dict) or not record.get("item"):
                continue
            raw[slug] = {
                "item": record["item"],
                "matched_by": {"snapshot"},
                "variant_of": set(record.get("variant_of") or []),
                "existing_term": record.get("existing_term"),
            }
        print(f"  复用快照 {len(raw)} 条")

    if not args.skip_lexicon:
        print("[1/3] 词库反查 ...")
        exact_count, variant_count = reverse_lexicon(
            client, base.get("entries") or [], raw, args.workers, args.verbose
        )
        print(f"  精确命中 {exact_count} 次，变体发现 {variant_count} 个，raw={len(raw)}")

    if not args.skip_tags:
        print("[2/3] 标签扫描 ...")
        tag_kept = scan_tags(client, TAG_SCAN, args.tag_pages, raw, args.workers, args.verbose)
        print(f"  保留 {tag_kept} 条，raw={len(raw)}")

    state_path = out_dir / "state.json"
    state = {}
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except ValueError:
            state = {}

    if not args.skip_incremental:
        print("[3/3] 增量扫描 ...")
        incremental_added, _ = scan_incremental(
            client, args.pages, state, raw, state_path, args.verbose
        )
        print(f"  新增 {incremental_added} 条，raw={len(raw)}")
    else:
        state_path.write_text(
            json.dumps({
                "last_run_at": datetime.now(timezone.utc).isoformat(),
                "last_incremental_updated_at": state.get("last_incremental_updated_at"),
                "seen_slugs": state.get("seen_slugs") or [],
            }, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    snapshot_out = {
        slug: {
            "item": entry["item"],
            "existing_term": entry.get("existing_term"),
            "variant_of": sorted(entry.get("variant_of") or []),
        }
        for slug, entry in raw.items()
        if entry.get("item")
    }
    snapshot_path.write_text(
        json.dumps(snapshot_out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    print("[detail] 抓取词条详情 ...")
    details, detail_targets = enrich_details(
        client, raw, args.workers, args.max_details, args.verbose
    )
    print(f"  详情 {len(details)}/{detail_targets} 条")

    candidates = []
    excluded = []
    for slug, raw_entry in raw.items():
        item = raw_entry["item"]
        risk = risk_flags_for(item)
        if "nsfw" in risk:
            excluded.append({
                "term": item.get("title") or "",
                "slug": slug,
                "reason": "nsfw",
                "tags": "|".join(item.get("tags") or []),
                "updated_at": item.get("updated_at") or "",
            })
            continue
        candidate = build_candidate(raw_entry, lex_index, details.get(slug), slug in details)
        candidates.append(candidate)
        if "politics" in candidate["risk_flags"]:
            excluded.append({
                "term": candidate["term"],
                "slug": slug,
                "reason": "politics",
                "tags": "|".join(candidate.get("tags") or []),
                "updated_at": candidate.get("updated_at") or "",
            })

    priority_rank = {"A": 0, "B": 1, "C": 2}
    candidates.sort(
        key=lambda c: (priority_rank[review_priority(c)], -c["confidence"], c["term"])
    )
    today = datetime.now().astimezone().strftime("%Y-%m-%d")
    patch = build_patch(base, candidates, today)

    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "lexicon": str(lexicon_path),
        "base_version": (base.get("meta") or {}).get("version"),
        "base_entry_count": len(base.get("entries") or []),
        "counts": {
            "raw_items": len(raw),
            "candidates": len(candidates),
            "existing_enrich": sum(1 for c in candidates if c["kind"] == "existing_enrich"),
            "new": sum(1 for c in candidates if c["kind"] == "new"),
            "new_variant": sum(1 for c in candidates if c["kind"] == "new_variant"),
            "patch_eligible": sum(1 for c in candidates if c["patch_eligible"]),
            "excluded_nsfw": sum(1 for e in excluded if e["reason"] == "nsfw"),
            "excluded_politics": sum(1 for e in excluded if e["reason"] == "politics"),
        },
        "patch": {
            "additions": len(patch["additions"]),
            "updates": len(patch["updates"]),
            "source_additions": len(patch["source_additions"]),
        },
        "api": {
            "requests": client.requests,
            "cache_hits": client.cache_hits,
            "errors": len(client.errors),
            "error_samples": client.errors[:10],
        },
        "notes": [
            "公开只读 API；未申请提交 token。",
            "按 robots.txt 的 use=reference 使用，仅保存短摘要/释义，不用于训练。",
            "patch.json/patch.diff 为待审核提案，未修改 trigger_lexicon.json。",
            "review.csv 的 decision 列留空，请人工填写 accept/reject/duplicate/nsfw。",
        ],
    }

    write_outputs(out_dir, candidates, excluded, base, patch, summary)

    print("完成。")
    print(json.dumps(summary["counts"], ensure_ascii=False, indent=2))
    print(f"复核表: {out_dir / 'review.csv'}")
    print(f"补丁:   {out_dir / 'patch.json'}")
    print(f"请求 {client.requests} 次，缓存命中 {client.cache_hits} 次，错误 {len(client.errors)} 次")


if __name__ == "__main__":
    main()
