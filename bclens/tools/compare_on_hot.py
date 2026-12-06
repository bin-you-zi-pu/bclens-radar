"""在「全新领域、无人工标注」的语料上对比规则引擎与 LLM。

为什么这一步重要
----------------
此前 500 条标注全部来自二游/动画类视频，结论可能被单一领域带偏。
这里换成一个射击游戏的热门视频（《三角洲行动》新干员，2434 条），
两路各判一遍，看：
  1. 判定分布是否一致（某一路是否系统性偏负/偏正）；
  2. 一致率有多高；
  3. 分歧样本长什么样——人可以快速看出谁更接近直觉。
"""
from __future__ import annotations

import argparse
import collections
import json
import pathlib
import random
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

BASE = "https://api.siliconflow.cn"
ENV_FILE = ROOT / ".env.local"
SYSTEM = """你是中文网络评论情绪判定器。判断**评论者本人表达的态度**，而不是评论里描述的内容是什么情绪。

判定标准：
- pos：明确称赞、喜欢、满意、期待（例："画质真顶" "这波运营可以的"）
- neg：明确批评、不满、愤怒、嘲讽（例："优化稀烂" "退环境了别抽"）
- neu：纯提问、纯陈述、玩梗、报到、无明显态度的闲聊

关键规则：
1. 没有明确情绪信号的，一律判 neu。**不要因为出现「卡」「没看懂」「死」「哭」这类字眼就判负面**——要看评论者是在抱怨还是在陈述内容。
2. 「请问」「什么时候」「我是来看」「第几遍」这类纯提问/陈述 → neu
3. 字面褒义但配合反问、第二人称、或已知的负面事实 → neg（反讽）

示例：
"请问这个角色什么时候进池子" → neu
"我是来看评论的" → neu
"第三遍了，还是没看懂这段剧情" → neu
"这优化是给人玩的吗，进个主界面卡三秒" → neg
"可以再烂一点，这优化真是绝了" → neg
"画质是真的顶，这一帧我截下来当壁纸了" → pos

只输出 pos 或 neg 或 neu 三个词之一，不要标点、不要解释、不要换行。"""

PRICE = (0.35, 1.40)
_tok_in = _tok_out = 0
_fail = 0
_lock = threading.Lock()


def load_key() -> str:
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        if line.startswith("SILICONFLOW_API_KEY="):
            return line.split("=", 1)[1].strip()
    sys.exit("缺少密钥")


def normalize(raw: str) -> str:
    s = (raw or "").strip().lower()
    for lab in ("pos", "neg", "neu"):
        if s.startswith(lab):
            return lab
    if "正" in s:
        return "pos"
    if "负" in s:
        return "neg"
    return "neu" if s else "?"


