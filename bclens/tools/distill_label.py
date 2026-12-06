"""蒸馏第一步：用 LLM 给训练集打标。

为什么需要它
------------
规则引擎在 500 条人工标注上 66.8%（≈全猜中性），小模型直接推理更差
（Qwen2.5-0.5B 57.4%）。唯一有希望的本地路线是**微调**：拿一个 102M 的
中文 BERT（structbert）当学生，教它三分类 + B 站黑话。

但 500 条人工标注够训练吗？勉强。所以先用 LLM 把 1.4 万条真实语料标一遍，
把老师的判断蒸馏进学生——这是标准做法，学生通常能到老师的 90~95%。

数据隔离
--------
人工标注的 500 条是**验证集**，必须从训练集里剔除（实测重叠 488 条）。
不剔的话验证分数是虚的。

用法
----
    python tools/distill_label.py --limit 500     # 先小批验证
    python tools/distill_label.py                 # 全量
"""
from __future__ import annotations

import argparse
import csv
import glob
import json
import pathlib
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import eval_llm as EL  # noqa: E402

OUT_DIR = ROOT / "data" / "distill"
OUT_TRAIN = OUT_DIR / "train.jsonl"


def labeled_texts() -> set[str]:
    """人工标注集的文本（验证集，绝不能进训练）。"""
    out = set()
    for f in sorted(glob.glob(str(ROOT / "data" / "ml_标注待办" / "batch_*_labeled.tsv"))):
        lines = [l for l in pathlib.Path(f).read_text(encoding="utf-8-sig").splitlines()
                 if l.strip() and not l.startswith("#")]
        for r in csv.DictReader(lines, delimiter="\t"):
            t = (r.get("text") or "").strip()
            if t:
                out.add(t)
    return out


def collect(banned: set[str], min_len: int = 4) -> list[dict]:
    """收集训练文本：二游语料（剔除验证集）+ 四个领域语料，按文本去重。"""
    seen: set[str] = set(banned)
    rows: list[dict] = []

    def add(text: str, src: str) -> None:
        t = (text or "").strip()
        if len(t) < min_len or t in seen:
            return
        seen.add(t)
        rows.append({"text": t, "source": src})

    # 二游 9371 条
    p = ROOT / "_all_labeled.jsonl"
    if p.is_file():
        for line in p.open(encoding="utf-8"):
            if line.strip():
                try:
                    add(json.loads(line).get("content"), "二游")
                except Exception:
                    pass
    # 四个领域
    for f in sorted(glob.glob(str(ROOT / "data" / "hot_*.jsonl"))):
        tag = pathlib.Path(f).stem.replace("hot_BV", "")
        for line in pathlib.Path(f).open(encoding="utf-8"):
            if line.strip():
                try:
                    add(json.loads(line).get("content"), tag)
                except Exception:
                    pass
    return rows


def load_done(path: pathlib.Path) -> dict[str, str]:
    done: dict[str, str] = {}
    if path.is_file():
        for line in path.open(encoding="utf-8"):
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
                if d.get("label") in ("pos", "neg", "neu"):
                    done[(d.get("text") or "").strip()] = d["label"]
            except Exception:
                pass
    return done


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--model", default="Qwen/Qwen3-8B")
    ap.add_argument("--prompt", default="v2", choices=list(EL.PROMPTS))
    args = ap.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    key = EL.load_key()
    banned = labeled_texts()
    rows = collect(banned)
    print(f"训练池 {len(rows)} 条（已剔除人工标注 {len(banned)} 条、按文本去重）")

    done = load_done(OUT_TRAIN)
    todo = [r for r in rows if r["text"] not in done]
    print(f"已标注 {len(done)} 条，待标注 {len(todo)} 条")
    if args.limit:
        todo = todo[: args.limit]
        print(f"本次只跑 {len(todo)} 条（--limit）")

    if not todo:
        print("没有需要标注的样本")
        return 0

    system = EL.PROMPTS[args.prompt]
    price_in, price_out = EL.PRICE.get(args.model, EL.PRICE["default"])
    t0 = time.time()
    ok = bad = 0
    stats: dict[str, int] = {}

    with OUT_TRAIN.open("a", encoding="utf-8") as fh, \
            ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {pool.submit(EL.judge, key, args.model, r["text"], 4, system): r
                for r in todo}
        for i, fut in enumerate(as_completed(futs), 1):
            r = futs[fut]
            lab = fut.result()
            if lab in ("pos", "neg", "neu"):
                ok += 1
                stats[lab] = stats.get(lab, 0) + 1
                fh.write(json.dumps({"text": r["text"], "label": lab,
                                     "source": r["source"]}, ensure_ascii=False) + "\n")
            else:
                bad += 1
            if i % 500 == 0:
                fh.flush()
                el = time.time() - t0
                cost = (EL._tok_in / 1e6 * price_in +
                        EL._tok_out / 1e6 * price_out)
                print(f"  {i}/{len(todo)}  {el:.0f}s  "
                      f"({i/el:.1f} 条/s)  失败 {bad}  ¥{cost:.2f}", flush=True)

    el = time.time() - t0
    cost = EL._tok_in / 1e6 * price_in + EL._tok_out / 1e6 * price_out
    print(f"\n完成 {ok} 条，失败 {bad} 条，用时 {el:.0f}s")
    print(f"标签分布：{stats}")
    print(f"token 输入 {EL._tok_in:,} / 输出 {EL._tok_out:,}  ≈ ¥{cost:.2f}")
    print(f"累计已标注 {len(load_done(OUT_TRAIN))} 条 → {OUT_TRAIN}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
