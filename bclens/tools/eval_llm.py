"""用 500 条人工标注对比：LLM 判定 vs 现有规则引擎。

为什么必须用这批数据
--------------------
12 条手写用例只能看流程通不通，看不出真实水平。这 500 条是分层抽样自
真实评论、由人逐条标注的，规则引擎在同一批上的成绩是既知基线，
拿它做对照才有意义。

同时统计成本：按实际 usage 累计 token，再乘单价。

用法：
    python tools/eval_llm.py --model Qwen/Qwen2.5-7B-Instruct --workers 5
"""
from __future__ import annotations

import argparse
import collections
import csv
import glob
import json
import pathlib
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

SYSTEM = ("你是中文网络评论情绪判定器。判定评论者表达的态度，不是评论描述的内容。"
          "只输出一个英文单词：pos 或 neg 或 neu，不要标点、不要解释。"
          "注意反讽、阴阳怪气、圈层黑话：字面褒义也可能是嘲讽。")

#: v2：加判定标准 + few-shot。首轮实测 Qwen2.5-7B 把 500 条里的 185 条中性
#: 判成了负面（中性召回只有 34%），典型的小模型「过度解读」——见到「卡」「没看懂」
#: 就往负面推。这里把「什么算中性」写死，并给足中性样例。
SYSTEM_V2 = """你是中文网络评论情绪判定器。判断**评论者本人表达的态度**，而不是评论里描述的内容是什么情绪。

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

PROMPTS = {"v1": SYSTEM, "v2": SYSTEM_V2}

#: 每百万 token 单价（元）。SiliconFlow 公开价，按输入/输出分别计。
PRICE = {
    "Qwen/Qwen2.5-7B-Instruct": (0.35, 1.05),
    "Qwen/Qwen3-8B": (0.35, 1.40),
    "default": (0.35, 1.05),
}


def load_key() -> str:
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        if line.startswith("SILICONFLOW_API_KEY="):
            return line.split("=", 1)[1].strip()
    sys.exit("缺少密钥")


def load_labeled() -> list[dict]:
    rows = []
    for f in sorted(glob.glob(str(ROOT / "data" / "ml_标注待办" / "batch_*_labeled.tsv"))):
        lines = [l for l in pathlib.Path(f).read_text(encoding="utf-8-sig").splitlines()
                 if l.strip() and not l.startswith("#")]
        rows.extend(csv.DictReader(lines, delimiter="\t"))
    out = []
    for r in rows:
        lab = (r.get("label") or "").strip()
        txt = (r.get("text") or "").strip()
        if lab in ("pos", "neg", "neu") and txt:
            out.append({"label": lab, "text": txt})
    return out


def normalize(raw: str) -> str:
    s = (raw or "").strip().lower()
    for lab in ("pos", "neg", "neu"):
        if s.startswith(lab):
            return lab
    if "正" in s:
        return "pos"
    if "负" in s:
        return "neg"
    if "中" in s:
        return "neu"
    return "?"


_lock = threading.Lock()
_tok_in = 0
_tok_out = 0
_fail = 0


def judge(key: str, model: str, text: str, retries: int = 3,
          system: str = SYSTEM) -> str:
    global _tok_in, _tok_out, _fail
    payload = json.dumps({
        "model": model,
        "messages": [{"role": "system", "content": system},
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


def rule_labels(texts: list[str]) -> list[str]:
    """用项目现有规则引擎判一遍（与 LLM 同批输入）。"""
    return rule_detail(texts)[0]


def rule_detail(texts: list[str]):
    """返回 (标签列表, 是否零命中列表)。

    零命中 = 一个词典词都没匹配上，引擎只能按中性处理。
    这批评论是规则引擎的**盲区**，也是把 LLM 用在哪儿的判断依据。
    """
    from bclens.analysis.pipeline import default_engine
    eng = default_engine()
    labels, blind = [], []
    for t in texts:
        r = eng.analyze(t)
        labels.append(r.label)
        blind.append(not r.hits)
    return labels, blind


def scores(gold: list[str], pred: list[str]) -> dict:
    n = len(gold)
    acc = sum(1 for g, p in zip(gold, pred) if g == p) / n if n else 0.0
    per = {}
    for lab in ("pos", "neg", "neu"):
        tp = sum(1 for g, p in zip(gold, pred) if g == lab and p == lab)
        fp = sum(1 for g, p in zip(gold, pred) if g != lab and p == lab)
        fn = sum(1 for g, p in zip(gold, pred) if g == lab and p != lab)
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
        per[lab] = (prec, rec, f1, sum(1 for g in gold if g == lab))
    macro = sum(v[2] for v in per.values()) / 3
    return {"acc": acc, "per": per, "macro_f1": macro}


def show(name: str, s: dict) -> None:
    print(f"  {name:<22} 准确率 {s['acc']:>6.1%}   宏F1 {s['macro_f1']:.3f}")
    for lab, (p, r, f, cnt) in s["per"].items():
        print(f"      {lab}: P {p:.2f}  R {r:.2f}  F1 {f:.2f}  (人工 {cnt} 条)")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="Qwen/Qwen2.5-7B-Instruct")
    ap.add_argument("--workers", type=int, default=5)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--prompt", default="v1", choices=list(PROMPTS))
    ap.add_argument("--mode", default="all", choices=["all", "nohit"],
                    help="all=全部交 LLM；nohit=只把规则零命中的交 LLM")
    args = ap.parse_args()

    key = load_key()
    rows = load_labeled()
    if args.limit:
        rows = rows[:args.limit]
    texts = [r["text"] for r in rows]
    gold = [r["label"] for r in rows]
    print(f"标注集 {len(rows)} 条  模型 {args.model}  并发 {args.workers}\n")

    t0 = time.time()
    preds: list[str] = []
    sys_prompt = PROMPTS[args.prompt]
    rule_lab, blind = rule_detail(texts)
    targets = [i for i in range(len(texts)) if (not blind[i] if args.mode == "nohit" else True)]
    if args.mode == "nohit":
        print(f"规则零命中（盲区）{len(blind) - sum(1 for b in blind if not b)} 条，"
              f"交给 LLM 的只有 {len(targets)} 条\n")
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {pool.submit(judge, key, args.model, texts[i], 3, sys_prompt): i
                for i in targets}
        buf = ["?"] * len(texts)
        for done, fut in enumerate(as_completed(futs), 1):
            buf[futs[fut]] = fut.result()
            if done % 100 == 0:
                print(f"  进度 {done}/{len(texts)}  {time.time()-t0:.0f}s", flush=True)
        preds = buf
    dt = time.time() - t0

    print(f"\n完成：{dt:.0f} 秒（{dt/max(1,len(texts)):.2f} 秒/条，含并发）")
    if _fail:
        print(f"!! 失败 {_fail} 条（按中性计）")

    if args.mode == "nohit":
        fused = list(rule_lab)
        for i in targets:
            if preds[i] not in ("?", "neu"):
                fused[i] = preds[i]
        print("\n=== 融合结果（规则为主，盲区用 LLM 覆盖）===")
        show("融合（规则+LLM盲区）", scores(gold, fused))
        show("规则引擎（现有）", scores(gold, rule_lab))
        changed = sum(1 for a, b in zip(fused, rule_lab) if a != b)
        print(f"\n  被 LLM 改判 {changed} 条 / 共 {len(texts)} 条")
        preds = fused

    print("\n=== 准确率对比 ===")
    show("LLM (%s / %s)" % (args.model.split("/")[-1], args.prompt), scores(gold, preds))
    rule = rule_lab
    show("规则引擎（现有）", scores(gold, rule))

    agree = sum(1 for a, b in zip(preds, rule) if a == b) / len(texts)
    print(f"\nLLM 与规则引擎一致率: {agree:.1%}")

    print("\n=== 混淆矩阵（行=人工，列=LLM）===")
    cm = collections.Counter(zip(gold, preds))
    print(f"{'':<6}{'pos':>7}{'neg':>7}{'neu':>7}")
    for g in ("pos", "neg", "neu"):
        print(f"{g:<6}" + "".join(f"{cm.get((g,p),0):>7}" for p in ("pos","neg","neu")))

    pin, pout = PRICE.get(args.model, PRICE["default"])
    cost = _tok_in / 1e6 * pin + _tok_out / 1e6 * pout
    print(f"\n=== 成本 ===")
    print(f"  本批 token: 输入 {_tok_in:,} / 输出 {_tok_out:,}")
    print(f"  单价: ¥{pin}/M 输入, ¥{pout}/M 输出")
    print(f"  这批花费: ¥{cost:.4f}")
    print(f"  折算每万条: ¥{cost / len(texts) * 10000:.2f}")
    print(f"  折算每 10 万条: ¥{cost / len(texts) * 100000:.1f}")

    out = ROOT / "tools" / f"_llm_eval_{args.model.split('/')[-1]}.json"
    out.write_text(json.dumps(
        {"model": args.model, "n": len(texts), "gold": gold, "llm": preds,
         "rule": rule, "tok_in": _tok_in, "tok_out": _tok_out,
         "seconds": dt, "fail": _fail}, ensure_ascii=False), encoding="utf-8")
    print(f"\n明细已存 {out.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
