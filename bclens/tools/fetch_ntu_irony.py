# -*- coding: utf-8 -*-
"""下载并解析 NTU 反讽语料库，实测 bclens 的反讽机制能不能识别它们。

为什么做这个
------------
用户指出：明明有现成的开源项目和数据，我却自己手搓规则、还让人去找 PDF。
NTU Irony Corpus 就是现成数据——1012 条**已确认反讽**的微薄，且标注了结构：

    <message>
      <rhetoric>很</rhetoric>            ← 程度/语气修饰
      <ironic sentiment="pos">好</ironic> ← 褒义词（字面正面）
      <context sentiment="neg">又失眠了</context> ← 负面语境
    </message>

即「**褒义词 + 负面语境**」的反讽构式。本脚本把它还原成纯文本 + 标注，
然后喂给 bclens，看现有机制能识别多少。

数据获取：走 GitHub contents API（raw.githubusercontent.com 在本机被断连）。
"""
from __future__ import annotations

import base64
import json
import pathlib
import re
import sys
import urllib.request

sys.stdout.reconfigure(encoding="utf-8")
ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "ntu_irony"
REPO = "ntunlplab/NTU-Irony-Corpus"
FILE = "NTU_Irony_Corpus.txt"


def fetch(repo: str, path: str) -> str:
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/contents/{path}",
        headers={"User-Agent": "Mozilla/5.0", "Accept": "application/vnd.github+json"})
    data = json.loads(urllib.request.urlopen(req, timeout=30).read().decode("utf-8"))
    return base64.b64decode(data["content"]).decode("utf-8", "replace")


MSG_RE = re.compile(r"<message>(.*?)</message>", re.S)
IRONIC_RE = re.compile(r'<ironic(?:\s+sentiment="(\w+)")?>(.*?)</ironic>', re.S)
CONTEXT_RE = re.compile(r'<context(?:\s+sentiment="(\w+)")?>(.*?)</context>', re.S)
RHETORIC_RE = re.compile(r"<rhetoric>(.*?)</rhetoric>", re.S)


def parse(text: str):
    """→ [{'text': 纯文本, 'ironic': [(词, 极性)], 'context': [(句, 极性)], 'rhetoric': [词]}]"""
    out = []
    for m in MSG_RE.finditer(text):
        body = m.group(1)
        ironic = [(w.strip(), s or "") for s, w in IRONIC_RE.findall(body)]
        context = [(w.strip(), s or "") for s, w in CONTEXT_RE.findall(body)]
        rhetoric = [w.strip() for w in RHETORIC_RE.findall(body)]
        plain = re.sub(r"</?(?:message|ironic|context|rhetoric)[^>]*>", "", body).strip()
        if not plain:
            continue
        out.append({"text": plain, "ironic": ironic, "context": context,
                    "rhetoric": rhetoric})
    return out


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    cache = OUT / FILE
    if cache.is_file():
        raw = cache.read_text(encoding="utf-8")
        print(f"使用本地缓存 {cache}")
    else:
        print("从 GitHub 下载…")
        raw = fetch(REPO, FILE)
        cache.write_text(raw, encoding="utf-8")
        print(f"已保存 {cache}（{len(raw)} 字符）")

    items = parse(raw)
    print(f"\n解析出 {len(items)} 条反讽消息")
    pos_ironic = sum(1 for it in items if any(s == "pos" for _, s in it["ironic"]))
    neg_ctx = sum(1 for it in items if any(s == "neg" for _, s in it["context"]))
    both = sum(1 for it in items
               if any(s == "pos" for _, s in it["ironic"])
               and any(s == "neg" for _, s in it["context"]))
    print(f"  含『正面反讽词』: {pos_ironic} 条（{pos_ironic / len(items):.1%}）")
    print(f"  含『负面语境』  : {neg_ctx} 条（{neg_ctx / len(items):.1%}）")
    print(f"  **两者同时出现**（褒义词 + 负面语境）: {both} 条（{both / len(items):.1%}）")

    # 高频反讽词与修辞词
    import collections
    iw = collections.Counter(w for it in items for w, _ in it["ironic"])
    rw = collections.Counter(w for it in items for w in it["rhetoric"])
    print(f"\n高频反讽词 Top 15: {'、'.join(f'{w}×{c}' for w, c in iw.most_common(15))}")
    print(f"高频修辞词 Top 15: {'、'.join(f'{w}×{c}' for w, c in rw.most_common(15))}")

    # 存成纯文本，便于直接当测试集用
    plain_file = OUT / "irony_texts.txt"
    plain_file.write_text("\n".join(it["text"] for it in items), encoding="utf-8")
    json_file = OUT / "irony_labeled.json"
    json_file.write_text(json.dumps(items, ensure_ascii=False, indent=1),
                         encoding="utf-8")
    print(f"\n纯文本 -> {plain_file}\n带标注 -> {json_file}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
