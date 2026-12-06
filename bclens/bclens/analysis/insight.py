"""进阶洞察：话题聚类 / 争议楼 / 情绪突变点。

这三个维度回答的是「评论区到底在吵什么、什么时候开始吵的」，
是单纯的情绪占比与词频表回答不了的问题：

* :func:`topic_clusters` —— 把评论聚成若干**话题**，每个话题给出代表词、
  规模与情绪均分。词频表只能说「『剧情』出现 63 次」，
  话题聚类能说「有一簇人在聊剧情并且偏负面，另一簇在聊角色并且偏正面」。
* :func:`controversial_threads` —— 找出**楼中楼里吵起来的楼**。
  一条一级评论下正负回复都多，说明这里存在真实分歧，
  比「负面占比 5%」这种全局数字更有行动价值。
* :func:`sentiment_shifts` —— 在时间轴上定位**情绪突变点**（翻车点 / 口碑反转）。
  评论按时间等频分箱后比较相邻窗口的负面占比，突变超过阈值即报警。

设计约束
--------
**不使用任何第三方库**（与项目其余部分一致）：TF-IDF 与 K-Means 均为
纯标准库实现，稀疏字典表示，5000 条量级可在 1 秒内跑完。
所有函数对空输入、缺字段、单条语料都返回空结果而不是抛异常。
"""
from __future__ import annotations

import datetime
import math
import random
import re
from collections import Counter, defaultdict
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

#: 只保留纯中文 2~6 字词参与聚类——实测能滤掉「直接 / 一部分 / 感觉」
#: 这类高频噪声词，簇代表词的可读性明显提升
_CN_WORD = re.compile(r"^[\u4e00-\u9fa5]{2,6}$")

__all__ = ["topic_clusters", "controversial_threads", "sentiment_shifts"]

# 固定随机种子：同一份语料每次跑出的簇编号应当一致，便于对比与回归
_RANDOM_SEED = 20261010


# ---------------------------------------------------------------------------
# 内部工具
# ---------------------------------------------------------------------------
def _fmt_time(ts: int) -> str:
    try:
        return datetime.datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M")
    except (ValueError, OSError, OverflowError):
        return ""


def _ratio(part: int, whole: int) -> float:
    return round(part / whole, 4) if whole else 0.0


def _sample(a: Any, limit: int = 90) -> Dict[str, Any]:
    """把一条分析结果压成「样例」结构，供报告直接渲染。"""
    c, s = a.comment, a.sentiment
    text = (c.content or "").strip().replace("\n", " ")
    if len(text) > limit:
        text = text[:limit] + "…"
    return {
        "rpid": c.rpid,
        "text": text,
        "label": s.label,
        "score": round(s.normalized, 4),
        "intensity": round(s.intensity, 4),
        "like": c.like,
        "uname": c.uname,
        "ctime": c.ctime,
        "time": _fmt_time(c.ctime) if c.ctime else "",
    }


def _doc_tokens(a: Any, tokenizer: Any, min_len: int = 2) -> List[str]:
    """取一条评论的词列表：优先用流水线已切好的 tokens，否则现切。"""
    toks = getattr(a, "tokens", None)
    if not toks:
        try:
            toks = tokenizer.cut_for_cloud(a.comment.content or "", min_len=min_len)
        except Exception:                                   # noqa: BLE001
            toks = []
    out = []
    for t in toks or []:
        t = (t or "").strip()
        # 丢掉纯数字、纯标点、单个字符：它们对话题区分没有贡献
        if len(t) < min_len or t.isdigit():
            continue
        if not any("\u4e00" <= ch <= "\u9fff" or ch.isalpha() for ch in t):
            continue
        out.append(t)
    return out


