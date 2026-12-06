# -*- coding: utf-8 -*-
"""临时脚本：合并 tools/_gen/*.json -> bclens/nlp/data/sentiment_general.json

做四件事：
1. 逐条清洗（term 必须是 2~8 个纯汉字、category 在枚举内、polarity/weight 合法）；
2. 剔除与现有黑话词典**任何写法**（term 或 variant）同形的条目 —— 这些会被
   既有自动机抢先匹配，属于「死条目」，留着只会让统计虚高；
3. 文件内 term 去重（按优先级保留先出现的）；
4. 输出统一字段顺序的 JSON 并打印清洗报告。
"""

import collections
import json
import pathlib
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")

ROOT = pathlib.Path(r"D:\harness看这就行\bclens")
DATA = ROOT / "bclens" / "nlp" / "data"
GEN = ROOT / "tools" / "_gen"
OUT = DATA / "sentiment_general.json"

CATEGORIES = {
    "情感-正向", "情感-负向", "情绪-唤醒", "评价-正向", "评价-负向",
    "态度-认同", "态度-否定", "认知-确定", "认知-不确定",
    "身体-不适", "感官-正向", "感官-负向",
}
POLARITIES = (-1.0, -0.5, 0.0, 0.5, 1.0)
FIELDS = ("term", "variants", "category", "polarity", "weight",
          "meaning", "irony", "note")

HAN = re.compile(r"^[\u4e00-\u9fff]+$")
BAD_CHARS = re.compile(r"[\s,，。、！!？?；;：:\"'“”‘’（）()\[\]【】<>《》/\\|~`^*#@$%&+=]")

MIN_LEN, MAX_LEN = 2, 8

# 最终各分类的**下限**：保证每类都够用；剩余名额按质量分全局竞争。
QUOTA_MIN = {
    "情感-负向": 180, "情感-正向": 112, "情绪-唤醒": 132,
    "评价-负向": 96, "评价-正向": 76, "身体-不适": 82,
    "态度-否定": 56, "态度-认同": 42, "感官-负向": 42,
    "感官-正向": 36, "认知-不确定": 22, "认知-确定": 22,
}
TOTAL_CAP = 1000           # 用户要求的 700~1000 区间上限

