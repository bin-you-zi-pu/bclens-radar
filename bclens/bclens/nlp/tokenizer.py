"""中文分词器：零依赖的双向最大匹配 + 可选的 jieba 增强。

为什么不用 jieba 作为硬依赖
--------------------------
1. 本组件的目标之一是「装上就能跑」，不希望为了分词引入编译依赖；
2. **二游社区的黑话与专名，通用分词器本来就切不对**（「米孝子」「数值膨胀」
   「退环境」「粥批」在 jieba 默认词典里都不存在），必须靠自定义词典，
   所以主路径是「自定义词典 + 最大匹配」，jieba 只作为可选增强。

未登录词的处理
--------------
词典没覆盖的连续中文片段，会被切成二元组（bigram）而不是逐字切分——
因为评论区的未登录词大多是双字新词/新梗。更准确的新词识别由
:mod:`bclens.analysis.newword` 在全语料上做（凝固度 + 左右邻接熵），
那边挖出来的词可以回填给分词器。
"""

from __future__ import annotations

import json
import pathlib
import re
from typing import Dict, Iterable, List, Optional, Sequence, Set

from .. import config

# --------------------------------------------------------------------------
# 正则
# --------------------------------------------------------------------------
_TOKEN_RE = re.compile(
    r"[\u4e00-\u9fff]+"                    # 连续中文
    r"|[A-Za-z][A-Za-z0-9_'\-]*(?:\.[A-Za-z0-9]+)*"  # 英文/型号（AK-12、UMP45）
    r"|\d+(?:\.\d+)?%?"                    # 数字/百分比
)

# --------------------------------------------------------------------------
# 内置停用词（评论场景）
# --------------------------------------------------------------------------
DEFAULT_STOPWORDS: Set[str] = set("""
的 了 是 在 我 有 和 就 不 人 都 一 一个 上 也 很 到 说 要 去 你 会 着 没有 看 好
自己 这 那 他 她 它 们 这个 那个 这些 那些 这样 那样 什么 怎么 为什么 哪 哪里
但 但是 可是 不过 然而 而且 并且 或者 还是 如果 虽然 因为 所以 于是 然后 接着
吧 吗 呢 啊 呀 哇 哦 噢 嗯 唉 诶 哈 呵 嘿 哎 咯 啦 嘞 嘛 喔 唷 哟 喽 呗 罢了
把 被 让 给 跟 向 从 对 对于 关于 至 于 与 及 以 及 而 则 即 乃 其 之 乎 者
可以 应该 必须 需要 想要 觉得 认为 知道 明白 感觉 希望 可能 也许 大概 应该
真的 确实 实在 的确 简直 完全 根本 到底 究竟 居然 竟然 果然 当然 显然
已经 曾经 正在 将要 刚刚 才 又 再 还 更 最 太 挺 蛮 稍微 有点 一点 一些
时候 地方 东西 事情 问题 情况 方面 方式 样子 意思 感觉 想法
就是 不是 只是 还是 总是 也是 都是 要是 或是 若是 便是 说是 算是
没 没有 别 甭 勿 莫 未 无 非
一二三 各 每 某 另 其他 其它 任何 所有 全部 整个 部分
这里 那里 哪儿 这儿 那儿
之后 之前 以后 以前 以上 以下 之中 之内 之外
然后 另外 此外 同时 此外 反之 相反
一个 一样 一直 一起 一定 一般 一边 一次 一点 一下
不太 不是 不能 不会 不用 不要 不想 不会 不错 不好
回复 楼主 层主 吧友 帖子 贴子 楼主说的 楼下 楼上
""".split())

# 停用单字：未登录片段按 bigram 切分时会大量产生「的人」「来的」「我也」
# 这类由功能字拼出来的组合，它们是词云里最主要的噪音来源，必须过滤。
_STOP_CHARS: Set[str] = {w for w in DEFAULT_STOPWORDS if len(w) == 1}

# 单字里明显有信息量、不该被当作停用词过滤掉的
_MEANINGFUL_SINGLE = set("""
好 差 烂 强 弱 香 坑 贵 穷 富 肝 氪 抽 歪 欧 非 神 坑 雷 毒 秀 稳 绝 妙 惨 爽
爱 恨 怒 哭 笑 赞 骂 吹 黑 洗 舔 宠 肝 摆 卷 寄 典 急 孝 乐 绷 麻 赢 串 草
""".split())