def judge(key: str, model: str, text: str, retries: int = 3) -> str:
    global _tok_in, _tok_out, _fail
    payload = json.dumps({
        "model": model,
        "messages": [{"role": "system", "content": SYSTEM},
                     {"role": "user", "content": text}],
        "temperature": 0, "max_tokens": 8, "stream": False,
        "enable_thinking": False,
    }).encode("utf-8")
    delay = 1.0
    for attempt in range(retries):
        req = urllib.request.Request(
            BASE + "/v1/chat/completions", data=payload,
            headers={"Authorization": f"Bearer {key}",
                     "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=40) as resp:
                d = json.load(resp)
            u = d.get("usage") or {}
            with _lock:
                _tok_in += u.get("prompt_tokens", 0)
                _tok_out += u.get("completion_tokens", 0)
            msg = (d.get("choices") or [{}])[0].get("message") or {}
            return normalize(msg.get("content") or "")
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503) and attempt < retries - 1:
                time.sleep(delay)
                delay *= 2
                continue
            with _lock:
                _fail += 1
            return "?"
        except Exception:                       # noqa: BLE001
            if attempt < retries - 1:
                time.sleep(delay)
                delay *= 2
                continue
            with _lock:
                _fail += 1
            return "?"
    return "?"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", default="data/hot_BV1NxnJ6SE4G.jsonl")
    ap.add_argument("--model", default="Qwen/Qwen3-8B")
    ap.add_argument("--workers", type=int, default=12)
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    key = load_key()
    from bclens.models import Comment

    rows = []
    for line in (ROOT / args.corpus).open(encoding="utf-8"):
        line = line.strip()
        if line:
            c = Comment.from_dict(json.loads(line))
            if (c.content or "").strip():
                rows.append(c)
    rows.sort(key=lambda c: -c.like)          # 高赞在前，便于看代表性样本
    if args.limit:
        rows = rows[:args.limit]
    texts = [(c.content or "").strip() for c in rows]
    print(f"语料 {len(texts)} 条（按点赞降序）\n")

    t0 = time.time()
    from bclens.analysis.pipeline import default_engine
    eng = default_engine()
    rule, blind = [], []
    for t in texts:
        r = eng.analyze(t)
        rule.append(r.label)
        blind.append(not r.hits)
    print(f"规则引擎: {time.time()-t0:.0f} 秒  "
          f"零命中 {sum(blind)} 条 ({sum(blind)/len(texts):.1%})")

    t0 = time.time()
    preds = ["?"] * len(texts)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {pool.submit(judge, key, args.model, t): i
                for i, t in enumerate(texts)}
        for done, fut in enumerate(as_completed(futs), 1):
            preds[futs[fut]] = fut.result()
            if done % 500 == 0:
                print(f"  LLM {done}/{len(texts)}  {time.time()-t0:.0f}s", flush=True)
    dt = time.time() - t0
    print(f"LLM: {dt:.0f} 秒（{dt/len(texts):.2f} 秒/条，{args.workers} 并发）"
          f"  失败 {_fail}")

    def dist(xs):
        c = collections.Counter(xs)
        return {k: c.get(k, 0) / len(xs) for k in ("pos", "neg", "neu")}

    dr, dl = dist(rule), dist(preds)
    print("\n=== 判定分布 ===")
    print(f"{'':<8}{'pos':>8}{'neg':>8}{'neu':>8}")
    print(f"{'规则':<8}{dr['pos']:>8.1%}{dr['neg']:>8.1%}{dr['neu']:>8.1%}")
    print(f"{'LLM':<8}{dl['pos']:>8.1%}{dl['neg']:>8.1%}{dl['neu']:>8.1%}")

    agree = sum(1 for a, b in zip(rule, preds) if a == b) / len(texts)
    print(f"\n一致率: {agree:.1%}")

    print("\n=== 交叉表（行=规则，列=LLM）===")
    cm = collections.Counter(zip(rule, preds))
    print(f"{'':<8}{'pos':>8}{'neg':>8}{'neu':>8}")
    for r in ("pos", "neg", "neu"):
        print(f"{r:<8}" + "".join(f"{cm.get((r,l),0):>8}" for l in ("pos", "neg", "neu")))

    # 分歧样本
    diff = [(i, rows[i]) for i in range(len(texts)) if rule[i] != preds[i]]
    print(f"\n=== 分歧 {len(diff)} 条，按点赞抽前 15 条看 ===")
    for i, c in diff[:15]:
        print(f"\n[规则 {rule[i]} / LLM {preds[i]}] 赞{c.like} "
              f"{'·零命中' if blind[i] else ''}")
        print(f"  {(c.content or '').strip()[:88]}")

    pin, pout = PRICE
    cost = _tok_in / 1e6 * pin + _tok_out / 1e6 * pout
    print(f"\n=== 成本 ===")
    print(f"  token 输入 {_tok_in:,} / 输出 {_tok_out:,}")
    print(f"  本批 ¥{cost:.3f}  → 每万条 ¥{cost/len(texts)*10000:.2f}")

    out = ROOT / "tools" / "_hot_compare.json"
    out.write_text(json.dumps({
        "corpus": args.corpus, "model": args.model, "n": len(texts),
        "texts": texts, "likes": [c.like for c in rows],
        "rule": rule, "llm": preds, "blind": blind,
        "seconds": dt, "tok_in": _tok_in, "tok_out": _tok_out,
    }, ensure_ascii=False), encoding="utf-8")
    print(f"\n明细 {out.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
