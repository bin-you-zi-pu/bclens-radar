"""扫出「高强度但判中性」的样本——这类是判定逻辑的矛盾信号。

强度满分却判中性，只有三种可能：
  1. 转折归属错了（真实态度被让掉的那半句抵消）
  2. 褒贬抵消（正负等强，但实际有主次）
  3. 构式/反讽没覆盖（态度藏在句式中）

这批样本的 bug 密度远高于随机抽样，改一条能修一类。
"""
from __future__ import annotations

import pathlib
import sys

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bclens.analysis.pipeline import default_engine
from bclens.store.corpus import load_corpus

engine = default_engine()
comments = load_corpus("data/BV16io9YTEqH.jsonl")

suspects = []
for c in comments:
    r = engine.analyze(c.content)
    if r.label == "neu" and r.intensity >= 0.55:
        suspects.append((r.intensity, c.like, c.content, r, c.uname))

suspects.sort(key=lambda x: (-x[0], -x[1]))

print("=" * 86)
print(f"高强度但判中性：{len(suspects)} 条（语料共 {len(comments)} 条）")
print("=" * 86)
for intensity, like, text, r, uname in suspects[:22]:
    print(f"\n[强度{intensity:.2f} 赞{like}] {text[:76]}")
    for h in sorted(r.hits, key=lambda x: -abs(x.contribution))[:6]:
        print(f"     {h.term:<12} {h.category:<12} {h.contribution:+.3f}")
    if not r.hits:
        print("     （无命中）")