def _load_json_words(path: pathlib.Path) -> Set[str]:
    """从词典 JSON 中提取所有可入词典的词面。"""
    words: Set[str] = set()
    if not path.is_file():
        return words
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return words

    def take(value) -> None:
        if isinstance(value, str):
            text = value.strip()
            # 只收录纯中文/英文数字词，长度 2~10，避免把整句当词
            if 2 <= len(text) <= 10 and not re.search(r"[\s，。！？、；：]", text):
                words.add(text)
        elif isinstance(value, (list, tuple)):
            for item in value:
                take(item)
        elif isinstance(value, dict):
            for key in ("term", "name", "aliases", "variants", "games"):
                if key in value:
                    take(value[key])

    if isinstance(data, list):
        for item in data:
            take(item)
    elif isinstance(data, dict):
        for key in ("games", "companies", "characters", "community_terms",
                    "version_terms", "terms", "lexicon"):
            if key in data:
                take(data[key])
    return words


class Tokenizer:
    """双向最大匹配分词器。

    Parameters
    ----------
    extra_words:
        额外加入的词典词。
    stopwords:
        自定义停用词；会与内置表合并。
    use_jieba:
        ``None`` 表示自动（装了就用），``True``/``False`` 强制开关。
    """

    def __init__(
        self,
        extra_words: Optional[Iterable[str]] = None,
        stopwords: Optional[Iterable[str]] = None,
        use_jieba: Optional[bool] = None,
    ) -> None:
        self.words: Set[str] = set()
        self.stopwords: Set[str] = set(DEFAULT_STOPWORDS)
        if stopwords:
            self.stopwords.update(stopwords)
        self._max_len = 1
        self._cache: Dict[str, List[str]] = {}

        self._jieba = None
        if use_jieba is not False:
            try:
                import jieba  # type: ignore

                self._jieba = jieba
            except Exception:
                if use_jieba is True:
                    raise
        if extra_words:
            self.add_words(extra_words)

    # ------------------------------------------------------------------
    # 词典维护
    # ------------------------------------------------------------------
    def add_words(self, words: Iterable[str]) -> int:
        added = 0
        new_words: List[str] = []
        for w in words:
            if not w:
                continue
            w = str(w).strip()
            if len(w) < 2 or len(w) > 12:
                continue
            if w in self.words:
                continue
            self.words.add(w)
            new_words.append(w)
            self._max_len = max(self._max_len, len(w))
            added += 1
        if added:
            self._cache.clear()
            # 必须推**真正新增**的词。这里曾经写成 ``list(self.words)[-added:]``，
            # 而 self.words 是 set——切片取到的是随机词（实测加「测试词甲/乙/丙」，
            # 推给 jieba 的是「cos / 别阴阳 / Yato」），等于自定义词典从没生效。
            if self._jieba is not None:
                for w in new_words:
                    self._jieba.add_word(w)
        return added

    def load_builtin(self) -> Dict[str, int]:
        """加载组件内置的二游专名与黑话词典。"""
        stats: Dict[str, int] = {}
        candidates = [
            ("entities", config.DATA_DIR / "entities.json"),
            ("slang_negative", config.DATA_DIR / "slang_negative.json"),
            ("slang_positive", config.DATA_DIR / "slang_positive.json"),
            ("slang_neutral", config.DATA_DIR / "slang_neutral.json"),
        ]
        # 用户自定义目录优先，允许覆盖
        for folder in config.custom_dirs():
            for name in ("entities.json", "slang_negative.json",
                         "slang_positive.json", "slang_neutral.json"):
                candidates.append((f"custom:{name}", folder / name))

        for name, path in candidates:
            words = _load_json_words(path)
            if words:
                stats[name] = self.add_words(words)
        return stats

    def load_user_dict(self, path: str | pathlib.Path) -> int:
        """加载纯文本用户词典（一行一词，# 开头为注释）。"""
        p = pathlib.Path(path)
        if not p.is_file():
            return 0
        words = []
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            words.append(line.split()[0])
        return self.add_words(words)

    # ------------------------------------------------------------------
    # 匹配
    # ------------------------------------------------------------------
    def _fmm(self, seg: str) -> List[str]:
        """正向最大匹配。"""
        out: List[str] = []
        i, n = 0, len(seg)
        while i < n:
            matched = ""
            upper = min(self._max_len, n - i)
            for size in range(upper, 1, -1):
                candidate = seg[i:i + size]
                if candidate in self.words:
                    matched = candidate
                    break
            if matched:
                out.append(matched)
                i += len(matched)
            else:
                out.append(seg[i])
                i += 1
        return out

    def _bmm(self, seg: str) -> List[str]:
        """逆向最大匹配。"""
        out: List[str] = []
        i = len(seg)
        while i > 0:
            matched = ""
            lower = max(0, i - self._max_len)
            for start in range(lower, i - 1):
                candidate = seg[start:i]
                if candidate in self.words:
                    matched = candidate
                    break
            if matched:
                out.append(matched)
                i -= len(matched)
            else:
                out.append(seg[i - 1])
                i -= 1
        out.reverse()
        return out

    @staticmethod
    def _score(tokens: Sequence[str]) -> tuple:
        """分词结果打分：词数越少越好，其次单字越少越好。"""
        single = sum(1 for t in tokens if len(t) == 1)
        return (len(tokens), single)

    def _match(self, seg: str) -> List[str]:
        if len(seg) <= 1:
            return [seg] if seg else []
        if seg in self.words:
            return [seg]
        forward = self._fmm(seg)
        backward = self._bmm(seg)
        # 两者一致直接返回；否则取更优
        if forward == backward:
            return forward
        return forward if self._score(forward) <= self._score(backward) else backward

    def _merge_unknown(self, tokens: List[str]) -> List[str]:
        """把连续的单字（未登录片段）合并成 bigram，减少噪音。"""
        out: List[str] = []
        buffer: List[str] = []

        def flush() -> None:
            if not buffer:
                return
            # 长度为 1 的原样保留；否则按二元组切
            if len(buffer) == 1:
                out.append(buffer[0])
            else:
                for i in range(0, len(buffer) - 1, 2):
                    out.append(buffer[i] + buffer[i + 1])
                if len(buffer) % 2:
                    out.append(buffer[-1])
            buffer.clear()

        for token in tokens:
            if len(token) == 1 and token not in self.words:
                buffer.append(token)
            else:
                flush()
                out.append(token)
        flush()
        return out

    # ------------------------------------------------------------------
    # 对外接口
    # ------------------------------------------------------------------
    def cut(self, text: str, keep_stopwords: bool = False,
            min_len: int = 1, use_cache: bool = True) -> List[str]:
        """分词。

        Parameters
        ----------
        keep_stopwords:
            是否保留停用词（情绪判定需要保留，因为「不」「别」等否定词是关键信号）。
        min_len:
            过滤掉短于该长度的词；默认 1 表示不过滤。
        """
        if not text:
            return []
        cache_key = f"{keep_stopwords}|{min_len}|{text}"
        if use_cache and cache_key in self._cache:
            return list(self._cache[cache_key])

        pieces: List[str] = []
        for match in _TOKEN_RE.finditer(text):
            chunk = match.group(0)
            if "\u4e00" <= chunk[0] <= "\u9fff":
                if self._jieba is not None and chunk not in self.words:
                    pieces.extend(self._jieba.lcut(chunk))
                else:
                    pieces.extend(self._merge_unknown(self._match(chunk)))
            else:
                pieces.append(chunk)

        if not keep_stopwords:
            pieces = [p for p in pieces if p not in self.stopwords]
            # 过滤由停用单字拼出的二元组（「的人」「来的」「我也」…）
            pieces = [p for p in pieces
                      if not (len(p) == 2
                              and (p[0] in _STOP_CHARS or p[1] in _STOP_CHARS))]
        if min_len > 1:
            pieces = [p for p in pieces
                      if len(p) >= min_len or (len(p) == 1 and p in _MEANINGFUL_SINGLE)]
        else:
            pieces = [p for p in pieces
                      if not (len(p) == 1 and p in self.stopwords
                              and p not in _MEANINGFUL_SINGLE)]

        pieces = [p.strip() for p in pieces if p and p.strip()]
        if use_cache:
            if len(self._cache) > 200000:
                self._cache.clear()
            self._cache[cache_key] = list(pieces)
        return pieces

    def cut_for_cloud(self, text: str, min_len: int = 2) -> List[str]:
        """为词云切词：过滤停用词与无意义单字，保留英文与数字词。"""
        return self.cut(text, keep_stopwords=False, min_len=min_len)

    def cut_batch(self, texts: Iterable[str], **kwargs) -> List[List[str]]:
        return [self.cut(t, **kwargs) for t in texts]

    @property
    def backend(self) -> str:
        return "jieba" if self._jieba is not None else "builtin-bmm"

    def __len__(self) -> int:
        return len(self.words)


def build_default_tokenizer(use_jieba: Optional[bool] = None) -> Tokenizer:
    """构造一个已加载全部内置词典的分词器。"""
    tk = Tokenizer(use_jieba=use_jieba)
    tk.load_builtin()
    for folder in config.custom_dirs():
        tk.load_user_dict(folder / "userdict.txt")
    return tk
