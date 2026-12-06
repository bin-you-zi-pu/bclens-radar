"""无监督新词发现：凝固度（PMI）+ 左右邻接熵（自由度）。

背景
----
二游社区的黑话迭代极快——「数值膨胀」「退环境」「米娇妻」「暗区」这些词在
内置词典里往往还没有，等到人工补录时舆论风口早就过去了。本模块不依赖任何
分词器与词表，直接从未标注语料里把「已经成词、但词典未收录」的字符串挖出来，
供上层回填词典 / 分词器 / 情绪引擎。

两个判据
--------
一个字符串要算「词」，必须同时满足两条：

1. **内部结合紧密（凝固度 cohesion）**

   用点间互信息衡量。对候选 ``w`` 穷举它的每一种二分割 ``w = left + right``，
   算 ``PMI = log2( p(w) / (p(left) * p(right)) )``，然后 **取所有切分点里的
   最小值**。取 min 而不是平均值，是因为「只要有一个切分点是松的，这个串就
   不是词」：「数值膨胀」在「数 | 值膨胀」「数值 | 膨胀」两个切分点上都远高于
   随机共现，而「胀太严」这类跨词边界的串总有一个切分点的 PMI 很低。

2. **外部出现自由（自由度 freedom）**

   统计候选每次出现时左邻字符与右邻字符的分布，各自求信息熵
   ``H = -Σ p(x) * log2 p(x)``，取左右熵的较小值。熵越大说明它能在越多不同
   语境里出现，越像一个能独立使用的词；熵接近 0 说明它只是某个固定长串的
   零件（「值膨胀」永远跟在「数」后面，左熵为 0）。

   句首 / 句尾单列成一个「边界」符号计入分布：能起句本身就是一种自由度
   （「暗区」总是出现在句首，这在语言里并不构成约束）。但如果某一侧**除了
   边界以外一个样本都没有**，说明这一侧完全没有语境信息，此时沿用另一侧的
   熵，避免把一个只能起句的词误判成「不自由」。

性能策略
--------
面向 5~10 万条短文本（每条 10~60 字）设计，只依赖 :mod:`collections` /
:mod:`math` / :mod:`re` / :mod:`operator`：

* 语料先清洗、切成「连续中文片段」，再把所有片段拼成**一条大字符串**，用
  ``"\\x00"`` 作分段符。跨段的 n 元组必然带上分段符，天然不成立，无需特判。
* unigram / bigram 在 C 层一次性统计：``Counter(map(operator.add, blob, blob[1:]))``。
  3~6 元组按 **Apriori 剪枝**逐层生长——一个 n 元组若自身高频，它的两个相邻
  (n-1) 元子串、以及它的首二字 bigram 必然也高频；不满足就直接跳过计数。
  这样内存里只留高频串，不会把上百万个低配 n-gram 全塞进内存。
* 左右邻接熵需要候选的每一次出现位置。做法是把「候选首二字 → 候选列表」做成
  索引，对语料只扫一遍，命中的位置才用 ``str.startswith`` 逐个核对，
  避免「每个候选都重新扫一遍语料」那种 O(候选数 × 语料长度) 的做法。
* 重复文本（评论区复读机很常见）按权重累计，展开时只复制字符串引用。

典型用法
--------
::

    from bclens.analysis.newword import mine_new_words

    words = mine_new_words(comments, known=lexicon_terms, top_k=50)
    for c in words:
        print(c.word, c.freq, round(c.cohesion, 2), round(c.score, 2))
"""

from __future__ import annotations

import collections
import contextlib
import dataclasses
import gc
import math
import operator
import re
from typing import Any, Dict, Iterable, Iterator, List, Optional, Set, Tuple

# 复用 nlp.normalize（繁简转换、全角半角、表情/URL 剥离）能明显提升语料质量，
# 但它只是**软依赖**：缺失或抛错时回退到本模块内置的轻量正则，功能不受影响。
try:  # pragma: no cover - 取决于包是否完整
    from ..nlp.normalize import normalize as _shared_normalize
except Exception:  # pragma: no cover
    _shared_normalize = None


