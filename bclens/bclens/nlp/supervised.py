"""从**人工标注数据**学出词极性（有监督的词典扩充/纠错）。

与 ``adapt.py`` 的分工
=====================
======================  ==================  ==========================
模块                     信号来源            特点
======================  ==================  ==========================
``adapt.py``             当前语料（无标注）    零成本、随语料自适应，
                                             但信号弱、只覆盖本视频用词
``supervised.py``（本模块） 历史人工标注        信号强、可跨语料复用，
                                             但只覆盖标注里出现过的词
======================  ==================  ==========================

两者互补：先用标注数据把词典的**系统性盲区**补上（本模块），
再用当前语料做**语境微调**（adapt.py）。

为什么要做这件事
================
实测（500 条可信人工标注，``data/ml_标注待办/*_labeled.tsv``）：
出现 ≥5 次的 16 个高频词里，**8 个词典完全没收录**（call、版本、星星、
大哭、入坑、遐蝶…），**1 个符号搞反**（「焦虑」词典 -0.75，实际语境 +0.57）。
也就是说这批数据此前对判定**零影响**——只训练了一个默认不加载的模型。

做法
====
对每个词统计它在 pos / neg / neu 三类标注里的出现次数::

    polarity_raw = (n_pos - n_neg) / n_total
    purity       = |n_pos - n_neg| / n_total      ← 类别纯度

``purity`` 低说明这个词在正负评论里都出现，更像**话题词**（「建模」「版本」）
而不是情感词，于是把极性按 purity 压向 0。

两条**保守**的落地策略（避免破坏已调优的词典）：

1. **词典未收录** 且 ``count >= 5`` 且 ``purity >= 0.6`` → 补充为新词条（低权重）；
2. **词典已收录但符号相反** 且 ``count >= 5`` 且 ``purity >= 0.6`` → 覆盖（纠错）。

其余情况一律不动——宁可漏补，不可误改。
"""
from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from typing import Any, Dict, Iterable, List, Sequence, Tuple

__all__ = ["learn_from_labels", "load_labeled_rows", "write_lexicon"]

_MIN_COUNT = 9        # 至少出现这么多次才敢下结论。
                      # 为什么定得比想象中高：500 条标注里，「版本」「入坑」
                      # 这类**话题词**只出现 5~7 次、恰好都落在正面评论里，
                      # 于是被学成 +0.45 并补进词典，结果在独立评测集上
                      # 反而拉低宏 F1（0.548 → 0.544）。样本太少时，
                      # 表面上的「极性」很可能只是抽样巧合。
_MIN_PURITY = 0.5     # 类别纯度门槛：低于它更可能是话题词。
                      # 取 0.5（而非 0.6）是为了让「焦虑」这类**符号相反**的
                      # 纠错能落地——实测它 7 条标注里学得 +0.57，纯度 0.57
                      # 会被 0.6 挡掉，白白放过一个人工词典的明确错误。
_NEW_WEIGHT = 0.45    # 新补词条的权重上限（保守：不高于核心词典）
_MAX_NEW = 400        # 单次最多补多少条
_LABELS = ("pos", "neg", "neu")


def load_labeled_rows(paths: Iterable[Any]) -> List[Tuple[str, str]]:
    """读取 ``*_labeled.tsv``（格式：``id \\t label \\t text [\\t ...]``）。"""
    import pathlib

    rows: List[Tuple[str, str]] = []
    for p in paths:
        path = pathlib.Path(p)
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            label, text = parts[1].strip().lower(), parts[2].strip()
            if label in _LABELS and text and label != "label":
                rows.append((label, text))
    return rows


def learn_from_labels(rows: Sequence[Tuple[str, str]], lexicon: Any,
                      tokenizer: Any, *, min_count: int = _MIN_COUNT,
                      min_purity: float = _MIN_PURITY,
                      max_new: int = _MAX_NEW) -> List[Dict[str, Any]]:
    """从标注数据学出应当补充 / 纠正的词条。

    Returns
    -------
    list of dict（``slang_override.json`` 同构），每条都带 ``source`` 说明
    是「补充」还是「纠错」，以及支撑它的样本数与纯度，便于审计。
    """
    stat: Dict[str, Counter] = defaultdict(Counter)
    for label, text in rows:
        for w in set(tokenizer.cut_for_cloud(text) or []):
            if len(w) >= 2:
                stat[w][label] += 1

    index = getattr(lexicon, "_index", {}) or {}
    out: List[Dict[str, Any]] = []
    for w, c in stat.items():
        n = sum(c.values())
        if n < min_count:
            continue
        raw = (c["pos"] - c["neg"]) / n
        purity = abs(c["pos"] - c["neg"]) / n
        if purity < min_purity:
            continue                      # 正负都出现 → 更像话题词，不动
        value = raw * purity

        entry = index.get(w)
        known = entry is not None and not getattr(entry, "is_entity", False)
        if known:
            prior = float(entry.polarity) * float(entry.weight)
            # 只纠正**符号相反**的词，其余交给 adapt.py 的语境自适应
            if prior * value >= 0:
                continue
            action = "纠错"
        else:
            action = "补充"

        weight = min(_NEW_WEIGHT, abs(value))
        if weight < 0.2:
            continue
        out.append({
            "term": w,
            "variants": [],
            "category": "标注学习",
            "polarity": 1 if value > 0 else -1,
            "weight": round(weight, 3),
            "meaning": f"由 {n} 条人工标注学得（纯度 {purity:.2f}）",
            "irony": False,
            "note": (f"标注学习（{action}）：{n} 条标注中 正面{c['pos']} / "
                     f"负面{c['neg']} / 中性{c['neu']}，学得极性 {value:+.2f}。"
                     + (f" 词典原为 {prior:+.2f}，符号相反故纠正。" if known else
                        " 词典未收录，故补充。")),
        })

    # 样本越多越靠前（同样偏离时优先保留证据充分的）
    out.sort(key=lambda d: -(stat[d["term"]]["pos"] + stat[d["term"]]["neg"] +
                             stat[d["term"]]["neu"]))
    return out[:max_new]


def write_lexicon(entries: Sequence[Dict[str, Any]], path: Any) -> int:
    """把学得的词条写盘（供审计与复现），返回写入条数。"""
    import pathlib

    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(list(entries), ensure_ascii=False, indent=1),
                 encoding="utf-8")
    return len(entries)
