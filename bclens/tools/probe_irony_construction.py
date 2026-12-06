# -*- coding: utf-8 -*-
"""验证「褒义词 + 负面事实」的反讽判据（依据 NTU Irony Corpus 的标注结构）。

NTU 语料的统计事实（1005 条确认反讽）：
* 99.6% 含**正面词**；
* 83.8% 含**负面语境**；
* 83.5% 是「褒义词 + 负面语境」并存；
* 修饰词高度集中：很×481、真是太×47、太×30、还真×24、也太×17。

而 bclens 现有机制在这批数据上只能识别 1.6%（98.4% 反讽分=0），
还把 53% 判成了正面——因为「很好」被当成真评价。

本探针先量清楚：加上这个判据后能覆盖多少、误伤多少（用正常评论做对照）。
"""
from __future__ import annotations

import json
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, ".")

# ---- 候选判据 ----
# 1) 褒义评价：程度修饰 + 正面词（NTU 里最高频的就是「很好 / 太好了 / 真是太X」）
PRAISE = re.compile(
    r"(?:很|太|真|好|挺|超|最|非常|真是太|还真是|也太|可真是)"
    r"(?:好|棒|赞|强|厉害|优秀|完美|了不起|伟大|有趣|精彩|贴心|周到|及时|"
    r"方便|专业|到位|可以|不错|行|酷|香|舒服)")
# 2) 负面事实（不是情绪词，而是**遭遇**——挂了/失败/坏掉/只剩/退步…）
NEG_FACT = re.compile(
    r"(?:挂|崩|断|坏|死|炸|掉线|失败|报错|丢|没了|没了|只剩|只剩|扣|罚|"
    r"退步|下滑|跌|亏|赔|被?封|被?禁|被?盗|被?骗|迟到|取消|延误|泡汤|"
    r"黄了|凉了|翻车|烂|差|糟|难吃|难用|难听|难受|恶心|无聊|失望)")


def detect(text: str) -> tuple:
    p = PRAISE.search(text)
    n = NEG_FACT.search(text)
    return (bool(p), bool(n), p.group(0) if p else "", n.group(0) if n else "")


def main() -> int:
    items = json.load(open("data/ntu_irony/irony_labeled.json", encoding="utf-8"))
    items = [it for it in items if "represents" not in it["text"]]   # 去掉文件头
    hit = 0
    for it in items:
        p, n, _, _ = detect(it["text"])
        if p and n:
            hit += 1
    print(f"=== NTU 反讽语料 {len(items)} 条 ===")
    print(f"  『褒义词 + 负面事实』命中: {hit} 条  {hit / len(items):.1%}")

    # 误伤对照：用三个正常语料（非反讽向）量假阳性
    import glob
    print("\n=== 假阳性对照（正常评论语料）===")
    for p in sorted(glob.glob("data/new/*.jsonl")) + sorted(glob.glob("dist/输出/*.jsonl")):
        rows = [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]
        if not rows:
            continue
        texts = [(r.get("content") or "").strip() for r in rows]
        texts = [t for t in texts if t]
        fp = sum(1 for t in texts if all(detect(t)[:2]))
        bv = rows[0].get("bvid", "?")
        print(f"  {bv:<14}{len(texts):>5} 条 → 命中 {fp:>3} 条 ({fp / len(texts):.1%})")

    print("\n=== NTU 命中样例（判据生效的样子）===")
    shown = 0
    for it in items:
        p, n, pw, nw = detect(it["text"])
        if p and n and shown < 6:
            shown += 1
            print(f"  [{pw} + {nw}] {it['text'][:56]}")

    print("\n=== 正常语料里的命中样例（看是不是误伤）===")
    rows = [json.loads(l) for l in open("data/new/BV1u6pv6GEHg.jsonl", encoding="utf-8") if l.strip()]
    shown = 0
    for r in rows:
        t = (r.get("content") or "").strip()
        p, n, pw, nw = detect(t)
        if p and n and shown < 6:
            shown += 1
            print(f"  [{pw} + {nw}] {t[:56]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
