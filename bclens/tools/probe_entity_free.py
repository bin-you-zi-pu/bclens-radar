# -*- coding: utf-8 -*-
"""通用实体抽取：不依赖任何领域词表，从文本自身的结构里抽「被讨论的对象」。

为什么不能用词表
----------------
挂载领域表（domains/film.json、domains/food.json…）本质上还是**刻舟求剑**：
必须先猜到有哪些领域、每个领域有哪些实体，才能挂上去。而评论涉及的领域
是无穷的——实测同一天抓的三条视频里，实体表把「八重神子」「哥伦比娅」
这类二游角色张冠李戴到了美食视频和社会热点视频上。

正解：用**跨领域的通用格式**抽实体。这些模式不含任何领域知识：

======================  ==========================================
模式                    例子
======================  ==========================================
书名号包裹              《原神》《大头儿子》《远光84》
@提及                   回复 @某某
话题标签                #某某#、#[话题]#
身份后缀                XX党、XX粉、XX黑、XX官方、XX组、XX社、XX部
引号包裹                “XX”、『XX』
======================  ==========================================

这样任何领域的语料都能抽出"在讨论什么"，而且是**有证据的**（来自哪个模式），
不存在张冠李戴的问题：抽不出来就是抽不出来，不会硬塞一个错的。
"""
from __future__ import annotations

import collections
import glob
import json
import pathlib
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

#: (模式名, 正则, 取第几个捕获组)。所有模式都是**跨领域通用格式**。
PATTERNS = [
    ("书名号", re.compile(r"《([^《》]{1,20})》"), 1),
    ("话题标签", re.compile(r"#([^#\s]{1,20})#"), 1),
    ("at提及", re.compile(r"@([\w\u4e00-\u9fa5\-]{1,20})"), 1),
    ("引号", re.compile(r"[“\"『]([\u4e00-\u9fa5A-Za-z0-9·]{2,16})[”\"』]"), 1),
    ("身份后缀", re.compile(
        r"([\u4e00-\u9fa5A-Za-z0-9]{2,10})(?:党|粉|黑|官方|组|社|部|系|圈)"), 1),
]

#: 明显不是实体的高频词（语气词 / 功能词 / 通用名词），抽到就丢
STOP = set("""一个 什么 怎么 这样 那样 就是 不是 可以 没有 自己 我们 你们 他们
这个 那个 现在 时候 东西 问题 事情 感觉 觉得 真的 确实 应该 可能 然而 但是
哈哈 呵呵 谢谢 感谢 一般 差不多 厉害 专业 兄弟 开头 拒绝 学院 大学 本科
视频 评论 弹幕 楼主 楼上 楼下 前排 沙发 表情 狗头 笑哭 支持 反对 同意 无语
""".split())


def load(p):
    return [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]


def extract(texts):
    """返回 (按模式分类的实体计数, 证据样例)。"""
    per_kind = collections.defaultdict(collections.Counter)
    evidence = collections.defaultdict(list)
    for t in texts:
        for kind, rx, grp in PATTERNS:
            for m in rx.finditer(t):
                name = m.group(grp).strip()
                if len(name) < 2 or name in STOP:
                    continue
                if kind == "身份后缀":
                    # 「x党/x粉」里的 x 才是有意义的实体名
                    suffix = m.group(0)[len(name):]
                    if suffix in ("党", "粉", "黑") and name in STOP:
                        continue
                per_kind[kind][name] += 1
                if len(evidence[(kind, name)]) < 2:
                    evidence[(kind, name)].append(t[:70])
    return per_kind, evidence


def main() -> int:
    files = sorted(glob.glob(str(ROOT / "data/new/*.jsonl")))
    if not files:
        print("data/new 下没有语料")
        return 1
    for p in files:
        rows = load(p)
        if not rows:
            continue
        bvid = rows[0].get("bvid", pathlib.Path(p).stem)
        texts = [(r.get("content") or "").strip() for r in rows]
        texts = [t for t in texts if t]
        per_kind, evidence = extract(texts)
        total = sum(sum(c.values()) for c in per_kind.values())
        print(f"\n{'=' * 78}")
        print(f"{bvid}  {len(texts)} 条  →  抽出实体提及 {total} 次（无词表）")
        print(f"{'=' * 78}")
        for kind, _, _g in PATTERNS:
            cnt = per_kind.get(kind)
            if not cnt:
                continue
            top = "、".join(f"{k}×{v}" for k, v in cnt.most_common(8))
            print(f"  [{kind}] {top}")
        # 举证：每个模式挑一条
        print("  证据：")
        shown = 0
        for kind, _, _g in PATTERNS:
            cnt = per_kind.get(kind)
            if not cnt or shown >= 5:
                continue
            name = cnt.most_common(1)[0][0]
            src = (evidence.get((kind, name)) or [""])[0]
            print(f"    {kind}: 「{name}」← {src[:56]}")
            shown += 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