# --------------------------------------------------------------------------
# 常量
# --------------------------------------------------------------------------
#: 片段分隔符。语料里不可能出现（清洗后只保留中文/白名单字符），可安全当边界用。
_BOUNDARY = "\x00"
#: 同一份文本内多个片段之间的分隔符（用于「文档指纹」去重统计）。
_SEG_SEP = "\x01"
#: 前缀树里的终止标记（不会与任何真实字符冲突）。
_TRIE_END = "\x02"

#: 凝固度下界。仅用于「分母为 0 / 无法计算」时兜底，避免 -inf 或除零。
COHESION_FLOOR = -20.0

#: 需要先剔除的噪声：URL、@提及、[表情]。
_URL_RE = re.compile(r"(?:https?://|www\.)\S+|b23\.tv/[0-9A-Za-z]+")
_AT_RE = re.compile(r"@[\w\-\u4e00-\u9fff]{1,24}")
_EMOTE_RE = re.compile(r"\[[^\[\]]{1,14}\]")

#: 允许额外参与构词的 ASCII 字符（数字 + 字母）。默认不启用，见 ``extra_chars``。
ASCII_ALNUM = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"

#: 默认停用词：通用功能词与空壳名词。
#: 只收「在任何领域都不构成新词」的东西，避免误杀带情绪的社区词。
DEFAULT_STOPWORDS: Set[str] = set("""
这个 那个 这些 那些 这样 那样 这种 那种 什么 怎么 为什么 哪里 哪儿 这里 那儿
因为 所以 但是 可是 不过 虽然 如果 然后 而且 并且 或者 还是 就是 不是 只是
总是 也是 都是 要是 可以 应该 必须 需要 觉得 认为 知道 明白 感觉 希望 可能
也许 大概 已经 曾经 正在 将要 刚刚 时候 地方 东西 事情 问题 情况 方面 方式
样子 意思 想法 我们 你们 他们 她们 它们 自己 别人 大家 一个 一样 一直 一起
一定 一般 一边 一次 一点 一下 一些 有点 有的 没有 真的 确实 实在 的确 简直
完全 根本 到底 究竟 居然 竟然 果然 当然 显然 其实 反正 毕竟 总之 甚至 以及
以为 以后 以前 之后 之前 以上 以下 其中 另外 此外 同时 于是 接着 天天 每天
今天 明天 昨天 现在 从来 开始 结束
""".split())

#: 纯功能字集合：候选若**全部**由这些字组成（「的就是」「一个」），直接丢弃。
#: 只放虚词性的字，不放「好 / 人 / 说」这类有实义的字，避免误杀「不好」。
_FUNCTION_CHARS: Set[str] = set(
    "的了是在有和就不也上到要你会着这那他她它们把被让给跟从对与及而其之乎者"
    "个中为所吧吗呢啊呀哦嗯嘛啦哟哈呵"
)


def _has_word_char(word: str) -> bool:
    """候选里至少得有一个汉字或字母。

    启用 ``extra_chars`` 后字符白名单里会有符号，这条能挡掉「➗➗」这类纯符号串；
    同时不误杀「cp」「yyds」这种纯拉丁的新词。
    """
    for ch in word:
        if ch.isalpha():        # 汉字与拉丁字母都是 alpha，纯数字由 isdigit 单独拦
            return True
    return False


@contextlib.contextmanager
def _suspend_gc() -> Iterator[None]:
    """清洗 / 统计期间临时关闭分代 GC。

    这两个阶段会创建上百万个朝生暮死的容器对象（n 元组频次字典、前缀树节点、
    邻接分布小字典）。开着 GC 时这些分配会不断触发「扫描整个堆」的分代回收，
    而堆上同时躺着十几万个**要长期保留**的高频 n 元组——实测能让 5 万条语料的
    构建慢一倍以上。

    退出时先手动回收一次年轻代：把这段时间产生的临时垃圾清干净、让存活对象
    晋升，这样恢复 GC 之后不会立刻又触发一次针对海量新对象的全堆扫描。
    """
    enabled = gc.isenabled()
    if enabled:
        gc.disable()
    try:
        yield
    finally:
        if enabled:
            gc.collect(0)
            gc.enable()