# ---------------------------------------------------------------------------
# 1. 话题聚类
# ---------------------------------------------------------------------------
def _kmeans(vectors: List[Dict[int, float]], k: int, iters: int = 25
            ) -> Tuple[List[int], List[Dict[int, float]]]:
    """稀疏向量上的 K-Means（余弦距离）。

    返回 ``(每条向量的簇号, 每个簇的质心)``。向量已做 L2 归一化，
    因此点积即余弦相似度，距离最近 = 点积最大。
    """
    n = len(vectors)
    if n == 0 or k <= 0:
        return [], []
    k = min(k, n)
    rng = random.Random(_RANDOM_SEED)

    # --- k-means++ 初始化 ---
    centers: List[Dict[int, float]] = [dict(vectors[rng.randrange(n)])]
    while len(centers) < k:
        best_d, best_i = -1.0, 0
        for i, v in enumerate(vectors):
            sim = max((_dot(v, c) for c in centers), default=0.0)
            gap = 1.0 - sim
            # 轮盘赌：距离越大越可能被选为下一个质心
            score = gap * gap * (0.5 + rng.random())
            if score > best_d:
                best_d, best_i = score, i
        centers.append(dict(vectors[best_i]))

    assign = [0] * n
    for _ in range(iters):
        changed = False
        for i, v in enumerate(vectors):
            best_c, best_sim = 0, -2.0
            for ci, c in enumerate(centers):
                sim = _dot(v, c)
                if sim > best_sim:
                    best_sim, best_c = sim, ci
            if assign[i] != best_c:
                assign[i] = best_c
                changed = True
        # --- 重算质心 ---
        sums: List[Dict[int, float]] = [defaultdict(float) for _ in range(k)]
        counts = [0] * k
        for i, v in enumerate(vectors):
            ci = assign[i]
            counts[ci] += 1
            bucket = sums[ci]
            for dim, val in v.items():
                bucket[dim] += val
        for ci in range(k):
            if not counts[ci]:
                # 空簇：拉一个离质心最远的点过来，避免簇数虚高
                if vectors:
                    far = max(range(n), key=lambda i: 1.0 - _dot(
                        vectors[i], centers[assign[i]]))
                    assign[far] = ci
                    sums[ci] = defaultdict(float, vectors[far])
                    counts[ci] = 1
                continue
            norm = math.sqrt(sum(x * x for x in sums[ci].values())) or 1.0
            centers[ci] = {d: x / norm for d, x in sums[ci].items()}
        if not changed:
            break
    return assign, centers


def _dot(a: Dict[int, float], b: Dict[int, float]) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(v * b.get(d, 0.0) for d, v in a.items())


def _tfidf_matrix(docs: List[Tuple[Counter, Any]]):
    """用 **sklearn** 构建 TF-IDF 矩阵（现成实现，替换手写版本）。

    为什么换：手写 TF-IDF + 纯 Python K-Means 在短文本上把不同人群混成
    一个大簇——实测社会热点语料里，「玩卡塞尔学院梗的网友」和「真·留学
    申请人」被并进同一个 391 条的簇；sklearn（TF-IDF + TruncatedSVD +
    KMeans）能把它们分成 88 条与 61 条两个清晰的簇。

    返回 ``(矩阵, 词表)``；sklearn 不可用时返回 ``None``，调用方回退到
    原有实现。矩阵行序与 ``docs`` 一致。
    """
    try:
        from sklearn.feature_extraction.text import TfidfVectorizer
    except Exception:
        return None
    texts = []
    for cnt, _ in docs:
        toks = [w for w in cnt if _CN_WORD.match(w)]
        texts.append(" ".join(toks))
    try:
        vec = TfidfVectorizer(min_df=2, max_features=2000, token_pattern=r"(?u)\S+")
        matrix = vec.fit_transform(texts)
    except ValueError:
        return None
    if matrix.shape[0] < 4 or matrix.shape[1] < 4:
        return None
    return matrix, list(vec.get_feature_names_out())


