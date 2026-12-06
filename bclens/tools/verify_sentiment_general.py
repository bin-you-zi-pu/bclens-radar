# -*- coding: utf-8 -*-
"""临时脚本：验证 sentiment_general.json 的合法性与实际命中效果。

用法：$env:PYTHONIOENCODING="utf-8"; python _verify_sentiment_general.py
"""

import collections
import json
import pathlib
import sys

sys.path.insert(0, r"D:\harness看这就行\bclens")
sys.stdout.reconfigure(encoding="utf-8")

PATH = pathlib.Path(r"D:\harness看这就行\bclens\bclens\nlp\data\sentiment_general.json")

CATEGORIES = {
    "情感-正向", "情感-负向", "情绪-唤醒", "评价-正向", "评价-负向",
    "态度-认同", "态度-否定", "认知-确定", "认知-不确定",
    "身体-不适", "感官-正向", "感官-负向",
}
POLARITIES = {-1, -0.5, 0, 0.5, 1}
FIELDS = {"term", "variants", "category", "polarity", "weight",
          "meaning", "irony", "note"}

problems = []


def check(condition, message):
    if not condition:
        problems.append(message)


# ---------------------------------------------------------------- 1. 回读
d = json.load(open(PATH, encoding="utf-8"))
print("=" * 72)
print("【1】json.load 回读")
print("=" * 72)
print(len(d), len({x["term"] for x in d}))

# ---------------------------------------------------------------- 2. 字段完整性
print()
print("=" * 72)
print("【2】字段完整性 / 取值域检查")
print("=" * 72)
for i, x in enumerate(d):
    keys = set(x)
    if keys != FIELDS:
        check(False, f"[{i}] {x.get('term')} 字段集合不符: 多={keys - FIELDS} 缺={FIELDS - keys}")
    check(x["category"] in CATEGORIES, f"[{i}] {x.get('term')} category 非法: {x['category']}")
    check(x["polarity"] in POLARITIES, f"[{i}] {x.get('term')} polarity 非法: {x['polarity']}")
    check(isinstance(x["weight"], (int, float)) and 0.2 <= x["weight"] <= 1.0,
          f"[{i}] {x.get('term')} weight 越界: {x['weight']}")
    check(isinstance(x["irony"], bool), f"[{i}] {x.get('term')} irony 不是布尔")
    check(isinstance(x["variants"], list), f"[{i}] {x.get('term')} variants 不是数组")
    check(bool(x["meaning"].strip()), f"[{i}] {x.get('term')} meaning 为空")
    check(bool(x["note"].strip()), f"[{i}] {x.get('term')} note 为空")
    check(2 <= len(x["term"]) <= 8, f"[{i}] {x.get('term')} term 长度不在 2~8")
    check(all("\u4e00" <= ch <= "\u9fff" for ch in x["term"]),
          f"[{i}] {x.get('term')} term 含非汉字")

print("字段集合 / category / polarity / weight / 文本完整性：",
      "全部通过 ✅" if not problems else f"{len(problems)} 处问题 ❌")

# ---------------------------------------------------------------- 3. variants
print()
print("=" * 72)
print("【3】variants 检查（无单字、无与 term 相同、无重复）")
print("=" * 72)
bad_variants = []
for x in d:
    seen = set()
    for v in x["variants"]:
        if len(v) < 2:
            bad_variants.append(f"{x['term']} -> 单字变体「{v}」")
        if v == x["term"]:
            bad_variants.append(f"{x['term']} -> 变体与 term 相同")
        if v in seen:
            bad_variants.append(f"{x['term']} -> 变体重复「{v}」")
        seen.add(v)
check(not bad_variants, f"variants 问题 {len(bad_variants)} 处")
print("variants 问题：", "无 ✅" if not bad_variants else bad_variants[:20])

# 全局唯一性：term 不重复、term 不出现在别人的 variants 里
term_set = [x["term"] for x in d]
dup_terms = [t for t, c in collections.Counter(term_set).items() if c > 1]
check(not dup_terms, f"term 重复: {dup_terms}")
all_variants = [v for x in d for v in x["variants"]]
cross = sorted({v for v in all_variants if v in set(term_set)})
print("term 重复：", "无 ✅" if not dup_terms else dup_terms)
print("变体与其他 term 撞形：", "无 ✅" if not cross else cross[:20])

# ---------------------------------------------------------------- 4. 分布
print()
print("=" * 72)
print("【4】分类分布")
print("=" * 72)
cat_counter = collections.Counter(x["category"] for x in d)
for cat in sorted(CATEGORIES):
    n = cat_counter.get(cat, 0)
    print(f"  {cat:<12} {n:>4}  {'█' * max(1, n // 4)}")