def _entropy(dist: Dict[str, int]) -> float:
    """计算邻接字符分布的香农熵（单位 bit）。

    ``H = -Σ p(x) * log2 p(x)``。分布里的每个键都是「一种不同的邻接字符」，
    键越多、越均匀，熵越大，说明该候选的外部语境越自由。
    """
    total = 0
    for count in dist.values():
        total += count
    if total <= 0:
        return 0.0
    entropy = 0.0
    for count in dist.values():
        p = count / total
        entropy -= p * math.log2(p)
    return entropy


# --------------------------------------------------------------------------
# 数据结构
# --------------------------------------------------------------------------
@dataclasses.dataclass
class Candidate:
    """一个候选新词及其全部判据。

    Attributes
    ----------
    word:
        候选词面。
    freq:
        在语料中的出现次数。
    cohesion:
        凝固度：所有切分点里的**最小** PMI（bit）。越大说明内部结合越紧。
    left_entropy / right_entropy:
        左 / 右邻接熵（bit）。句首 / 句尾作为一种「边界语境」计入分布；
        若某一侧只有边界样本（该词总在句首或总在句尾），则该侧沿用另一侧的熵。
        见 :func:`_entropy` 与 :meth:`NewWordMiner._rank`。
    score:
        综合得分，默认 ``max(cohesion, 0) * min(left_entropy, right_entropy)``。
        两个指标量纲一致（都是 bit），相乘表示「既紧密结合、又能自由出现」，
        任一指标差都会显著拉低得分，正好符合「成词」的双重条件。
    """

    word: str
    freq: int
    cohesion: float      # 凝固度（取最小 PMI）
    left_entropy: float  # 左邻接熵
    right_entropy: float # 右邻接熵
    score: float         # 综合得分，用于排序

    @property
    def freedom(self) -> float:
        """自由度：左右邻接熵的较小值。"""
        return min(self.left_entropy, self.right_entropy)

    @property
    def length(self) -> int:
        return len(self.word)

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)


