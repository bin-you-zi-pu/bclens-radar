"""HTML 报告生成。

报告是**完全自包含**的单文件：CSS 与 JS 直接内联，数据以 JSON 注入，
不依赖任何外部资源，因此可以离线打开、随手转发，也不会因为 CDN 失效而变砖。
"""

from __future__ import annotations

import datetime
import html
import json
import pathlib
from typing import Any, Dict, Optional

from .. import config
from ..analysis.pipeline import AnalysisResult

_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<meta name="generator" content="bclens 0.1.0">
<style>
{css}
</style>
</head>
<body>
<div id="app"></div>
<noscript>本报告需要启用 JavaScript 才能渲染图表。</noscript>
<script>
window.__BCLENS_DATA__ = {data};
</script>
<script>
{js}
</script>
</body>
</html>
"""

# assets 缺失时的兜底样式，保证报告至少可读
_FALLBACK_CSS = """
body{font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
margin:0;padding:24px;background:#f6f7f9;color:#222;line-height:1.6}
h1{font-size:22px;margin:0 0 8px}
.card{background:#fff;border-radius:10px;padding:16px;margin:12px 0;
box-shadow:0 1px 3px rgba(0,0,0,.08)}
table{border-collapse:collapse;width:100%;font-size:14px}
th,td{border-bottom:1px solid #eee;padding:6px 8px;text-align:left}
pre{white-space:pre-wrap;word-break:break-word;background:#fafafa;padding:8px;
border-radius:6px;font-size:13px}
"""

_FALLBACK_JS = """
(function(){
  var d = window.__BCLENS_DATA__ || {};
  var app = document.getElementById('app');
  if(!app) return;
  function esc(s){return String(s==null?'':s).replace(/[&<>"]/g,function(c){
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];});}
  var o = d.overview || {}, m = d.meta || {};
  var h = [];
  h.push('<h1>'+esc(m.title||'语料分析报告')+'</h1>');
  h.push('<div class="card"><b>概览</b><br>评论总数 '+esc(o.total||0)
    +' ｜ 正面 '+esc(o.pos||0)+' ｜ 负面 '+esc(o.neg||0)
    +' ｜ 中性 '+esc(o.neu||0)+' ｜ 极性指数 '+esc(o.polarity_index||0)+'</div>');
  h.push('<div class="card"><b>高频词</b><pre>'
    + esc((d.words||[]).slice(0,60).map(function(w){return w.word+'('+w.count+')';}).join('  '))
    + '</pre></div>');
  h.push('<div class="card"><b>关键词命中</b><table><tr><th>词</th><th>分类</th><th>次数</th></tr>'
    + (d.slang||[]).slice(0,40).map(function(s){
        return '<tr><td>'+esc(s.term)+'</td><td>'+esc(s.category)+'</td><td>'+esc(s.count)+'</td></tr>';
      }).join('') + '</table></div>');
  app.innerHTML = h.join('');
})();
"""


def _read_asset(name: str) -> str:
    path = config.ASSETS_DIR / name
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _safe_json(data: Any) -> str:
    """序列化并转义，避免正文里的 ``</script>`` 提前闭合脚本标签。"""
    text = json.dumps(data, ensure_ascii=False, default=str)
    return (text.replace("</", "<\\/")
                .replace("\u2028", "\\u2028")
                .replace("\u2029", "\\u2029"))


def build_report(result: AnalysisResult, path: str | pathlib.Path,
                 title: Optional[str] = None,
                 include_comments: int = 0) -> pathlib.Path:
    """把分析结果渲染成自包含的 HTML 报告。

    Parameters
    ----------
    include_comments:
        附带多少条原始评论明细到 JSON 里（0 表示不带，报告体积更小）。
    """
    out = pathlib.Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)

    data = result.to_dict()
    resolved_title = title or result.meta.get("title") or "语料情绪分析报告"
    if include_comments:
        data["comments_detail"] = [a.to_dict()
                                   for a in result.comments[:include_comments]]

    css = _read_asset("report.css") or _FALLBACK_CSS
    js = _read_asset("report.js") or _FALLBACK_JS

    document = _TEMPLATE.format(
        title=html.escape(f"{resolved_title} · 情绪分析报告"),
        css=css,
        js=js,
        data=_safe_json(data),
    )
    out.write_text(document, encoding="utf-8")
    return out