print(f"  {'合计':<12} {len(d):>4}")
print()
print("极性分布：", dict(sorted(collections.Counter(x["polarity"] for x in d).items())))
print("irony=true：", sum(1 for x in d if x["irony"]))
print("平均 weight： %.3f" % (sum(x["weight"] for x in d) / len(d)))
print("字段总写法数（term+variants）：", len(d) + len(all_variants))

# ---------------------------------------------------------------- 5. 实测
print()
print("=" * 72)
print("【5】实测：把新词典并入 Lexicon 后跑用户给的句子")
print("=" * 72)

from bclens.nlp.lexicon import load_default_lexicon  # noqa: E402

tests = [
    "看前半段的时候觉得心里堵的要死，她那么小，与死亡为伴",
    "挺失望的，本来很期待这个版本",
    "有点心疼这个角色，塑造得太惨了",
    "这段剧情太平庸了，毫无新意",
    "我真的很佩服这个声优的演技",
    "难受，看完久久缓不过来",
    "这优化太糟糕了，卡得受不了",
]

# 5a：加载前（只看黑话+专名，不含通用情感词典）
before = load_default_lexicon(include_general=False)
print("-- 加载新词典之前（只有黑话+专名词典，1157 条）--")
for t in tests:
    hits = before.find(t)
    print("%-30s -> %s" % (t[:28], [h.form for h in hits] or "（仍无命中）"))

# 5b：把通用情感词典并进去
lex = load_default_lexicon(include_general=False)
added = lex.load_json(PATH, source="sentiment_general")
print()
print(f"-- 手动 lex.load_json(sentiment_general.json) 新增 {added} 条后 --")
for t in tests:
    hits = lex.find(t)
    print("%-30s -> %s" % (t[:28], [h.form for h in hits] or "（仍无命中）"))

print()
print("-- 命中明细（term / 类别 / 极性 / 强度）--")
for t in tests:
    print(f"\n▸ {t}")
    for h in lex.find(t):
        e = h.entry
        print(f"    · {h.form:<8} [{e.term}] {e.category:<8} "
              f"polarity={e.polarity:+.1f} weight={e.weight:.2f} "
              f"irony={str(e.irony):<5} 源={e.source}")

# ---------------------------------------------------------------- 6. 消歧抽查
print()
print("=" * 72)
print("【6】消歧抽查：容易误触发的字在无关语境下是否安分")
print("=" * 72)
probe = [
    "今天堵车堵了半小时，上班迟到了",
    "这个角色的死亡场景拍了三分钟",
    "他喜欢吃酸的东西",
    "这道菜有点辣，但是还能接受",
    "我在讨论数学题，这个函数是连续的一定成立",
    "医生说我的血压高，要注意饮食",
    "胃疼了两天，去医院看了看",
    "这首歌的旋律很复杂，和弦走向有意思",
    "这条地铁线路规划得很合理",
    "游戏里的生命值上限是 1000",
]
for t in probe:
    hits = lex.find(t)
    print("%-30s -> %s" % (t[:28], [h.form for h in hits] or "无命中（符合预期）"))

print()
print("=" * 72)
if problems:
    print(f"❌ 发现 {len(problems)} 个校验问题：")
    for p in problems[:30]:
        print("   -", p)
else:
    print("✅ 所有结构校验通过")
print("=" * 72)

# ---------------------------------------------------------------- 7. 语料回归
print()
print("=" * 72)
print("【7】真实语料回归：1244 条 B 站评论的词典命中率变化")
print("=" * 72)
corpus = pathlib.Path(r"D:\harness看这就行\bclens\data\BV16io9YTEqH.jsonl")
if corpus.is_file():
    texts = [json.loads(line)["content"]
             for line in corpus.open(encoding="utf-8") if line.strip()]
    for label, lx in (("加载新词典之前", before), ("加载新词典之后", lex)):
        miss = sum(1 for t in texts if not lx.find(t))
        print(f"  {label}：完全无命中 {miss}/{len(texts)} 条 "
              f"= {100 * miss / len(texts):.1f}%")

# ---------------------------------------------------------------- 8. 引擎端到端
print()
print("=" * 72)
print("【8】走完整情绪引擎（SentimentEngine）的端到端结果")
print("=" * 72)
try:
    from bclens.nlp.sentiment import SentimentEngine
    from bclens import config

    engine = SentimentEngine(lexicon=lex)
    for t in tests:
        r = engine.analyze(t)
        label = config.LABEL_NAMES_ZH.get(r.label, r.label)
        print(f"  {label}  得分 {r.score:+.3f}  归一化 {r.normalized:+.3f}  "
              f"强度 {r.intensity:.2f}  ← {t[:34]}")
except Exception as exc:                       # noqa: BLE001
    print("  引擎调用失败：", exc)

