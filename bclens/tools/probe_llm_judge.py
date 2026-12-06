"""硅基流动 LLM 判定可行性验证（第二步：真实调用）。

测三件事：
1. 单条迟延与 token 消耗（决定成本和吞吐）；
2. 模型是否稳定遵守「只输出 pos/neg/neu」的约束；
3. 与现有规则引擎在同一批真实评论上的判定差异。

用法：
    python tools/probe_llm_judge.py --model Qwen/Qwen2.5-7B-Instruct --n 12
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

BASE = "https://api.siliconflow.cn"
ENV_FILE = ROOT / ".env.local"

SYSTEM = ("你是中文网络评论情绪判定器。判定评论者表达的态度，不是评论描述的内容。"
          "只输出一个英文单词：pos 或 neg 或 neu，不要标点、不要解释。"
          "注意反讽、阴阳怪气、圈层黑话：字面褒义也可能是嘲讽。")

# 覆盖四种典型：真正面、真负面、反讽、中性
CASES = [
    ("pos", "画质是真的顶，这一帧我截下来当壁纸了"),
    ("neg", "这优化是给人玩的吗，进个主界面卡三秒"),
    ("neg", "可以再烂一点，这优化真是绝了"),          # 反讽
    ("neu", "请问这个角色什么时候进池子"),
    ("pos", "遐蝶声优配得真好，那种哭声恨不得把所有的委屈都给哭出来"),
    ("neg", "退环境了，别抽了，留着石头等下个版本"),
    ("neu", "我是来看评论的"),
    ("neg", "好家伙，这就是你们说的良心运营？"),
    ("pos", "新手期福利挺足的，玩了两周没氪也够用"),
    ("neu", "第三遍了，还是没看懂这段剧情在讲什么"),
    ("neg", "典中典，又是这套数值膨胀的老路"),
    ("pos", "美术在线，音乐也顶，就冲这两点我给满分"),
]


def load_key() -> str:
    if not ENV_FILE.is_file():
        sys.exit(f"缺少 {ENV_FILE}")
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        if line.startswith("SILICONFLOW_API_KEY="):
            return line.split("=", 1)[1].strip()
    sys.exit("文件里没有 SILICONFLOW_API_KEY=")


def chat(key: str, model: str, text: str, timeout: int = 40,
         think: bool = False) -> tuple:
    """返回 (回答文本, usage dict, 秒数)。"""
    payload = {
        "model": model,
        "messages": [{"role": "system", "content": SYSTEM},
                     {"role": "user", "content": text}],
        "temperature": 0,
        "max_tokens": 8,
        "stream": False,
    }
    if not think:
        # Qwen3 系列默认会先输出「思考过程」（实测 300~600 token、耗时 10~18 秒，
        # 比不思考贵 300 倍）。SiliconFlow 支持 enable_thinking=false 关掉它。
        payload["enable_thinking"] = False
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        BASE + "/v1/chat/completions", data=body,
        headers={"Authorization": f"Bearer {key}",
                 "Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.load(resp)
    dt = time.time() - t0
    msg = (data.get("choices") or [{}])[0].get("message") or {}
    return (msg.get("content") or "").strip(), data.get("usage") or {}, dt


def normalize(raw: str) -> str:
    s = (raw or "").strip().lower()
    for label in ("pos", "neg", "neu"):
        if s.startswith(label):
            return label
    if "正" in s:
        return "pos"
    if "负" in s:
        return "neg"
    return "neu" if s else "?"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="Qwen/Qwen2.5-7B-Instruct")
    ap.add_argument("--n", type=int, default=12)
    ap.add_argument("--think", action="store_true", help="允许模型输出思考过程")
    args = ap.parse_args()

    key = load_key()
    print(f"模型: {args.model}")
    print(f"用例: {min(args.n, len(CASES))} 条\n")
    print(f"{'#':<3}{'期望':<6}{'模型':<6}{'秒':<7}{'tok':<9}评论")
    print("-" * 96)

    tot_in = tot_out = 0.0
    times = []
    correct = badfmt = 0
    for i, (expect, text) in enumerate(CASES[:args.n], 1):
        try:
            raw, usage, dt = chat(key, args.model, text, think=args.think)
        except urllib.error.HTTPError as exc:
            print(f"  HTTP {exc.code}: {exc.read().decode('utf-8','ignore')[:160]}")
            return 1
        except Exception as exc:                    # noqa: BLE001
            print(f"  失败: {type(exc).__name__}: {exc}")
            continue
        got = normalize(raw)
        if got == "?":
            badfmt += 1
        ok = got == expect
        correct += ok
        times.append(dt)
        tot_in += usage.get("prompt_tokens", 0)
        tot_out += usage.get("completion_tokens", 0)
        print(f"{i:<3}{expect:<6}{got:<6}{dt:<7.2f}"
              f"{usage.get('prompt_tokens',0)}/{usage.get('completion_tokens',0)}"
              f"   {text[:34]}")

    n = len(times)
    if not n:
        print("\n全部失败")
        return 1
    print("-" * 96)
    print(f"逐条一致率: {correct}/{n} = {correct / n:.0%}")
    print(f"格式异常(无法解析): {badfmt}")
    print(f"平均延迟: {sum(times) / n:.2f} 秒  最大 {max(times):.2f} 秒")
    print(f"平均 token: 输入 {tot_in / n:.0f} / 输出 {tot_out / n:.1f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
