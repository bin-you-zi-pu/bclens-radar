"""端到端验证：真实抓取一个二游视频 → 分析 → 出报告。"""
import sys, time, pathlib
sys.stdout.reconfigure(encoding="utf-8")

from bclens.fetch.bili import BiliClient
from bclens.analysis.pipeline import analyze_comments
from bclens.store.corpus import save_corpus, load_corpus
from bclens.report.builder import build_report

BV = "BV16io9YTEqH"      # 《崩坏：星穹铁道》动画短片
PAGES = 3

t0 = time.time()
client = BiliClient(delay=1.0, jitter=0.4, max_replies_per_root=25, verbose=True)
meta = client.get_video_meta(BV)
print("\n视频:", meta.title)
print("UP:", meta.owner_name, "| 播放", meta.view, "| 评论", meta.reply, "\n")

comments = []
for c in client.iter_comments(BV, max_pages=PAGES):
    comments.append(c)
print("\n抓到 %d 条，用时 %.0fs，请求 %d 次，错误 %d 次" %
      (len(comments), time.time() - t0, client.http.request_count, client.http.error_count))

out_dir = pathlib.Path("data"); out_dir.mkdir(exist_ok=True)
path = save_corpus(comments, out_dir / f"{BV}.jsonl")
print("语料 ->", path)

print("\n分析中…")
t1 = time.time()
result = analyze_comments(comments, meta=meta)
print("分析耗时 %.2fs" % (time.time() - t1))
print()
print(result.summary())

rep = build_report(result, out_dir / f"{BV}_report.html")
print("\n报告 -> %s (%.1f KB)" % (rep, rep.stat().st_size / 1024))

# 复现性检查：从落盘语料重新读入并分析，结果应一致
reloaded = load_corpus(path)
result2 = analyze_comments(reloaded, meta=meta)
same = (result2.overview["total"] == result.overview["total"] and
        result2.overview["pos"] == result.overview["pos"] and
        result2.overview["neg"] == result.overview["neg"])
print("离线复现一致性:", "通过" if same else "不一致")
