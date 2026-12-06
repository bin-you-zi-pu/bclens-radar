"""抓一个「今天的热门视频」的评论，用于跨领域盲测。

选它的理由：热门榜第一，领域是射击游戏（不是二游），和 500 条标注集
（来自二游/动画视频）完全不同——正好检验此前结论是不是「测试集偏了」。
"""
from __future__ import annotations

import json
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

BVID = sys.argv[1] if len(sys.argv) > 1 else "BV1NxnJ6SE4G"
PAGES = int(sys.argv[2]) if len(sys.argv) > 2 else 25
OUT = ROOT / "data" / f"hot_{BVID}.jsonl"


def main() -> int:
    from bclens.fetch.bili import BiliClient

    client = BiliClient(include_replies=True)
    meta = client.get_video_meta(BVID)
    print(f"视频：{meta.title}")
    print(f"UP主：{meta.owner_name}｜播放 {meta.view:,}｜评论 {meta.reply:,}\n")

    comments = []
    t0 = time.time()
    for i, c in enumerate(client.iter_comments(BVID, max_pages=PAGES)):
        comments.append(c)
        if i and i % 100 == 0:
            print(f"  已抓 {len(comments)} 条  {time.time()-t0:.0f}s", flush=True)

    print(f"\n共 {len(comments)} 条，耗时 {time.time()-t0:.0f} 秒")
    if not comments:
        print("没抓到，可能被风控")
        return 1

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8") as fh:
        for c in comments:
            fh.write(json.dumps(c.to_dict(), ensure_ascii=False) + "\n")
    print(f"已保存 {OUT}")

    roots = sum(1 for c in comments if not c.parent)
    print(f"  一级 {roots} / 楼中楼 {len(comments)-roots}")
    likes = sorted((c.like for c in comments), reverse=True)
    print(f"  点赞 top5: {likes[:5]}  中位 {likes[len(likes)//2]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
