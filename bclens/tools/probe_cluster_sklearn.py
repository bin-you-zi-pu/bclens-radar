# -*- coding: utf-8 -*-
"""话题聚类：手写 TF-IDF+KMeans  vs  sklearn 实现，同语料对比。

为什么做这个对比
----------------
`analysis/insight.py` 里的聚类是**手写的** TF-IDF + 纯 Python K-Means。
而 sklearn 已经装了（连同 scipy），属于零新增依赖就能换掉的现成资源。
用户反复要求「有现成库就用现成的」，所以先用数据比较，再决定换不换。

比较维度：
* 簇规模是否均衡（太偏说明聚类没意义）；
* 代表词是否可读；
* 耗时。
"""
from __future__ import annotations

import collections
import glob
import json
import pathlib
import re
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bclens.nlp.tokenizer import build_default_tokenizer  # noqa: E402

TOKEN_OK = re.compile(r"^[\u4e00-\u9fa5]{2,6}$")


def load_texts(p):
    rows = [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]
    return [(r.get("content") or "").strip() for r in rows if (r.get("content") or "").strip()]


def sklearn_cluster(texts, k=6):
    from sklearn.cluster import KMeans
    from sklearn.decomposition import TruncatedSVD
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.pipeline import make_pipeline

    tok = build_default_tokenizer()
    # 先分词再喂给 TF-IDF：中文不切词的话 n-gram 全是噪声
    docs = [" ".join(w for w in tok.cut_for_cloud(t) if TOKEN_OK.match(w))
            for t in texts]
    vec = TfidfVectorizer(max_features=2000, min_df=2)
    X = vec.fit_transform(docs)
    svd = TruncatedSVD(n_components=min(50, max(2, X.shape[1] - 1)), random_state=42)
    Xr = svd.fit_transform(X)
    km = KMeans(n_clusters=k, n_init=10, random_state=42)
    labels = km.fit_predict(Xr)
    terms = vec.get_feature_names_out()
    out = []
    for c in range(k):
        idx = [i for i, lb in enumerate(labels) if lb == c]
        if not idx:
            continue
        center = X[idx].mean(axis=0).A1
        top = center.argsort()[::-1][:6]
        out.append((len(idx), [terms[i] for i in top]))
    out.sort(reverse=True)
    return out, labels


def main() -> int:
    files = sorted(glob.glob(str(ROOT / "data/new/*.jsonl"))) + \
            sorted(glob.glob(str(ROOT / "dist/输出/*.jsonl")))[:3]
    for p in files:
        texts = load_texts(p)
        if len(texts) < 60:
            continue
        bv = pathlib.Path(p).stem
        t0 = time.time()
        clusters, labels = sklearn_cluster(texts, k=6)
        dt = time.time() - t0
        sizes = [c[0] for c in clusters]
        print(f"\n=== {bv}  {len(texts)} 条  (sklearn，{dt:.1f}s) ===")
        print(f"  簇规模: {sizes}  最不平衡比 {max(sizes)/max(1,min(sizes)):.1f}")
        for size, words in clusters:
            print(f"    {size:>4} 条 | {'、'.join(words)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