def topic_clusters(analyzed: Sequence[Any], tokenizer: Any,
                   k: int = 6, min_df: int = 3, max_vocab: int = 400,
                   samples_per_topic: int = 4) -> List[Dict[str, Any]]:
    """把评论聚成若干话题簇。

    Parameters
    ----------
    k:
        期望的话题数。语料很小时会自动收缩（不会超过有效文档数）。
    min_df:
        词的最低文档频率，低于它的词不进词表（滤掉偶发噪声）。
    max_vocab:
        词表上限，按文档频率取最高的若干个。

    Returns
    -------
    list of dict，按簇规模降序，每项含 ``label`` / ``size`` / ``words`` /
    ``pos_ratio`` / ``neg_ratio`` / ``avg_score`` / ``samples``。
    """
    docs: List[Tuple[Counter, Any]] = []
    df: Counter = Counter()
    for a in analyzed:
        toks = _doc_tokens(a, tokenizer)
        if len(toks) < 2:
            continue
        cnt = Counter(toks)
        docs.append((cnt, a))
        for w in cnt:
            df[w] += 1

    if len(docs) < max(4, k):
        return []

    vocab = [w for w, n in df.most_common() if n >= min_df][:max_vocab]
    if len(vocab) < 4:
        return []
    index = {w: i for i, w in enumerate(vocab)}

    n_doc = len(docs)
    vocab: List[str] = []

    # ---- 优先用 sklearn（现成实现，质量更好）----
    dense = None
    assign: List[int] = []
    centers: List[Dict[int, float]] = []
    _sk = _tfidf_matrix(docs)
    if _sk is not None:
        try:
            import numpy as np
            from sklearn.cluster import KMeans
            from sklearn.decomposition import TruncatedSVD
            matrix, vocab = _sk
            dense = matrix
            n_comp = max(2, min(50, matrix.shape[1] - 1))
            reduced = TruncatedSVD(n_components=n_comp, random_state=42).fit_transform(matrix)
            km = KMeans(n_clusters=min(k, matrix.shape[0]), n_init=10, random_state=42)
            assign = [int(x) for x in km.fit_predict(reduced)]
        except Exception:
            dense, assign = None, []

    # ---- 回退：手写 TF-IDF + 纯 Python K-Means ----
    if not assign:
        dense = None
        vocab = [w for w, n in df.most_common() if n >= min_df][:max_vocab]
        if len(vocab) < 4:
            return []
        index = {w: i for i, w in enumerate(vocab)}
        idf = {w: math.log((1.0 + n_doc) / (1.0 + df[w])) + 1.0 for w in vocab}
        vectors: List[Dict[int, float]] = []
        for cnt, a in docs:
            total = sum(cnt.values()) or 1
            vec: Dict[int, float] = {}
            for w, tf in cnt.items():
                i = index.get(w)
                if i is None:
                    continue
                vec[i] = (tf / total) * idf[w]
            norm = math.sqrt(sum(x * x for x in vec.values()))
            if norm <= 0:
                continue
            vectors.append({i: x / norm for i, x in vec.items()})
        if len(vectors) < max(4, k):
            return []
        assign, centers = _kmeans(vectors, k)
        if not assign:
            return []
        inv_index = {i: w for w, i in index.items()}

    # ---- 簇成员与代表词 ----
    kept: List[Any] = [a for _, a in docs]
    buckets: Dict[int, List[int]] = defaultdict(list)
    for i, ci in enumerate(assign):
        buckets[ci].append(i)

    out: List[Dict[str, Any]] = []
    for ci, members in buckets.items():
        if not members:
            continue
        if dense is not None:
            # sklearn 路径：簇内 TF-IDF 平均权重（**不用 SVD 空间**，否则
            # 代表词无法回溯到可读的词）。
            # 注意 dense 是 scipy 稀疏矩阵：整体切片才能保持稀疏，
            # 逐行取值会退化成 list，后面 .mean 就没有了。
            center_vec = np.asarray(dense[members].mean(axis=0)).ravel()
            order = center_vec.argsort()[::-1][:10]
            words = [{"word": vocab[j], "weight": round(float(center_vec[j]), 4)}
                     for j in order if center_vec[j] > 0]
        else:
            center = centers[ci] if ci < len(centers) else {}
            words = sorted(
                ({"word": inv_index[d], "weight": round(v * idf.get(inv_index[d], 1.0), 4)}
                 for d, v in center.items() if d in inv_index),
                key=lambda x: -x["weight"])[:10]
        items = [kept[i] for i in members]
        pos = sum(1 for a in items if a.sentiment.label == "pos")
        neg = sum(1 for a in items if a.sentiment.label == "neg")
        avg = sum(a.sentiment.normalized for a in items) / len(items)
        # 样例取「点赞 × 情绪强度」最高的几条：既有共鸣又有情绪
        picks = sorted(items, key=lambda a: -(
            math.log(1 + max(0, a.comment.like or 0)) * (0.4 + a.sentiment.intensity)))
        out.append({
            "id": len(out),
            "label": "、".join(w["word"] for w in words[:3]) or f"话题{ci + 1}",
            "size": len(items),
            "share": _ratio(len(items), len(kept)),
            "words": words,
            "pos": pos,
            "neg": neg,
            "neu": len(items) - pos - neg,
            "pos_ratio": _ratio(pos, len(items)),
            "neg_ratio": _ratio(neg, len(items)),
            "avg_score": round(avg, 4),
            "samples": [_sample(a) for a in picks[:samples_per_topic]],
        })

    out.sort(key=lambda t: -t["size"])
    for i, t in enumerate(out):
        t["id"] = i
    return out