# 高频常用词白名单：这些是中文评论语料里真正高频、覆盖价值最高的词，
# 直接给高分保证入选（避免被「note 更长」的低频书面词挤掉）。
HIGH_FREQ = set("""
感人至深 眼眶湿润 心心念念 朝思暮想 如愿以偿 心满意足 谢天谢地 破涕为笑
触动人心 直击人心 戳中泪点 松了一口气 喜不自胜 大喜过望 雨过天晴 悠然自得
温柔以待 念念不忘 梦寐以求 一见钟情 兴致勃勃 按捺不住 心头一暖 酣畅淋漓
心有余悸 闷闷不乐 透不过气 孤零零 泣不成声 悲从中来 无可奈何 力不从心
依依不舍 难以割舍 如坐针毡 欲哭无泪 怅然若失 形单影只 寝食难安 有口难辩
如鲠在喉 郁郁寡欢 心事重重 心烦意乱 毛骨悚然 不寒而栗 心惊胆战 一蹶不振
垂头丧气 无精打采 六神无主 提不起劲 丧失兴趣 认命了 听天由命 身不由己
有苦说不出 咽不下这口气 心里不平衡 看不顺眼 自惭形秽 苦不堪言 一落千丈
抬不起头 无人理解 无能为力 生不如死 怒不可遏 愤愤不平 心神不宁 气急败坏
心里发慌 心里不舒服 空落落 心里空落落 若有所失 痛彻心扉 心如刀割 万念俱灰
哑口无言 啼笑皆非 心急如焚 笑不出来 号啕大哭 回不过神 寒毛直竖 惊掉下巴
潸然泪下 瑟瑟发抖 捧腹大笑 暴跳如雷 喜极而泣 拍案叫绝 无力吐槽 猝不及防
说不出话 叹为观止 前所未有 后颈发凉 冷汗直流 失魂落魄 意想不到 眼前一亮
天旋地转 呆若木鸡 大跌眼镜 头皮发紧 欢呼雀跃 脊背发凉 闻所未闻 万万没想到
欣喜若狂 张口结舌 晴天霹雳 悲喜交加 五味杂陈 感慨万千 思绪万千 心乱如麻
爱恨交加 百味杂陈 社会性死亡 眼泪止不住 不知说什么好 脑子嗡的一声 控制不住自己
泪如雨下 愣住了 呆住了 震撼到失语 愣了一下 满头问号 鸡皮疙瘩掉一地
眼睛发酸 上不来气 头皮一麻 眼睛发涩 胸口憋闷 声音发抖 手脚冰凉 一身冷汗
四肢无力 睡不着觉 鼻子发酸 口干舌燥 声音哽咽 彻夜难眠 辗转反侧 喉头一紧
浑身哆嗦 累得不行 坐立难安 太阳穴突突 浑身不得劲 起一身鸡皮疙瘩 心里堵得慌
心里憋得慌 心里堵得难受 心猛地一跳 直冒冷汗 汗毛直竖 抓心挠肝 心口一紧
寝食不安 心里发紧 攥紧拳头 茶饭不思 心惊肉跳 心慌意乱 手心冒汗 四肢发软
不堪入目 浮于表面 花里胡哨 老生常谈 苍白无力 套路化 生搬硬套 高开低走
强行煽情 拖泥带水 毫无亮点 缺乏新意 乏善可陈 缺乏诚意 走下坡路 味同嚼蜡
支离破碎 千篇一律 矫揉造作 逻辑不通 大不如前 空洞无物 前后矛盾 杂乱无章
毫无诚意 言之无物 形式大于内容 前言不搭后语 又臭又长 烂俗 应付了事
逻辑自洽 栩栩如生 滴水不漏 超出预期 口碑不错 出类拔萃 浑然天成 独树一帜
发人深省 恰到好处 丝丝入扣 张弛有度 独具匠心 深入浅出 精雕细琢 别具一格
经得起推敲 细致入微 刻画到位 环环相扣 水准在线 完成度高
胡说八道 冷嘲热讽 断章取义 以偏概全 危言耸听 无中生有 小题大做 不以为然
不屑一顾 不同意 故弄玄虚 指鹿为马 颠倒黑白 避而不谈 毫无逻辑 逻辑混乱
倒打一耙 混淆视听 信口开河 口是心非 漏洞百出 转移话题 答非所问 凭空捏造
歪曲事实 睁眼说瞎话 顾左右而言他 鸡蛋里挑骨头
赞不绝口 一语中的 有口皆碑 鞭辟入里 不谋而合 情有可原 说得过去 句句在理
深得我心 可以接受 合情合理 言之成理 切中要害 可以理解 无可厚非 挑不出毛病
说出了心声 英雄所见略同 站你这边 正合我意
好闻 婉转 悠扬 美不胜收 动人心弦 字正腔圆 声情并茂 画质清晰 画面精美
配色和谐 耳朵怀孕 旋律抓耳 视觉盛宴 跟手 清晰度
干涩 模糊 黯淡 异味 老土 酸臭 公鸭嗓 画面崩坏 比例失调 口齿不清 音画不同步
丑到爆 糊成一团 震耳欲聋 锯齿感 审美灾难 像素化
势必 百分之百 毋庸置疑 显而易见 果不其然 水落石出 历历在目 无可辩驳 真相大白
不言而喻 一清二楚 不容置疑 不可避免 意料之中 不出所料 十拿九稳 确有其事
确确实实 明明白白 清清楚楚
怀疑 不确定 存疑 迷茫 说不清 未知 难讲 猜不透 不好说 拿不准 云里雾里
难以判断 说不准 悬而未决 一头雾水 将信将疑 尚无定论 摸不着头脑 搞不好
吃不准 貌似 或许 疑点
""".split())

# 人工黑名单：语义上不属于情绪、或消歧成本过高的词，直接剔除
MANUAL_DROP = {
    "极其", "极度", "不得了", "透了", "醉了", "至极", "极致", "极点",
    "顶点", "巅峰", "高涨", "狂热", "拉满", "够呛",
    "一般", "勉强", "凑合", "平淡",
    "窝心", "不好意思", "别无所求", "别无他求",
}

