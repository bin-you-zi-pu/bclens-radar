"""高赞评论复核：截图里那批 86~135 赞的评论，逐条溯源为什么判中性。

这批是社区情绪的代表样本，系统在它们身上表现最差，
正好用来定位「极端情感识别不足」的具体缺口。
"""
from __future__ import annotations

import pathlib
import sys

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bclens.analysis.pipeline import default_engine
from bclens.nlp.normalize import normalize
from bclens.nlp.tokenizer import build_default_tokenizer

engine = default_engine(tokenizer=build_default_tokenizer(use_jieba=False))
lex = engine.lexicon

# (赞数, 文本, 我的期望)
CASES = [
    (135, "最纯良最不霸凌最不具备攻击性群体", "neg"),
    (111, "看样子要2000块才能在回忆里有我，消费不起哦😆", "neg"),
    (111, "发这条是生怕串子没有聚集点吗[笑哭]", "neg"),
    (108, "这是二创画师的视频 右上角有水印 脑子正常的潮友们去看看是否一样", "neg"),
    (95,  "越看越好看，审美在线，衣服深得我心[鸣潮群星交错集_厉害]", "pos"),
    (92,  "净化3", None),
    (90,  "切记住，不管对面再怎么诋毁 再怎么滑坡 鸣潮目前依旧是二游界第一建模 第一演出 第一动作，这是难以撼动的事实", "pos"),
    (88,  "首先这是战双，全称战双帕弥什，其次飞霄是24年国庆出的，鸣潮是24年5月23日出", None),
    (86,  "这是我画的莉莉二创大家觉得怎么样[脸红]", None),
]

print("=" * 88)
print("高赞评论溯源")
print("=" * 88)
for likes, text, want in CASES:
    r = engine.analyze(text)
    norm = normalize(text)
    hit = "✓" if (want is None or r.label == want) else "✗"
    print(f"\n{hit} [{likes}赞] {text[:60]}")
    print(f"   判定 {r.label} {r.normalized:+.3f}   期望 {want or '—'}")
    print(f"   规范化后: {norm.text[:64]}")
    print(f"   表情: {norm.emotes or '无'}   emoji: {norm.emojis or '无'}")
    if r.hits:
        for h in sorted(r.hits, key=lambda x: -abs(x.contribution)):
            print(f"     · {h.term:<10} {h.category:<10} {h.contribution:+.3f}")
    else:
        print("     · （完全没有命中任何词条）")

print("\n" + "=" * 88)
print("高频缺失词检查：这些评论里出现、但词典没有的表达")
print("=" * 88)
PROBES = ["纯良", "霸凌", "攻击性", "消费不起", "生怕", "聚集点", "串子",
          "水印", "脑子正常", "潮友", "越看越好看", "好看", "审美在线",
          "深得我心", "诋毁", "滑坡", "第一建模", "难以撼动", "二创", "莉莉"]
for w in PROBES:
    e = lex.lookup(w)
    print("  %-12s %s" % (w, ("p=%-5s w=%-5s src=%s" %
          (e.polarity, e.weight, e.source)) if e else "✗ 不在词典"))