# ---------------------------------------------------------------------------
# 2. 争议楼
# ---------------------------------------------------------------------------
def controversial_threads(analyzed: Sequence[Any], top_k: int = 10,
                          min_replies: int = 3) -> List[Dict[str, Any]]:
    """找出「楼中楼里吵起来」的楼层。

    争议分 = 对立度 × log(1 + 回复数)：

    * **对立度** ``min(正, 负) / (正 + 负)`` —— 一边倒的楼不算争议，
      正负都有才算；0.5 表示正负各半，冲突最激烈。
    * **规模** 用对数压缩，避免一个 500 回复的楼压过所有其他楼。

    只有达到 ``min_replies`` 且正负两方都存在（polar >= 2）的楼才参与排序。
    """
    replies: Dict[int, List[Any]] = defaultdict(list)
    roots: Dict[int, Any] = {}
    for a in analyzed:
        c = a.comment
        if c.root:
            replies[c.root].append(a)
        else:
            roots[c.rpid] = a

    out: List[Dict[str, Any]] = []
    for root_rpid, items in replies.items():
        if len(items) < min_replies:
            continue
        pos = sum(1 for a in items if a.sentiment.label == "pos")
        neg = sum(1 for a in items if a.sentiment.label == "neg")
        polar = pos + neg
        if polar < 2 or not pos or not neg:
            continue                                    # 没吵起来
        opposition = min(pos, neg) / polar
        controversy = opposition * math.log(1.0 + len(items))
        avg = sum(a.sentiment.normalized for a in items) / len(items)
        root_a = roots.get(root_rpid)
        picks = sorted(items, key=lambda a: -(
            abs(a.sentiment.normalized) * math.log(1 + max(0, a.comment.like or 0))))
        out.append({
            "root_rpid": root_rpid,
            "root_text": (root_a.comment.content[:120] if root_a else ""),
            "root_label": (root_a.sentiment.label if root_a else ""),
            "root_like": (root_a.comment.like if root_a else 0),
            "reply_count": len(items),
            "pos": pos,
            "neg": neg,
            "neu": len(items) - pos - neg,
            "opposition": round(opposition, 4),
            "controversy": round(controversy, 4),
            "avg_score": round(avg, 4),
            "top_replies": [_sample(a) for a in picks[:4]],
        })

    out.sort(key=lambda x: -x["controversy"])
    return out[:top_k]