AABB = re.compile(r"^(.)\1(.)\2$")
WEAK_SUFFIX = ("不已", "之情", "万分", "爆棚", "无比", "至极")
WEAK_PREFIX = ("真心", "深深", "为之", "满心", "精神", "暗自", "心怀")


def quality(entry):
    """词条质量分：人工核心表 / 高频白名单 > note 详实 > 词形简短通用。"""
    score = 0.0
    term = entry["term"]
    if term in HIGH_FREQ:
        score += 40.0                      # 高频常用词，覆盖价值最高
    if entry["_src"].startswith("t00"):
        score += 30.0                      # 人工撰写的高置信词表
    score += min(len(entry["note"]), 90) / 90 * 4.0
    score += {2: 3.0, 3: 2.7, 4: 2.2, 5: 1.4}.get(len(term), 0.6)
    if AABB.match(term):
        score -= 3.5                       # 「高高兴兴」这类重叠式不如本词通用
    if term.endswith(WEAK_SUFFIX):
        score -= 2.0
    if term.startswith(WEAK_PREFIX) and len(term) >= 4:
        score -= 1.5
    return score


def select(final):
    """先保每类下限，再按质量分全局补足到 TOTAL_CAP，返回 (保留, 淘汰)。"""
    by_cat = collections.defaultdict(list)
    for entry in final:
        by_cat[entry["category"]].append(entry)

    kept, rest = [], []
    for category, items in by_cat.items():
        items.sort(key=lambda e: (-quality(e), len(e["term"]), e["term"]))
        floor = QUOTA_MIN.get(category, 30)
        kept.extend(items[:floor])
        rest.extend(items[floor:])

    rest.sort(key=lambda e: (-quality(e), len(e["term"]), e["term"]))
    room = max(0, TOTAL_CAP - len(kept))
    kept.extend(rest[:room])
    dropped = rest[room:]
    return kept, dropped


def demote(dropped, kept):
    """把淘汰的长搭配降级成保留词的变体，避免白丢召回。

    「心里堵得慌」淘汰后若保留集合里有「心里堵」，就挂到它的 variants 下，
    这样 AC 自动机照样能匹配到，只是不额外占一个词条名额。
    """
    kept_terms = sorted((e["term"] for e in kept), key=len, reverse=True)
    index = {e["term"]: e for e in kept}
    demoted, lost = 0, []
    for entry in dropped:
        term = entry["term"]
        host = next((k for k in kept_terms if len(k) >= 2 and k in term), None)
        if host is None:
            lost.append(term)
            continue
        target = index[host]
        bucket = target.setdefault("variants_raw", [])
        if isinstance(bucket, list) and len(bucket) < 8 and term not in bucket:
            bucket.append(term)
            demoted += 1
        else:
            lost.append(term)
    return demoted, lost




def load_existing_forms():
    """现有黑话词典的全部写法（term + variants）。

    注意要把 ``slang_custom.json``（用户/人工补录表）也算进来：它同样由
    ``Lexicon.add`` 占位，重名的通用词条会被静默丢弃，成为「死条目」。
    """
    forms = set()
    for name in ("slang_positive.json", "slang_negative.json",
                 "slang_override.json", "slang_custom.json"):
        path = DATA / name
        if not path.is_file():
            continue
        for item in json.loads(path.read_text(encoding="utf-8")):
            forms.add(str(item.get("term") or "").strip())
            for v in item.get("variants") or []:
                forms.add(str(v).strip())
    forms.discard("")
    return forms


