"""语言学机制演示：逐条展示已落地的语言学规则及其效果。

用法::

    python tools/demo_linguistics.py

每节给出「语言学概念 → 中文标记 → 实测对照」，
用于验收规则是否真的生效，也便于后续调参时快速回归。
"""
from __future__ import annotations

import pathlib
import sys

sys.stdout.reconfigure(encoding="utf-8")
_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from bclens.analysis.pipeline import default_engine
from bclens import config

ENGINE = default_engine()

LABEL_ZH = config.LABEL_NAMES_ZH


def show(title: str, note: str, cases: list, width: int = 46) -> None:
    print("\n" + "=" * 78)
    print(f"【{title}】{note}")
    print("=" * 78)
    for text, expect in cases:
        r = ENGINE.analyze(text)
        mark = "✓" if (expect is None or r.label == expect) else "✗"
        ev = "；".join("%s%+.2f" % (h.term, h.contribution)
                       for h in sorted(r.hits, key=lambda x: -abs(x.contribution))[:3])
        want = LABEL_ZH.get(expect, "—") if expect else "—"
        print(f"  {mark} {text:<{width}} {LABEL_ZH[r.label]:<4}"
              f" (期望{want}) {ev}")


print("=" * 78)
print("bclens 语言学机制演示")
print("=" * 78)

# ---------------------------------------------------------------- 1 否定
show("否定辖域 Negation", "否定词 + 固定窗口 + 三类例外", [
    ("好玩", "pos"),
    ("不好玩", "neg"),
    ("别吹了", "neg"),
    ("不香吗？", "pos"),           # 反问表肯定
    ("能不能消停点", "neg"),        # 正反问不是否定
    ("非酋哭了", None),             # 「非」是构词成分，不是否定词
    ("不错", "pos"),                # 例外词表：不错 = 肯定
])

# ---------------------------------------------------------------- 2 程度
show("程度级差 Graduation", "前置副词 / 后置补语 / 弱化词", [
    ("有点拉胯", None),
    ("拉胯", None),
    ("拉胯到爆", None),
    ("数值膨胀太严重了", "neg"),
    ("非常喜欢这立绘", "pos"),
])

# ---------------------------------------------------------------- 3 反讽
show("反讽 Irony", "字面褒义 + 语境翻转 / 强制反讽 / 字面豁免", [
    ("太强了", None),                      # 单独出现偏保守
    ("太强了，这波优化，赢麻了", "neg"),     # 多个强反讽词共现 → 强制反讽
    ("这游戏真好玩，优化稀烂", "neg"),       # 有负面证据 → 翻转
    ("掰手腕赢了我，很强，可以抽", "pos"),    # 字面语境豁免
    ("他赢了一局比赛", None),
])

# ---------------------------------------------------------------- 4 人称
show("人称与立场 Perspective", "指向自己 = 共情，指向他人 = 攻击", [
    ("我破防了，剧情太感人了", "pos"),
    ("你破防了吧，这么急", "neg"),
    ("我死了", "pos"),                    # 假负面：被萌到
    ("刃应该是死不了", None),              # 剧情讨论
    ("什么神人", None),                    # 两义词降为弱信号
])

# ---------------------------------------------------------------- 5 转折
show("转折与让步 Contrast", "转折后分句权重更高", [
    ("虽然有点卡，但整体很香", "pos"),
    ("剧情很好，但是数值膨胀太严重了", "neg"),
])

# ---------------------------------------------------------------- 6 构式
show("评价构式 Construction", "不含情感词、态度藏在句式里", [
    ("就这？", "neg"),
    ("这也叫剧情？", "neg"),
    ("做的也就那样吧", "neg"),
    ("好玩个屁", "neg"),               # 构式优先于词典，压掉「好玩」的正面
    ("呵呵，你开心就好", "neg"),
    ("行吧，随便吧", "neg"),
    ("？", "neg"),
    ("画质杀疯了", "pos"),
    ("没有之一", "pos"),
])

# ---------------------------------------------------------------- 7 域标记
show("评价对象 Appreciation", "机制名词只是话题标签，极性交给修饰语", [
    ("剧情", None),                    # 域标记词不计分
    ("剧情拉胯", "neg"),
    ("美术在线", "pos"),
    ("美术在线，剧情拉胯", None),        # 并列 → 褒贬并存（非中性无情绪）
])

# ---------------------------------------------------------------- 8 混合情绪
print("\n" + "=" * 78)
print("【混合情绪 Ambivalence】正负双通道 + 冲突度")
print("=" * 78)
for text in ["美术在线，剧情拉胯", "立绘绝了，可惜策划摆烂", "yyds，太香了", "剧情一般"]:
    r = ENGINE.analyze(text)
    print(f"  {text:<26} {LABEL_ZH[r.label]:<4} 正{r.pos_score:5.2f} 负{r.neg_score:5.2f}"
          f"  mixed={str(r.mixed):<5} 冲突度={r.conflict:.2f}")

# ---------------------------------------------------------------- 9 词法边界
print("\n" + "=" * 78)
print("【词法与匹配约束】单字边界 / 子串拦截 / 缩写边界 / 本体优先")
print("=" * 78)
from bclens.nlp.lexicon import load_default_lexicon

lex = load_default_lexicon()
for text, banned in [
    ("米哈游真厉害", "哈"),        # 单字不能落在专名内部
    ("有妈妈的（起码提宝有）", "妈的"),  # 子串拦截
    ("舒服了", "服了"),
    ("wcnb", "nb"),               # 拉丁缩写要求词边界
    ("喜剧可以是轻的", None),       # 词条本体优先于变体
]:
    forms = [m.form for m in lex.find(text)]
    ok = "✓" if (banned is None or banned not in forms) else "✗"
    print(f"  {ok} {text:<24} 命中: {forms or '（无）'}")

print("\n" + "=" * 78)
print("词库规模")
print("=" * 78)
st = lex.stats()
print(f"  词目 {st['entries']}｜写法 {st['forms']}｜反讽标记 {st['irony']}")
print(f"  正/负/中性 {st['positive']}/{st['negative']}/{st['neutral']}，"
      f"共 {len(st['categories'])} 类")
