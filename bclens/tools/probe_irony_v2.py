# -*- coding: utf-8 -*-
"""按 NTU 语料**实际标注**的构式实现反讽判据，并量出覆盖率与假阳性。

语料标注给出的事实（1005 条确认反讽）
--------------------------------------
* 反讽词 Top2：「好」×572、「可以再 X」×333 —— 两个框式覆盖绝大多数；
* 「可以再 X」里的 X 是**贬义词**（爛/慢/熱/機車/誇張/白目/差…），
  即「程度副词 + 贬义」表面像期待、实为挖苦；
* 负面语境多为**遭遇**而非情绪词（破財、修機車、CPU 風扇壞、自己很北七…）。

对照：bclens 现有机制在同一批数据上只识别出 1.6%，并把 53% 判成正面。
"""
from __future__ import annotations

import glob
import json
import re
import sys
import unicodedata

sys.stdout.reconfigure(encoding="utf-8")

# 构式 1：「可以再 X」X 为贬义 —— NTU 里 333 次
CAN_AGAIN = re.compile(r"可以再[\u4e00-\u9fff]{1,3}")
# 构式 2：褒义「好」的各种加强形式 —— NTU 里 572 次
HAO = re.compile(r"(?:很|太|真|挺|超|最|非常|真是|還真|还真|也太|可真是)?好(?:的|樣|样|吧|啊|了)?")
# 构式 3：其他高频反讽褒义词
OTHER_PRAISE = re.compile(
    r"偉大|伟大|了不起|沒關係|没关系|幸運|幸运|好樣|好样|銷魂|銷魂|精采|精彩|"
    r"妙|強大|强大|神奇|充實|充实|酷|棒|讚|赞|優秀|优秀|完美")
# 负面语境信号：遭遇 / 损失 / 负面结果（不是情绪词）
NEG_SIGNAL = re.compile(
    r"掛|挂|崩|斷|断|壞|坏|死|炸|掉線|掉线|失敗|失败|報錯|报错|丟|丢|沒了|没了|"
    r"只剩|剩|扣|罰|罚|退步|下滑|跌|虧|亏|賠|赔|封|禁|盜|盗|騙|骗|遲到|迟到|"
    r"取消|延誤|延误|泡湯|泡汤|黃了|黄了|涼了|凉了|翻車|翻车|爛|烂|差|糟|"
    r"難吃|难吃|難用|难用|難聽|难听|難受|难受|噁心|恶心|無聊|无聊|失望|"
    r"破財|破财|北七|維修|维修|風扇|风扇|當掉|当掉|壞掉|坏掉|痛|累|煩|烦")


def detect(text: str) -> dict:
    """返回命中的证据（不直接给结论，便于人工核验）。"""
    can = CAN_AGAIN.search(text)
    hao = HAO.search(text)
    other = OTHER_PRAISE.search(text)
    neg = NEG_SIGNAL.search(text)
    praise = can or hao or other
    return {
        "praise": praise.group(0) if praise else "",
        "kind": "可以再X" if can else ("好" if hao else ("其他褒义" if other else "")),
        "neg": neg.group(0) if neg else "",
        "hit": bool(praise and neg),
        "ordered": bool(praise and neg and praise.start() < neg.start()),
    }


def main() -> int:
    items = [it for it in json.load(open("data/ntu_irony/irony_labeled.json",
                                         encoding="utf-8"))
             if "represents" not in it["text"]]
    hits = [detect(it["text"]) for it in items]
    n = len(items)
    hit = sum(1 for h in hits if h["hit"])
    ordered = sum(1 for h in hits if h["ordered"])
    print(f"=== NTU 反讽语料 {n} 条 ===")
    print(f"  『褒义构式 + 负面信号』命中      : {hit} 条  {hit / n:.1%}")
    print(f"  其中褒义在前的（真反讽语序）    : {ordered} 条  {ordered / n:.1%}")
    from collections import Counter
    print(f"  命中的构式类型: {dict(Counter(h['kind'] for h in hits if h['hit']))}")

    print("\n=== 假阳性对照（正常评论语料）===")
    tot = fp = 0
    for p in sorted(glob.glob("data/new/*.jsonl")) + sorted(glob.glob("dist/输出/*.jsonl")):
        rows = [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]
        if not rows:
            continue
        texts = [(r.get("content") or "").strip() for r in rows]
        texts = [t for t in texts if t]
        k = sum(1 for t in texts if detect(t)["hit"])
        tot += len(texts)
        fp += k
        print(f"  {rows[0].get('bvid', '?'):<14}{len(texts):>5} 条 → 命中 {k:>3} ({k / len(texts):.1%})")
    print(f"  合计假阳性率 {fp}/{tot} = {fp / tot:.1%}")

    print("\n=== 正常语料里的命中（逐条看是否误伤）===")
    shown = 0
    for p in sorted(glob.glob("data/new/*.jsonl")):
        rows = [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]
        for r in rows:
            t = (r.get("content") or "").strip()
            d = detect(t)
            if d["hit"] and shown < 10:
                shown += 1
                print(f"  [{d['kind']}:{d['praise']} + {d['neg']}] {t[:52]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