# --------------------------------------------------------------------------
# 新词发现
# --------------------------------------------------------------------------
class NewWordMiner:
    """凝固度 + 左右邻接熵的无监督新词发现器。

    Parameters
    ----------
    min_freq:
        最低频次。低于它的串不进候选。**这是最有效的降噪旋钮**：
        语料越大越应该调高（5 万条短文本建议 8~15）。
    min_cohesion:
        最低凝固度（bit）。1.2 约等于「共现概率是随机组合的 2.3 倍」，
        是社区新词的经验下界；想要更激进可降到 0.8，想更干净提到 2.0。
    min_entropy:
        最低自由度（bit）。0.8 bit 意味着左右两侧至少得有两种以上语境
        （或一侧自由、另一侧是句首/句尾这种无约束位置）。
    min_len / max_len:
        候选词长范围，默认 2~6。单字不参与（新词发现里的单字候选几乎全是噪声）。
    stopwords:
        额外停用词，会与内置表**合并**（与 :mod:`bclens.nlp.tokenizer` 的语义一致）。
    extra_chars:
        额外允许参与构词的字符（keyword-only）。默认 ``""``，即只统计连续汉字。
        想挖「cp➗」这类含符号/拉丁字母的词，可传 ``extra_chars="cp➗"``，
        或直接传 :data:`ASCII_ALNUM` 放开全部英文数字（n-gram 数量会明显变多）。
        指定它会跳过 ``nlp.normalize``——normalize 会把 ``➗`` 当成 emoji 抹掉。
    """

    def __init__(
        self,
        min_freq: int = 5,
        min_cohesion: float = 1.2,
        min_entropy: float = 0.8,
        min_len: int = 2,
        max_len: int = 6,
        stopwords: Optional[Set[str]] = None,
        *,
        extra_chars: str = "",
    ) -> None:
        self.min_freq = max(1, int(min_freq))
        self.min_cohesion = float(min_cohesion)
        self.min_entropy = float(min_entropy)
        # 单字候选在无监督新词发现里基本都是噪声，这里强制下限为 2。
        self.min_len = max(2, int(min_len))
        self.max_len = max(self.min_len, int(max_len))

        self.stopwords: Set[str] = set(DEFAULT_STOPWORDS)
        if stopwords:
            self.stopwords.update(
                str(w).strip() for w in stopwords if str(w).strip()
            )

        self.extra_chars = extra_chars or ""
        # 允许字符 = 连续汉字（+ 可选白名单）。其余字符（标点、拉丁字母、emoji）
        # 都当作「切分点」，这样 n 元组永远不会跨越标点，符合「词不出现在标点两侧」。
        allowed = "\\u4e00-\\u9fff" + (re.escape(self.extra_chars) if self.extra_chars else "")
        self._run_re = re.compile(f"[{allowed}]+")

        # 语料（按「文档指纹 → 出现次数」压缩存放，复读机文本只存一份）
        self._seg_keys: collections.Counter = collections.Counter()
        self._documents = 0

        # 统计结果（惰性构建）
        self._counts: Dict[int, Dict[str, int]] = {}
        self._unigrams: Dict[str, int] = {}
        self._total = 0
        self._candidates: Optional[List[Candidate]] = None
        self._dirty = True

    # ------------------------------------------------------------------
    # 喂语料
    # ------------------------------------------------------------------
    def fit(self, texts: Iterable[str]) -> "NewWordMiner":
        """喂入语料，完成统计。可多次调用累加。

        这里只做「清洗 + 切片段 + 去重计数」，重活（n-gram 统计）留到首次
        :meth:`mine` 时惰性完成：这样连续多次 ``fit`` 不会重复做无用功。

        Parameters
        ----------
        texts:
            文本可迭代对象（每条约 10~60 字）。非字符串元素会被 ``str()`` 兜底。
        """
        changed = False
        with _suspend_gc():
            for text in texts:
                if not isinstance(text, str):
                    if text is None:
                        continue
                    text = str(text)
                runs = self._extract_runs(text)
                if not runs:
                    continue
                self._seg_keys[_SEG_SEP.join(runs)] += 1
                self._documents += 1
                changed = True
        if changed:
            # 语料变了，之前的统计与候选全部作废
            self._dirty = True
            self._candidates = None
        return self

    def _extract_runs(self, text: str) -> List[str]:
        """清洗一条文本并抽出可参与统计的连续片段。

        顺序：规范化（软依赖）→ 剔除 URL / @提及 / [表情] → 抽连续片段。
        抽出「片段」而不是整句，是为了让 n 元组不跨标点：标点两侧的字在真实
        语言里从不构成一个词，若不切开，「了老」「了真」这种串会污染统计。

        注意：显式指定了 ``extra_chars`` 时跳过 ``nlp.normalize``——它会把
        ``➗`` 这类码位当成 emoji 抹掉，而用户恰恰是想保留这些字符。
        """
        if _shared_normalize is not None and not self.extra_chars:
            try:
                text = _shared_normalize(text).text or ""
            except Exception:  # pragma: no cover - 规范化失败不该中断挖掘
                pass
        # 内置兜底：即使没有 nlp.normalize，也要把这三类噪声拿掉
        text = _URL_RE.sub(" ", text)
        text = _AT_RE.sub(" ", text)
        text = _EMOTE_RE.sub(" ", text)
        return self._run_re.findall(text)

    # ------------------------------------------------------------------
    # 统计（惰性）
    # ------------------------------------------------------------------
    def _ensure_built(self) -> None:
        if self._dirty or self._candidates is None:
            self._build()

    def _build(self) -> None:
        """完成「拼语料 → 逐层数 n-gram → 打分排序」的全过程。

        统计阶段会创建上百万个临时对象（n 元组字符串、前缀树节点、分布小字典），
        它们绝大多数朝生暮死，却会把分代 GC 拖成主要瓶颈——细节见 :func:`_suspend_gc`。
        """
        with _suspend_gc():
            self._build_inner()

    def _build_inner(self) -> None:
        self._counts = {}
        self._unigrams = {}
        self._total = 0
        self._candidates = []

        if not self._seg_keys:
            self._dirty = False
            return

        # 把所有片段拼成一条大字符串：跨片段的 n 元组一定含 ``_BOUNDARY``，
        # 于是「片段边界」不需要任何特判就能生效。
        parts: List[str] = []
        for key, weight in self._seg_keys.items():
            piece = _BOUNDARY.join(key.split(_SEG_SEP))
            if weight > 1:
                # 重复文本按权重展开；``[piece] * weight`` 只复制引用，开销可忽略
                piece = _BOUNDARY.join([piece] * weight)
            parts.append(piece)
        blob = _BOUNDARY.join(parts)
        del parts
        blob_len = len(blob)
        # 有效字符数 = 总长度 − 分段符个数。作为所有概率的统一分母。
        self._total = blob_len - blob.count(_BOUNDARY)
        if self._total <= 0:
            self._dirty = False
            return

        # 单字计数：凝固度的切分点会用到（如「数值|膨胀」的左右部分长度为 2，
        # 但「数|值膨胀」的左部分长度为 1）。单字不可能是候选，只作分母。
        self._unigrams = dict(collections.Counter(blob.replace(_BOUNDARY, "")))

        self._counts = self._count_ngrams(blob, blob_len)
        self._candidates = self._rank(blob)
        self._dirty = False

    def _count_ngrams(self, blob: str, blob_len: int) -> Dict[int, Dict[str, int]]:
        """逐层统计 2~max_len 元组频次，只保留频次 ≥ ``min_freq`` 的串。

        Apriori 剪枝的依据：一个 n 元组若出现 ``f`` 次，那么它的任意子串出现
        次数都 ≥ ``f``。所以「频次 < min_freq 的串」不可能长成一个达标的长串，
        可以直接从候选池里剔除——既省内存又省时间，且**不会漏掉任何达标候选**。
        """
        counts: Dict[int, Dict[str, int]] = {}

        # bigram 用 C 层技巧一次算完：map(operator.add, s, s[1:]) 是逐位置相邻字符对，
        # Counter 内部在 C 层累加，比 Python 双层循环快一个数量级。
        bigrams: Dict[str, int] = {}
        for gram, freq in collections.Counter(
            map(operator.add, blob, blob[1:])
        ).items():
            if freq >= self.min_freq and _BOUNDARY not in gram:
                bigrams[gram] = freq
        counts[2] = bigrams

        alive_prev = bigrams
        for n in range(3, self.max_len + 1):
            current: Dict[str, int] = {}
            get = current.get
            limit = blob_len - n + 1
            for i in range(limit):
                # 三重剪枝，按「越可能失败越靠前」排序，绝大多数位置在第一步就退出
                head = blob[i:i + 2]
                if head not in bigrams:
                    continue
                if n > 3 and blob[i:i + n - 1] not in alive_prev:
                    continue
                if blob[i + 1:i + n] not in alive_prev:
                    continue
                gram = blob[i:i + n]
                current[gram] = get(gram, 0) + 1
            alive = {
                gram: freq for gram, freq in current.items()
                if freq >= self.min_freq
            }
            if not alive:
                # 上一层已经没有达标串，更长的更不可能有
                break
            counts[n] = alive
            alive_prev = alive
        return counts

    # ------------------------------------------------------------------
    # 打分
    # ------------------------------------------------------------------
    def _gram_count(self, gram: str) -> int:
        """查一个子串的频次（单字查 unigram 表，其余查对应长度的 n-gram 表）。"""
        if len(gram) == 1:
            return self._unigrams.get(gram, 0)
        return self._counts.get(len(gram), {}).get(gram, 0)

    def _cohesion(self, word: str, freq: int) -> float:
        """凝固度：所有切分点上 ``log2(p(w) / (p(left) * p(right)))`` 的最小值。

        所有概率共用同一个分母（有效字符总数），相当于给 PMI 加了一个与切分
        无关的常数偏移，不影响「不同切分点之间取最小」这一比较。
        """
        total = self._total
        p_word = freq / total
        best: Optional[float] = None
        for cut in range(1, len(word)):
            left, right = word[:cut], word[cut:]
            c_left = self._gram_count(left)
            c_right = self._gram_count(right)
            if c_left <= 0 or c_right <= 0:
                # 理论上不会发生（子串频次 ≥ 自身频次），兜底避免 log(0) / 除零
                return COHESION_FLOOR
            pmi = math.log2(p_word / ((c_left / total) * (c_right / total)))
            if best is None or pmi < best:
                best = pmi
        return COHESION_FLOOR if best is None else best

    def _rank(self, blob: str) -> List[Candidate]:
        """筛出候选、算左右邻接熵与综合得分，并按得分降序返回。"""
        pending: List[Tuple[str, int, float]] = []
        for length in range(self.min_len, self.max_len + 1):
            table = self._counts.get(length)
            if not table:
                continue
            for word, freq in table.items():
                if freq < self.min_freq:
                    continue
                if word in self.stopwords or word.isdigit():
                    continue
                if not _has_word_char(word):
                    continue
                if all(ch in _FUNCTION_CHARS for ch in word):
                    # 「的就是」「一个」这类纯功能字组合，不可能是新词
                    continue
                cohesion = self._cohesion(word, freq)
                if cohesion < self.min_cohesion:
                    continue
                pending.append((word, freq, cohesion))

        if not pending:
            return []

        left_dist, right_dist = self._collect_neighbours(blob, pending)

        candidates: List[Candidate] = []
        for word, freq, cohesion in pending:
            left = left_dist[word]
            right = right_dist[word]
            # 该侧是否存在「真实语境」样本（非句首/句尾）。只有边界样本的一侧
            # 说明它总在句首（或总在句尾），这一侧不构成约束。
            left_has_context = any(ch != _BOUNDARY for ch in left)
            right_has_context = any(ch != _BOUNDARY for ch in right)
            left_entropy = _entropy(left)
            right_entropy = _entropy(right)
            if not left_has_context and not right_has_context:
                # 整个语料里它总是独占一句：两侧都没有语境证据，判为 0，丢弃
                left_entropy = right_entropy = 0.0
            elif not left_has_context:
                left_entropy = right_entropy
            elif not right_has_context:
                right_entropy = left_entropy

            freedom = min(left_entropy, right_entropy)
            if freedom < self.min_entropy:
                continue
            score = max(cohesion, 0.0) * freedom
            candidates.append(
                Candidate(
                    word=word,
                    freq=freq,
                    cohesion=cohesion,
                    left_entropy=left_entropy,
                    right_entropy=right_entropy,
                    score=score,
                )
            )

        # 得分降序；同分时高频优先，再按词面稳定排序（保证多次运行结果一致）
        candidates.sort(key=lambda c: (-c.score, -c.freq, c.word))
        return candidates

    def _collect_neighbours(
        self, blob: str, pending: List[Tuple[str, int, float]]
    ) -> Tuple[Dict[str, Dict[str, int]], Dict[str, Dict[str, int]]]:
        """扫一遍语料，统计每个候选的左 / 右邻接字符分布。

        用 **前缀树（trie）**定位候选：把待统计的候选按字符挂进 trie，语料从头
        扫一遍，走多远就表示匹配到多长的候选，终止节点即命中。每个字符位置只需
        常数次（≤ ``max_len``）字典查找，整体是 O(语料长度 × max_len)。

        这比「先按首二字建索引、再对候选逐个 ``str.startswith``」快一个数量级：
        后者在候选密度高时会出现几千万次 startswith 调用。

        句首 / 句尾统一记成 ``_BOUNDARY`` 样本：它既是「另一种左邻语境」，
        又能在某一侧全是边界时被 :meth:`_rank` 识别为「该侧无约束」。
        """
        trie: Dict[str, Any] = {}
        for word, _freq, _cohesion in pending:
            node = trie
            for ch in word:
                nxt = node.get(ch)
                if nxt is None:
                    nxt = {}
                    node[ch] = nxt
                node = nxt
            node[_TRIE_END] = word

        left: Dict[str, Dict[str, int]] = {w: {} for w, _f, _c in pending}
        right: Dict[str, Dict[str, int]] = {w: {} for w, _f, _c in pending}

        blob_len = len(blob)
        descend = trie.get
        for i in range(blob_len):
            node = descend(blob[i])
            if node is None:            # 首字符就不是任何候选的开头，直接跳过
                continue
            j = i + 1                   # 当前已匹配的候选长度 == j - i
            while node is not None:
                word = node.get(_TRIE_END)
                if word is not None:
                    left_char = blob[i - 1] if i > 0 else _BOUNDARY
                    dist = left[word]
                    dist[left_char] = dist.get(left_char, 0) + 1

                    right_char = blob[j] if j < blob_len else _BOUNDARY
                    dist = right[word]
                    dist[right_char] = dist.get(right_char, 0) + 1
                if j >= blob_len:
                    break
                node = node.get(blob[j])
                j += 1
        return left, right

    # ------------------------------------------------------------------
    # 对外接口
    # ------------------------------------------------------------------
    def mine(self, top_k: int = 200) -> List[Candidate]:
        """返回按 ``score`` 降序的候选新词。

        Parameters
        ----------
        top_k:
            最多返回多少个；``<= 0`` 表示返回全部候选。
        """
        self._ensure_built()
        candidates = self._candidates or []
        if top_k is None or int(top_k) <= 0:
            return list(candidates)
        return list(candidates[: int(top_k)])

    def known_filter(self, known: Set[str]) -> List[Candidate]:
        """返回候选词中「不在已知词典里」的部分，用于发现真正的新词。

        注意：过滤的是**全部候选**（不受 :meth:`mine` 的 ``top_k`` 限制），
        需要截断请自行切片——否则「词典里已有的高频串」会白白占掉名额。
        """
        self._ensure_built()
        candidates = self._candidates or []
        if not known:
            return list(candidates)
        blocked = {str(w).strip() for w in known if str(w).strip()}
        return [c for c in candidates if c.word not in blocked]

    # ------------------------------------------------------------------
    # 辅助
    # ------------------------------------------------------------------
    def stats(self) -> Dict[str, Any]:
        """返回语料规模与各层 n-gram 数量，便于调参与排查。"""
        self._ensure_built()
        return {
            "documents": self._documents,
            "unique_documents": len(self._seg_keys),
            "chars": self._total,
            "grams": {n: len(t) for n, t in sorted(self._counts.items())},
            "candidates": len(self._candidates or []),
            "params": {
                "min_freq": self.min_freq,
                "min_cohesion": self.min_cohesion,
                "min_entropy": self.min_entropy,
                "len": [self.min_len, self.max_len],
            },
        }

    def __repr__(self) -> str:  # pragma: no cover - 仅用于调试
        return (
            f"<NewWordMiner docs={self._documents} chars={self._total} "
            f"min_freq={self.min_freq} min_cohesion={self.min_cohesion} "
            f"min_entropy={self.min_entropy}>"
        )


