"""黑话词典：加载、索引与匹配。

匹配用自实现的 **Aho–Corasick 自动机**，一次线性扫描即可在文本里找出全部
词条（含变体写法）。词库规模约 600 词目 / 1500 个写法，用 AC 而不是逐个
``str.find``，在几万条评论上的差距是数量级的。

重叠处理
--------
「太典了」既能命中变体「太典了」，也能命中主词「典」。默认策略是**优先长匹配**
（贪心、不重叠），这样「太典了」按一个词计权，避免同一处情绪被重复放大。
"""

from __future__ import annotations

import collections
import dataclasses
import json
import pathlib
import re
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

from .. import config

#: 领域标记词：出现在词条名 / 分类 / 注释里就说明它是某个社区的黑话，
#: 而不是通用情感表达。用于 ``general_only`` 过滤。
DOMAIN_HINTS: Tuple[str, ...] = (
    "二游", "手游", "抽卡", "卡池", "米哈游", "鹰角", "库洛", "方舟", "原神",
    "崩铁", "鸣潮", "终末地", "干员", "命座", "满潜", "限定池", "游戏批评",
    "群体标签", "阴阳怪气", "反讽褒奖", "失望退坑",
)


def _read_entries(path: pathlib.Path) -> List[Dict[str, Any]]:
    """读词典 JSON 并归一成条目列表（兼容 dict 包装与单条对象）。"""
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if isinstance(data, dict):
        for key in ("lexicon", "terms", "entries", "items"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
        else:
            data = [data]
    if not isinstance(data, list):
        return []
    return [d for d in data if isinstance(d, dict)]


def _is_domain_entry(item: Dict[str, Any]) -> bool:
    """这条词目是否带领域标记（黑话）。"""
    blob = " ".join(str(item.get(k) or "")
                    for k in ("term", "category", "note", "domain"))
    return any(h in blob for h in DOMAIN_HINTS)


# --------------------------------------------------------------------------
# 数据结构
# --------------------------------------------------------------------------
@dataclasses.dataclass
class Entry:
    """一个词典条目。"""

    term: str
    variants: List[str] = dataclasses.field(default_factory=list)
    category: str = ""
    polarity: float = 0.0
    weight: float = 0.5
    meaning: str = ""
    irony: bool = False
    note: str = ""
    source: str = ""
    domain: str = ""          # 领域标记：游戏名 / 角色名 / 厂商名等
    is_entity: bool = False   # 是否只是专名（不参与情绪打分）

    @property
    def forms(self) -> List[str]:
        out = [self.term]
        for v in self.variants:
            v = (v or "").strip()
            if v and v != self.term:
                out.append(v)
        return out

    def to_dict(self) -> Dict[str, Any]:
        d = dataclasses.asdict(self)
        return d


@dataclasses.dataclass
class Match:
    """一次命中。"""

    entry: Entry
    form: str
    start: int
    end: int

    @property
    def length(self) -> int:
        return self.end - self.start


# --------------------------------------------------------------------------
# Aho–Corasick
# --------------------------------------------------------------------------
class AhoCorasick:
    """多模式串匹配自动机（大小写不敏感，便于匹配 yyds/YYDS）。"""

    __slots__ = ("goto", "fail", "out", "_built")

    def __init__(self) -> None:
        self.goto: List[Dict[str, int]] = [{}]
        self.fail: List[int] = [0]
        self.out: List[List[Tuple[str, Any]]] = [[]]
        self._built = False

    def add(self, word: str, payload: Any) -> None:
        if not word:
            return
        node = 0
        for ch in word.lower():
            nxt = self.goto[node].get(ch)
            if nxt is None:
                self.goto.append({})
                self.fail.append(0)
                self.out.append([])
                nxt = len(self.goto) - 1
                self.goto[node][ch] = nxt
            node = nxt
        self.out[node].append((word, payload))
        self._built = False

    def build(self) -> None:
        if self._built:
            return
        queue = collections.deque()
        for ch, nxt in self.goto[0].items():
            self.fail[nxt] = 0
            queue.append(nxt)
        while queue:
            node = queue.popleft()
            for ch, nxt in self.goto[node].items():
                f = self.fail[node]
                while f and ch not in self.goto[f]:
                    f = self.fail[f]
                self.fail[nxt] = self.goto[f].get(ch, 0)
                if self.fail[nxt] == nxt:      # 自我保护，正常不会触发
                    self.fail[nxt] = 0
                self.out[nxt].extend(self.out[self.fail[nxt]])
                queue.append(nxt)
        self._built = True

    def search(self, text: str) -> Iterator[Tuple[int, int, str, Any]]:
        """产出 ``(start, end, 命中的写法, payload)``。"""
        if not self._built:
            self.build()
        node = 0
        goto, fail, out = self.goto, self.fail, self.out
        for i, ch in enumerate(text.lower()):
            while node and ch not in goto[node]:
                node = fail[node]
            node = goto[node].get(ch, 0)
            if node:
                for word, payload in out[node]:
                    yield i - len(word) + 1, i + 1, word, payload


# --------------------------------------------------------------------------
# 词典
# --------------------------------------------------------------------------
_CJK_OR_WORD = re.compile(r"^[\u4e00-\u9fffA-Za-z0-9_\-\.]+$")
_CJK_CHAR = re.compile(r"[\u4e00-\u9fff]")

# 子串误匹配拦截表：{词条: 左侧禁用字符}
#
# 短词经常是更长词的组成部分，一旦作为子串命中就会**凭空造出情绪**。
# 实测把「有妈妈的」判成脏话（命中「妈的」）、把「舒服了」判成阴阳（命中「服了」）。
# 这类问题的共同点是「左侧那个字说明它其实是另一个词的一部分」，
# 所以用一张左邻禁用表来挡，比给所有短词加统一边界规则更精准——
# 后者会误杀「我死了」「我服了」这种正常用法。
_SUBSTRING_BLOCK: Dict[str, str] = {
    "妈的": "妈干后大姨姥",       # 妈妈的 / 干妈的 / 后妈的
    "服了": "舒",                 # 舒服了
    "醉了": "陶心",               # 陶醉了 / 心醉了
    "麻了": "芝酥",               # 芝麻了 / 酥麻了
    "绝了": "拒断隔谢",           # 拒绝了解 / 断绝了
    "笑了": "偷嘲冷",             # 偷笑了 / 嘲笑了
    "哭了": "啼",                 # 啼哭了
    "来了": "回进出过",           # 回来了 / 进来了
    "没了": "淹吞",               # 淹没了 / 吞没了
    "懂了": "弄",                 # 弄懂了
    "行了": "进流执",             # 进行了 / 流行了
}

# 单字词条的边界判定：只有当前后字符「不是构词成分」时才算独立成词。
# 左侧允许出现这些功能字（否定词/程度副词/代词/助词），例如「不香」「很香」
# 里的「香」是独立的词；而「米哈游」里的「哈」、「狗粮」里的「狗」不是。
_SINGLE_CHAR_LEFT_OK: set = set(
    "不没别无非未莫勿甭太真很挺好超级巨贼蛮都也就又还更最"
    "我你他她它们这那谁啥怎多少么吧吗呢啊呀哦嗯的地得着过"
    "是的有和与或及在到从对把被让给"
    # ---- 名词性尾字 ----
    # 这类字后面直接跟单字情感词时构成「主谓」结构，该单字是**独立谓语**，
    # 而不是构词成分（「剧情烂」「特效差」「味道好」「手感烂」「画面糊」）。
    #
    # 为什么要专门补这批：漏掉它们会让「我喜欢角色但剧情烂」里的「烂」
    # **完全不命中**，整句被误判成正面——实测就是如此。负面漏判比误判代价更高。
    # 这仍是启发式（「灿烂」的「烂」在「阳光灿烂」里靠右边界与词表兜住），
    # 更彻底的做法是用分词结果判断单字词是否独立成词。
    "情效技局面质容声光价味感度量型款色形力"
    "气心手眼耳口身头脸脑血肉骨皮毛"
    "水火风雨云山河花草树木石土"
    "影剧片台场店馆院"
    "车船机电网络线桥房屋门窗"
    "性品格德行"
)
_SINGLE_CHAR_RIGHT_OK: set = set(
    "吗么吧呢啊呀哇哦噢嗯唉诶了的地得着过个们些"
    "是不没别好差强"
)


class Lexicon:
    """黑话词典容器。"""

    def __init__(self, entries: Optional[Iterable[Entry]] = None) -> None:
        self.entries: List[Entry] = []
        self._index: Dict[str, Entry] = {}
        self._automaton: Optional[AhoCorasick] = None
        if entries:
            for e in entries:
                self.add(e)

    # ------------------------------------------------------------------
    # 构建
    # ------------------------------------------------------------------
    def add(self, entry: Entry, replace: bool = False) -> bool:
        """加入词条。``replace=True`` 时覆盖同名词条的既有定义。"""
        if not entry or not entry.term:
            return False
        existing = self._index.get(entry.term)
        if existing is not None:
            if not replace:
                return False
            # 覆盖：换掉列表中的对象并让自动机失效（旧变体随之失效）
            try:
                position = self.entries.index(existing)
            except ValueError:
                self.entries.append(entry)
            else:
                self.entries[position] = entry
            self._index[entry.term] = entry
            self._automaton = None
            return True
        self.entries.append(entry)
        self._index[entry.term] = entry
        self._automaton = None
        return True

    def extend(self, entries: Iterable[Entry]) -> int:
        return sum(1 for e in entries if self.add(e))

    def _automaton_of(self) -> AhoCorasick:
        if self._automaton is None:
            automaton = AhoCorasick()
            for entry in self.entries:
                for form in entry.forms:
                    if form and _CJK_OR_WORD.match(form):
                        automaton.add(form, entry)
            automaton.build()
            self._automaton = automaton
        return self._automaton

    # ------------------------------------------------------------------
    # 加载
    # ------------------------------------------------------------------
    @staticmethod
    def entry_from_dict(data: Dict[str, Any], source: str = "") -> Optional[Entry]:
        term = str(data.get("term") or data.get("name") or "").strip()
        if not term:
            return None
        polarity = data.get("polarity", 0)
        weight = data.get("weight", 0.5)
        try:
            polarity = float(polarity)
        except (TypeError, ValueError):
            polarity = 0.0
        try:
            weight = float(weight)
        except (TypeError, ValueError):
            weight = 0.5
        variants = data.get("variants") or []
        if isinstance(variants, str):
            variants = [v for v in variants.split("|") if v]
        return Entry(
            term=term,
            variants=[str(v).strip() for v in variants if str(v).strip()],
            category=str(data.get("category") or ""),
            polarity=polarity,
            weight=max(0.0, min(1.0, weight)),
            meaning=str(data.get("meaning") or ""),
            irony=bool(data.get("irony")),
            note=str(data.get("note") or ""),
            source=source or str(data.get("source") or ""),
            domain=str(data.get("domain") or data.get("kind") or ""),
        )

    def load_json(self, path: str | pathlib.Path, source: str = "",
                  replace: bool = False) -> int:
        p = pathlib.Path(path)
        if not p.is_file():
            return 0
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return 0
        if isinstance(data, dict):
            # 允许 {"lexicon": [...]} / {"terms": [...]} 形式
            for key in ("lexicon", "terms", "entries", "items"):
                if isinstance(data.get(key), list):
                    data = data[key]
                    break
            else:
                data = [data]
        if not isinstance(data, list):
            return 0
        count = 0
        for item in data:
            if not isinstance(item, dict):
                continue
            entry = self.entry_from_dict(item, source=source or p.name)
            if entry and self.add(entry, replace=replace):
                count += 1
        return count

    def load_entries(self, items: Sequence[Dict[str, Any]],
                     source: str = "", replace: bool = False) -> int:
        """加载**已解析**的条目列表（供预过滤后使用，见 ``general_only``）。"""
        count = 0
        for item in items:
            entry = self.entry_from_dict(item, source=source)
            if entry and self.add(entry, replace=replace):
                count += 1
        return count

    def prune_degree_compounds(self) -> int:
        """移除「程度副词 + 情感词」形式的组合词条。

        为什么必须裁掉：这类组合如果一部分是词条、一部分靠程度系统处理，
        强度就会不一致——实测「很喜欢」是词条（w=0.72，无修饰）而
        「超级喜欢」靠程度副词（w=0.7 × 1.8），结果前者强度 0.59、后者 0.97，
        同样是「喜欢」，只是程度词不同，差别却大到跨档。

        裁掉之后统一由 :class:`~bclens.nlp.sentiment.SentimentEngine` 的
        Graduation 系统（DEGREE_UP 倍率表）处理，保证一致性。
        注意专名与裁决表词条不参与裁剪。
        """
        prefixes = ("极其", "非常", "超级", "特别", "十分", "相当", "太", "超",
                    "巨", "贼", "很", "好", "挺", "蛮")

        def _is_compound(form: str) -> bool:
            """form 是否形如「程度词 + 某个已有词条」。"""
            for prefix in prefixes:
                if not form.startswith(prefix):
                    continue
                remainder = form[len(prefix):]
                if len(remainder) < 2:
                    continue
                base = self._index.get(remainder)
                if base is not None and not base.is_entity and base.source != "override":
                    return True
            return False

        removed = 0
        for entry in list(self.entries):
            if entry.is_entity or entry.source == "override":
                continue
            # 1) 词条本体就是程度组合
            if _is_compound(entry.term):
                self.entries.remove(entry)
                self._index.pop(entry.term, None)
                self._automaton = None
                removed += 1
                continue
            # 2) 变体里混着程度组合（实测「很喜欢」就藏在「喜欢」的 variants 里，
            #    所以光看 term 是裁不掉的）
            kept = [v for v in entry.variants if not _is_compound(v)]
            if len(kept) != len(entry.variants):
                removed += len(entry.variants) - len(kept)
                entry.variants = kept
                self._automaton = None
        return removed

    def load_entities(self, path: str | pathlib.Path) -> int:
        """加载专名表（游戏 / 厂商 / 角色 / 社区词）。

        专名条目的 ``polarity`` 为 0、``is_entity=True``，**不参与情绪打分**，
        但它们必须进入匹配自动机：一是为词云与角色提及统计提供规范词形，
        二是占住位置避免单字黑话在专名内部误命中（「米哈游」→ 不该命中「哈」）。
        """
        p = pathlib.Path(path)
        if not p.is_file():
            return 0
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return 0
        if not isinstance(data, dict):
            return 0

        count = 0
        groups = (
            ("games", "游戏"),
            ("companies", "厂商"),
            ("characters", "角色"),
        )
        for key, domain in groups:
            for item in data.get(key) or []:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "").strip()
                if not name:
                    continue
                game = str(item.get("game") or "").strip()
                aliases = item.get("aliases") or []
                if isinstance(aliases, str):
                    aliases = [aliases]
                # 丢弃单字别名（「原神」的「原」、「鸣潮」的「鸣」）。
                # 单字专名会命中大量无关词（「原来」「鸣叫」），
                # 收益远小于噪音，专名统计只保留 2 字以上的写法。
                clean_aliases = [str(a).strip() for a in aliases
                                 if len(str(a).strip()) >= 2]
                entry = Entry(
                    term=name,
                    variants=clean_aliases,
                    category="专名",
                    polarity=0.0,
                    weight=0.0,
                    meaning=str(item.get("note") or item.get("type") or ""),
                    source="entities",
                    domain=f"{domain}·{game}" if game else domain,
                    is_entity=True,
                )
                if self.add(entry):
                    count += 1

        # 社区词（抽卡/攻略/同人/官方等）同样按专名处理，只提供词形
        for item in data.get("community_terms") or []:
            if not isinstance(item, dict):
                continue
            term = str(item.get("term") or "").strip()
            if not term:
                continue
            entry = Entry(
                term=term, category="领域词", polarity=0.0, weight=0.0,
                source="entities", domain=str(item.get("kind") or "社区"),
                is_entity=True,
            )
            if self.add(entry):
                count += 1
        return count

    def load_default(self, include_general: bool = True,
                     general_only: bool = False) -> Dict[str, int]:
        """加载组件内置词库 + 用户自定义词库。

        顺序很关键：黑话 > 口语评论词 > 通用情感 > 专名 > 裁决。
        黑话与口语词是高频高精度表达，先占位；专名只占位不打分；裁决表最后覆盖。

        Parameters
        ----------
        include_general:
            是否加载通用情感词典（``sentiment_general.json``）。**默认开启**。

            关掉它会得到一个严重残缺的词典——连「好看」「诋毁」「失望」
            这类最基础的情感词都不认识。实测一批 86~135 赞的高赞评论里，
            「越看越好看，审美在线，衣服深得我心」这种明确好评会**完全零命中**。

            它确实会带来假阳性（在描述剧情的句子里也会命中），但那是
            **抑制机制**要解决的问题（同句有黑话时降权、无评价语境时降权、
            反预期取消正面），而不是靠把词删掉来回避。词表是能力下限，
            抑制是精度上限，两者不能互相替代。
        general_only:
            **只保留通用词表**，滤掉带领域标记（二游 / 抽卡 / 角色 等）的词条。
            实测依据：词典 2432 条里带领域标记的只有 159 条（6.5%），
            在 10639 条真实语料、10225 次命中里，领域词只贡献了 310 次（3.0%）
            ——**通用能力承担了 97% 的判定**。

            因此这个开关的意义是：让"通用分析器"成为可验证的默认形态，
            领域词表按需挂载（见 ``config.custom_dirs()``），而不是把
            某个社区的黑话当成产品主体。
        """
        stats: Dict[str, int] = {}
        builtin = [
            ("negative", config.DATA_DIR / "slang_negative.json"),
            ("positive", config.DATA_DIR / "slang_positive.json"),
            ("custom", config.DATA_DIR / "slang_custom.json"),
        ]
        if include_general:
            builtin.insert(3, ("general",
                               config.DATA_DIR / "sentiment_general.json"))
        # 评论口语词表放**最后**：它是通用域的补充（「好吃 / 态度好 / 分量足」
        # 这类评论高频表达），不是来覆盖既有词条的。
        #
        # 为什么必须排在后面：``Lexicon.add()`` 是「先到先得」，若口语词表先
        # 加载，与既有词条重名的条目（实测 63 条，如「很好」「不错」「喜欢」）
        # 会把原词条挤掉，**连带它的 variants 一起丢失**——「很好」的 variants
        # 里含「真好」，于是「配得真好」零命中，实测把一句明确好评从 pos 打成
        # neu。补充词表不能以破坏既有覆盖为代价。
        builtin.append(("colloquial", config.DATA_DIR / "colloquial.json"))
        for name, path in builtin:
            if general_only and name in ("negative", "positive", "custom"):
                # 只保留通用词条：滤掉带领域标记的黑话
                kept = [d for d in _read_entries(path) if not _is_domain_entry(d)]
                n = self.load_entries(kept, source=name)
            else:
                n = self.load_json(path, source=name)
            if n:
                stats[name] = n

        # 用户目录优先占位，便于覆盖内置词条
        for folder in config.custom_dirs():
            for filename in ("slang_custom.json", "slang_negative.json",
                             "slang_positive.json"):
                path = folder / filename
                if path.is_file():
                    n = self.load_json(path, source=f"custom:{filename}")
                    if n:
                        stats[f"custom:{filename}"] = n

        # 标注学习词典（由 tools/build_learned.py 从人工标注生成）：
        # 以**覆盖**语义加载，因为它包含对既有词条的纠错；
        # 人工裁决表 slang_override.json 仍在最后兜底，优先级更高。
        n = self.load_json(config.DATA_DIR / "learned.json",
                           source="learned", replace=True)
        if n:
            stats["learned"] = n

        n = self.load_entities(config.DATA_DIR / "entities.json")
        if n:
            stats["entities"] = n

        # 裁掉「很喜欢」这类组合词条，统一交给程度系统处理（保证强度一致）
        pruned = self.prune_degree_compounds()
        if pruned:
            stats["pruned_degree_compounds"] = -pruned

        # 跨库同形词裁决表：**最后加载并以覆盖语义生效**。
        # 负面库与正面库存在 28 个同形词（其中 10 个极性直接冲突，例如
        # 「人权卡」一边判 -1 一边判 +1），必须显式裁决，否则结果取决于加载顺序。
        n = self.load_json(config.DATA_DIR / "slang_override.json",
                           source="override", replace=True)
        if n:
            stats["override"] = n
        return stats

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------
    @staticmethod
    def _single_char_ok(text: str, start: int, end: int) -> bool:
        """单字符词条是否「独立成词」。

        两类误匹配必须挡住：

        * **中文单字**：「哈」在「米哈游」里、「狗」在「狗粮」里都不是独立的词，
          而词表里有大量单字黑话与语气词，不约束会严重污染判定。
        * **单字母专名**：「W」（明日方舟角色）会命中任何含 w 的词，
          「wc」「www」「new」全都会算成提及该角色。
        """
        left = text[start - 1] if start > 0 else ""
        right = text[end] if end < len(text) else ""

        if left:
            if _CJK_CHAR.match(left):
                if left not in _SINGLE_CHAR_LEFT_OK:
                    return False
            elif left.isalnum():
                return False      # 紧挨着字母/数字 → 是更长 token 的一部分
        if right:
            if _CJK_CHAR.match(right):
                if right not in _SINGLE_CHAR_RIGHT_OK:
                    return False
            elif right.isalnum():
                return False
        return True

    def find(self, text: str, longest_only: bool = True,
             include_entities: bool = False) -> List[Match]:
        """在文本中查找所有词条命中。

        Parameters
        ----------
        longest_only:
            True 时做贪婪的「优先长匹配」，丢弃被长匹配覆盖的短匹配。
        include_entities:
            是否返回纯专名条目。注意：**专名始终参与重叠消解**——
            「米哈游」是专名、不参与打分，但必须占住 ``[0,3)`` 这段位置，
            否则里面的单字「哈」会作为语气词漏出来。
        """
        if not text:
            return []

        pooled: List[Match] = []
        for start, end, form, entry in self._automaton_of().search(text):
            if start < 0:
                continue

            # 单字符词条必须独立成词（「哈」不能在「米哈游」里命中）
            if len(form) == 1 and _CJK_CHAR.match(form) \
                    and not self._single_char_ok(text, start, end):
                continue

            # 纯拉丁缩写（nb / op / xz / wc）要求真正的前后词边界，
            # 否则「wcnb」里的 nb 会被当成「牛逼」
            if form.isascii() and form.isalnum():
                if (start > 0 and text[start - 1].isalnum()) \
                        or (end < len(text) and text[end].isalnum()):
                    continue

            # 子串误匹配拦截：「有妈妈的」不该命中「妈的」
            blocked = _SUBSTRING_BLOCK.get(form)
            if blocked and start > 0 and text[start - 1] in blocked:
                continue

            pooled.append(Match(entry=entry, form=form, start=start, end=end))

        if not pooled:
            return []

        if not longest_only:
            return [m for m in pooled if include_entities or not m.entry.is_entity]

        # 贪婪消解重叠：起点升序、长度降序（专名也一起参与）。
        #
        # 排序键有两级，顺序不能反：
        #   1. **情绪词条优先于专名**。专名表里也收了「数值膨胀」这类词
        #      （作为领域标记，polarity=0），如果让专名胜出，情绪词就被架空了。
        #   2. **词条本体优先于变体**。否则会被变体旁路——正面库有个词条
        #      「可以可以」把「可以」列作变体，裁决表对「可以」的覆盖就永远不生效。
        pooled.sort(key=lambda m: (
            m.start,
            -m.length,
            1 if m.entry.is_entity else 0,
            0 if m.form == m.entry.term else 1,
        ))
        resolved: List[Match] = []
        last_end = -1
        for m in pooled:
            if m.start >= last_end:
                resolved.append(m)
                last_end = m.end

        if not include_entities:
            resolved = [m for m in resolved if not m.entry.is_entity]
        return resolved

    def lookup(self, term: str) -> Optional[Entry]:
        return self._index.get(term)

    def by_category(self) -> Dict[str, List[Entry]]:
        out: Dict[str, List[Entry]] = collections.defaultdict(list)
        for e in self.entries:
            out[e.category or "未分类"].append(e)
        return dict(out)

    def irony_terms(self) -> List[str]:
        return [e.term for e in self.entries if e.irony]

    def stats(self) -> Dict[str, Any]:
        cats = collections.Counter(e.category or "未分类" for e in self.entries)
        forms = sum(len(e.forms) for e in self.entries)
        return {
            "entries": len(self.entries),
            "forms": forms,
            "categories": dict(cats),
            "irony": sum(1 for e in self.entries if e.irony),
            "positive": sum(1 for e in self.entries if e.polarity > 0),
            "negative": sum(1 for e in self.entries if e.polarity < 0),
            "neutral": sum(1 for e in self.entries if e.polarity == 0),
        }

    def __len__(self) -> int:
        return len(self.entries)


def load_default_lexicon(include_general: bool = True,
                         general_only: bool = False) -> Lexicon:
    """便捷函数：加载全部内置词库并返回。

    ``include_general=False`` 会得到一份仅含黑话的轻量词典（快，但残缺），
    默认加载完整词典，详见 :meth:`Lexicon.load_default`。
    ``general_only=True`` 只保留通用词表，滤掉领域黑话——用于验证
    「通用分析器」在去掉领域补丁后的真实能力。
    """
    lex = Lexicon()
    lex.load_default(include_general=include_general, general_only=general_only)
    return lex
