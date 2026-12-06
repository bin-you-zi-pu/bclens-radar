"""语料存取：JSONL / JSON / CSV / 纯文本 的读写与导入。

设计原则
--------
* **落地格式优先 JSONL**：一行一条评论，追加写入即可，长任务中途中断也不丢已抓数据。
* **导入要宽容**：除了自己写的 JSONL，还要能吃下用户手头的 CSV、甚至直接粘贴的
  纯文本（一行一条评论），这样没有 Cookie、抓不动的时候也能把分析跑起来。
"""

from __future__ import annotations

import csv
import io
import json
import pathlib
import re
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence

from ..models import Comment

_FIELDS = [f.name for f in __import__("dataclasses").fields(Comment)]

# CSV 里可能出现的常见列名别名
_COLUMN_ALIASES = {
    "content": {"content", "message", "text", "评论", "内容", "正文", "评论内容"},
    "uname": {"uname", "user", "nickname", "author", "用户名", "昵称", "作者"},
    "like": {"like", "likes", "点赞", "点赞数"},
    "ctime": {"ctime", "time", "date", "时间", "发布时间"},
    "location": {"location", "ip", "ip_location", "属地", "ip属地"},
    "rpid": {"rpid", "id", "评论id"},
    "bvid": {"bvid", "video", "视频", "视频号"},
    "source": {"source", "来源", "平台"},
    "forum": {"forum", "吧名", "贴吧"},
}


def _normalize_header(name: str) -> str:
    key = (name or "").strip().lower()
    for field, aliases in _COLUMN_ALIASES.items():
        if key in {a.lower() for a in aliases}:
            return field
    return key


def infer_format(path: str | pathlib.Path) -> str:
    suffix = pathlib.Path(path).suffix.lower()
    return {
        ".jsonl": "jsonl", ".ndjson": "jsonl",
        ".json": "json", ".csv": "csv", ".tsv": "csv",
        ".txt": "text", ".md": "text",
    }.get(suffix, "jsonl")


# --------------------------------------------------------------------------
# 写
# --------------------------------------------------------------------------
def save_corpus(comments: Sequence[Comment], path: str | pathlib.Path,
                fmt: Optional[str] = None, append: bool = False) -> pathlib.Path:
    """保存评论到文件。"""
    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fmt = fmt or infer_format(p)

    if fmt == "jsonl":
        mode = "a" if append else "w"
        with p.open(mode, encoding="utf-8") as fh:
            for c in comments:
                fh.write(json.dumps(c.to_dict(), ensure_ascii=False) + "\n")
    elif fmt == "json":
        p.write_text(json.dumps([c.to_dict() for c in comments],
                                ensure_ascii=False, indent=2), encoding="utf-8")
    elif fmt == "csv":
        with p.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=_FIELDS, extrasaction="ignore")
            writer.writeheader()
            for c in comments:
                row = c.to_dict()
                for key in ("images", "emotes"):
                    row[key] = "|".join(row.get(key) or [])
                writer.writerow(row)
    else:
        raise ValueError(f"不支持的保存格式：{fmt}")
    return p


# --------------------------------------------------------------------------
# 读
# --------------------------------------------------------------------------
def load_corpus(path: str | pathlib.Path, fmt: Optional[str] = None,
                default_source: str = "manual") -> List[Comment]:
    """读取语料文件，自动识别格式。"""
    p = pathlib.Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"语料文件不存在：{p}")
    fmt = fmt or infer_format(p)

    if fmt == "jsonl":
        items: List[Dict[str, Any]] = []
        with p.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict):
                    items.append(obj)
        return _to_comments(items, default_source)

    if fmt == "json":
        try:
            data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSON 解析失败：{exc}") from exc
        if isinstance(data, dict):
            for key in ("comments", "data", "items", "replies"):
                if isinstance(data.get(key), list):
                    data = data[key]
                    break
            else:
                data = [data]
        return _to_comments([d for d in data if isinstance(d, dict)], default_source)

    if fmt == "csv":
        text = p.read_text(encoding="utf-8-sig", errors="replace")
        dialect = "excel-tab" if p.suffix.lower() == ".tsv" else "excel"
        reader = csv.DictReader(io.StringIO(text), dialect=dialect)
        items = []
        for row in reader:
            items.append({_normalize_header(k): v for k, v in row.items() if k})
        return _to_comments(items, default_source)

    # 纯文本：一行一条
    return load_text_lines(p, default_source=default_source)


def load_text_lines(path: str | pathlib.Path, default_source: str = "manual",
                    min_length: int = 2) -> List[Comment]:
    """从纯文本导入：一行一条评论。

    适合「抓不动但手上有材料」的场景——例如把贴吧页面复制到记事本里另存，
    或导出一段聊天记录。会自动跳过明显的空行与超长行（多为页面导航文本）。
    """
    p = pathlib.Path(path)
    comments: List[Comment] = []
    for index, raw in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines()):
        line = raw.strip()
        if len(line) < min_length:
            continue
        # 跳过硬编码的页面噪声
        if re.match(r"^(https?://|看高清大图|打开贴吧App|立即打开|前往下载)", line):
            continue
        comments.append(Comment(rpid=index + 1, content=line, source=default_source))
    return comments


def _to_comments(items: Iterable[Dict[str, Any]],
                 default_source: str = "manual") -> List[Comment]:
    out: List[Comment] = []
    for item in items:
        comment = Comment.from_dict(item)
        if not comment.source or comment.source == "bilibili":
            # 外部导入的数据若没标来源，按导入来源记
            if not item.get("source"):
                comment.source = default_source
        if not comment.content.strip():
            continue
        out.append(comment)
    return out


def iter_corpus(path: str | pathlib.Path) -> Iterator[Comment]:
    """流式读取 JSONL（大文件时省内存）。"""
    p = pathlib.Path(path)
    with p.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                yield Comment.from_dict(obj)


def merge_dedupe(paths: Sequence[str | pathlib.Path]) -> List[Comment]:
    """合并多个语料文件并按 ``(source, container, rpid/content)`` 去重。"""
    seen: set = set()
    merged: List[Comment] = []
    for path in paths:
        for comment in load_corpus(path):
            key = (comment.source, comment.container, comment.rpid, comment.content)
            if key in seen:
                continue
            seen.add(key)
            merged.append(comment)
    return merged