# --------------------------------------------------------------------------
# 便捷函数
# --------------------------------------------------------------------------
def mine_new_words(
    texts: Iterable[str],
    known: Optional[Set[str]] = None,
    top_k: int = 200,
    **kwargs: Any,
) -> List[Candidate]:
    """一步挖出新词：喂语料 → 挖候选 → 剔除已知词 → 取前 ``top_k``。

    Parameters
    ----------
    texts:
        语料。
    known:
        已知词典（词面集合）。给了就只返回词典里没有的词，并且**先过滤再截断**，
        保证返回的确实是 ``top_k`` 个新词。可以用 :func:`known_terms_of`
        从 :class:`bclens.nlp.lexicon.Lexicon` 之类的对象里取。
    top_k:
        最多返回多少个候选。
    **kwargs:
        透传给 :class:`NewWordMiner` 的参数（``min_freq`` / ``min_entropy`` 等）。
    """
    miner = NewWordMiner(**kwargs)
    miner.fit(texts)
    if known:
        return miner.known_filter(known)[: max(0, int(top_k))]
    return miner.mine(top_k=top_k)


def known_terms_of(source: Any) -> Set[str]:
    """从词典对象里提取全部已知词面（鸭子类型，不引入对 lexicon 的硬依赖）。

    支持 :class:`bclens.nlp.lexicon.Lexicon`（含 ``entries``，每项有 ``forms``），
    也支持直接传一个词面集合 / 列表。
    """
    if isinstance(source, (set, frozenset, list, tuple)):
        return {str(w).strip() for w in source if str(w).strip()}

    out: Set[str] = set()
    for entry in getattr(source, "entries", None) or ():
        forms = getattr(entry, "forms", None)
        if forms:
            out.update(str(f).strip() for f in forms if str(f).strip())
            continue
        term = str(getattr(entry, "term", "") or "").strip()
        if term:
            out.add(term)
    return out


__all__ = [
    "Candidate",
    "NewWordMiner",
    "mine_new_words",
    "known_terms_of",
    "DEFAULT_STOPWORDS",
    "ASCII_ALNUM",
    "COHESION_FLOOR",
]
