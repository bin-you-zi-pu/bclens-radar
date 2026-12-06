"""硅基流动 API 可行性验证（第一步：列模型）。

只打印模型 id 与筛选结果，**不打印密钥**。
密钥从 `.env.local` 读取，格式：
    SILICONFLOW_API_KEY=sk-xxx
"""
from __future__ import annotations

import json
import pathlib
import re
import sys
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env.local"
BASE = "https://api.siliconflow.cn"


def load_key() -> str:
    if not ENV_FILE.is_file():
        sys.exit(f"缺少 {ENV_FILE}")
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("SILICONFLOW_API_KEY="):
            return line.split("=", 1)[1].strip()
    sys.exit("文件里没有 SILICONFLOW_API_KEY=")


def get(path: str, key: str, timeout: int = 25):
    req = urllib.request.Request(
        BASE + path,
        headers={"Authorization": f"Bearer {key}",
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def main() -> int:
    key = load_key()
    print(f"密钥已读取（长度 {len(key)}，前缀 {key[:6]}…）\n")

    try:
        data = get("/v1/models", key)
    except urllib.error.HTTPError as exc:
        print(f"HTTP {exc.code}: {exc.read().decode('utf-8', 'ignore')[:300]}")
        return 1
    except Exception as exc:                       # noqa: BLE001
        print(f"请求失败: {type(exc).__name__}: {exc}")
        return 1

    models = data.get("data") or []
    ids = sorted(m.get("id", "") for m in models if m.get("id"))
    print(f"账号可用模型共 {len(ids)} 个\n")

    # 7~8B 的千问：Qwen2.5-7B / Qwen3-8B 等，排除 VL / Embedding / Reranker / Audio
    pat = re.compile(r"(7B|8B)", re.I)
    qwen = [i for i in ids
            if "qwen" in i.lower() and pat.search(i)
            and not re.search(r"vl|embed|rerank|audio|image|omni|coder", i, re.I)]
    print("=== 千问 7~8B 纯文本模型 ===")
    for i in qwen:
        print("  ", i)
    if not qwen:
        print("  （没找到，下面列出全部含 qwen 的）")
        for i in [x for x in ids if "qwen" in x.lower()]:
            print("  ", i)

    others = [i for i in ids if "qwen" not in i.lower()]
    print(f"\n=== 其他模型（{len(others)} 个，供参考，按名字挑） ===")
    for i in others[:40]:
        print("  ", i)
    if len(others) > 40:
        print(f"  … 还有 {len(others) - 40} 个")
    return 0


if __name__ == "__main__":
    sys.exit(main())