def fix_polarity(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return min(POLARITIES, key=lambda p: (abs(p - value), abs(p)))


def clean_variants(raw, term, all_terms):
    out, seen = [], set()
    for v in raw or []:
        v = str(v).strip()
        if not v or len(v) < 2 or v == term:
            continue
        if BAD_CHARS.search(v) and not HAN.match(v):
            continue
        if v.lower() in seen:
            continue
        if v in all_terms:          # 别的词条本体自己会命中，不必重复占位
            continue
        seen.add(v.lower())
        out.append(v)
        if len(out) >= 8:
            break
    return out


def main():
    existing = load_existing_forms()
    print(f"现有黑话词典写法数：{len(existing)}")

    files = sorted(GEN.glob("t*.json"))
    if not files:
        print("没有找到任何 _gen/t*.json")
        return 1

    raw_entries, stats = [], collections.Counter()
    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"!! 解析失败 {path.name}: {exc}")
            continue
        items = data.get("entries") if isinstance(data, dict) else data
        if not isinstance(items, list):
            print(f"!! 结构异常 {path.name}")
            continue
        for item in items:
            if isinstance(item, dict):
                item = dict(item)
                item["_src"] = path.stem
                raw_entries.append(item)
        print(f"  读入 {path.name}: {len(items)} 条")

    print(f"合计原始条目：{len(raw_entries)}")

    # --- 第一轮：收集合法 term 集合，供 variants 清洗用 ---
    staged = []
    for item in raw_entries:
        term = str(item.get("term") or "").strip()
        if not HAN.match(term or "") or not (MIN_LEN <= len(term) <= MAX_LEN):
            stats["term格式非法"] += 1
            continue
        if term in existing:
            stats["与现有词库同形(丢弃)"] += 1
            continue
        category = str(item.get("category") or "").strip()
        if category not in CATEGORIES:
            stats["category非法"] += 1
            continue
        polarity = fix_polarity(item.get("polarity"))
        if polarity is None:
            stats["polarity非法"] += 1
            continue
        try:
            weight = float(item.get("weight"))
        except (TypeError, ValueError):
            stats["weight非法"] += 1
            continue
        staged.append({
            "term": term,
            "variants_raw": item.get("variants") or [],
            "category": category,
            "polarity": polarity,
            "weight": weight,
            "meaning": str(item.get("meaning") or "").strip(),
            "irony": bool(item.get("irony")),
            "note": str(item.get("note") or "").strip(),
            "_src": item.get("_src", ""),
        })

    # 去重：先出现的（核心表优先）保留
    unique, seen_terms = [], {}
    for entry in staged:
        term = entry["term"]
        if term in seen_terms:
            stats["term重复(丢弃)"] += 1
            continue
        if term in MANUAL_DROP:
            stats["人工黑名单(丢弃)"] += 1
            continue
        seen_terms[term] = entry["_src"]
        unique.append(entry)

    # --- 配额选择：按质量分淘汰冗余与次优条目 ---
    kept, dropped = select(unique)
    demoted, lost = demote(dropped, kept)
    stats["降级为变体"] += demoted
    stats["彻底丢弃"] += len(lost)
    all_terms = {e["term"] for e in kept}

    # 淘汰清单写到 _gen 下供人工复核（不会被 t*.json 通配读到）
    (GEN / "_dropped.txt").write_text(
        "\n".join(f"{e['category']}\t{e['term']}\t{e['_src']}\t{e['note'][:40]}"
                  for e in sorted(dropped, key=lambda x: x["category"])),
        encoding="utf-8")

    # --- 第二轮：清洗 variants + 补全必填文本 ---
    final = []
    for entry in kept:
        variants = clean_variants(entry.pop("variants_raw"), entry["term"], all_terms)
        if not entry["meaning"]:
            stats["meanings缺失"] += 1
            entry["meaning"] = "（待补）"
        if not entry["note"]:
            stats["note缺失"] += 1
            entry["note"] = "（待补消歧说明）"
        entry["weight"] = round(max(0.2, min(1.0, entry["weight"])), 2)
        if entry["polarity"] == int(entry["polarity"]):
            entry["polarity"] = int(entry["polarity"])
        else:
            entry["polarity"] = float(entry["polarity"])
        entry["variants"] = variants
        ordered = {k: entry[k] for k in FIELDS}
        final.append(ordered)
    OUT.write_text(json.dumps(final, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")

    print(f"\n写出：{OUT}")
    print(f"最终条数：{len(final)}")
    print(f"变体总数：{sum(len(e['variants']) for e in final)}")
    print("清洗统计：", dict(stats))
    print("\n分类分布：")
    for cat, n in collections.Counter(e["category"] for e in final).most_common():
        print(f"  {cat:<10} {n}")
    print("\n极性分布：",
          dict(collections.Counter(e["polarity"] for e in final)))
    print("反讽标记数：", sum(1 for e in final if e["irony"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