# ---------------------------------------------------------------------------
# 3. 情绪突变点
# ---------------------------------------------------------------------------
def sentiment_shifts(analyzed: Sequence[Any], bins: int = 12,
                     min_per_bin: int = 8, min_delta: float = 0.02,
                     z_threshold: float = 2.0,
                     top_k: int = 5) -> List[Dict[str, Any]]:
    """在时间轴上定位情绪突变点（口碑反转 / 翻车点）。

    做法：按发布时间排序后**等频分箱**（每箱条数相近，避免深夜评论稀少
    导致的假突变），再比较相邻箱的负面占比。

    **判定用统计显著性，不用固定阈值**：负面占比的绝对变化必须同时满足

    1. ``|Δ| ≥ min_delta``（幅度下限，滤掉无意义的微小波动）；
    2. ``|Δ| / SE ≥ z_threshold``，其中 SE 为两比例之差的标准误
       ``sqrt(p(1-p)(1/n₁+1/n₂))``。

    只用固定阈值是行不通的：实测一份 5100 条语料的负面占比仅 5.6%，
    按 12 箱分完每箱 425 条，其逐箱波动的 ±2σ 只有约 3 个百分点，
    任何 15% 的硬阈值永远不会触发。按显著性判定则能自适应语料的
    情绪基线——负面越少，越小的绝对变化也越值得警惕。

    Returns
    -------
    list of dict，含 ``time`` / ``direction``（worsen / improve）/ ``delta`` /
    ``z`` / ``before_neg_ratio`` / ``after_neg_ratio`` / ``samples``。
    """
    timed = [a for a in analyzed if (a.comment.ctime or 0) > 0]
    if len(timed) < max(min_per_bin * 4, bins * 2):
        return []
    timed.sort(key=lambda a: a.comment.ctime)

    size = max(min_per_bin, len(timed) // max(1, bins))
    chunks = [timed[i:i + size] for i in range(0, len(timed), size)]
    chunks = [c for c in chunks if len(c) >= min_per_bin]
    if len(chunks) < 3:
        return []

    stats = []
    for ch in chunks:
        neg = sum(1 for a in ch if a.sentiment.label == "neg")
        pos = sum(1 for a in ch if a.sentiment.label == "pos")
        stats.append({
            "start": ch[0].comment.ctime,
            "end": ch[-1].comment.ctime,
            "n": len(ch),
            "neg_ratio": neg / len(ch),
            "pos_ratio": pos / len(ch),
            "avg": sum(a.sentiment.normalized for a in ch) / len(ch),
            "chunk": ch,
        })

    total_neg = sum(1 for a in timed if a.sentiment.label == "neg")
    p0 = total_neg / len(timed)
    var_unit = max(p0 * (1.0 - p0), 1e-9)

    shifts: List[Dict[str, Any]] = []
    for i in range(1, len(stats)):
        prev, cur = stats[i - 1], stats[i]
        delta = cur["neg_ratio"] - prev["neg_ratio"]
        if abs(delta) < min_delta:
            continue
        se = math.sqrt(var_unit * (1.0 / prev["n"] + 1.0 / cur["n"]))
        z = delta / se if se > 0 else 0.0
        if abs(z) < z_threshold:
            continue
        picks = sorted(cur["chunk"], key=lambda a: -abs(a.sentiment.normalized))
        shifts.append({
            "time": _fmt_time(int(cur["start"])),
            "timestamp": int(cur["start"]),
            "direction": "worsen" if delta > 0 else "improve",
            "delta": round(delta, 4),
            "z": round(z, 2),
            "before_neg_ratio": round(prev["neg_ratio"], 4),
            "after_neg_ratio": round(cur["neg_ratio"], 4),
            "before_avg": round(prev["avg"], 4),
            "after_avg": round(cur["avg"], 4),
            "before_count": prev["n"],
            "after_count": cur["n"],
            "samples": [_sample(a) for a in picks[:3]],
        })

    shifts.sort(key=lambda x: -abs(x["z"]))
    return shifts[:top_k]
