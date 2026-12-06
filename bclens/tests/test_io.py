"""存储、分析流水线与报告生成的测试（不触网）。"""

from __future__ import annotations

import json
import pathlib
import tempfile
import unittest

from bclens import config
from bclens.analysis.pipeline import analyze_comments
from bclens.models import Comment, VideoMeta
from bclens.report.builder import build_report
from bclens.store.corpus import (infer_format, load_corpus, load_text_lines,
                                 merge_dedupe, save_corpus)

SAMPLE_TEXTS = [
    "这立绘太好看了，yyds！",
    "数值膨胀太严重了，纯骗氪",
    "太典了，绷不住了",
    "支持UP主，已三连",
    "我破防了，剧情太感人了",
    "美术在线，剧情拉胯",
    "哈哈哈哈笑死我了",
    "粥批又来了",
    "抽卡歪了，非酋哭了",
    "这游戏优化是真的烂",
]


def make_comments(n: int = 10) -> list:
    out = []
    for i in range(n):
        out.append(Comment(
            rpid=1000 + i,
            uname=f"用户{i}",
            content=SAMPLE_TEXTS[i % len(SAMPLE_TEXTS)],
            like=i * 10,
            ctime=1700000000 + i * 3600,
            bvid="BV1test",
            source="bilibili",
        ))
    return out


class TestCorpus(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.comments = make_comments()

    def test_infer_format(self):
        self.assertEqual(infer_format("a.jsonl"), "jsonl")
        self.assertEqual(infer_format("a.json"), "json")
        self.assertEqual(infer_format("a.csv"), "csv")
        self.assertEqual(infer_format("a.txt"), "text")

    def test_jsonl_roundtrip(self):
        path = self.tmp / "c.jsonl"
        save_corpus(self.comments, path)
        loaded = load_corpus(path)
        self.assertEqual(len(loaded), len(self.comments))
        self.assertEqual(loaded[0].content, self.comments[0].content)
        self.assertEqual(loaded[0].like, self.comments[0].like)
        self.assertEqual(loaded[0].source, "bilibili")

    def test_jsonl_append(self):
        path = self.tmp / "c.jsonl"
        save_corpus(self.comments[:5], path)
        save_corpus(self.comments[5:], path, append=True)
        self.assertEqual(len(load_corpus(path)), len(self.comments))

    def test_csv_roundtrip(self):
        path = self.tmp / "c.csv"
        save_corpus(self.comments, path, fmt="csv")
        loaded = load_corpus(path)
        self.assertEqual(len(loaded), len(self.comments))
        self.assertEqual(loaded[1].content, self.comments[1].content)

    def test_json_roundtrip(self):
        path = self.tmp / "c.json"
        save_corpus(self.comments, path, fmt="json")
        self.assertEqual(len(load_corpus(path)), len(self.comments))

    def test_text_import(self):
        path = self.tmp / "c.txt"
        path.write_text("\n".join(SAMPLE_TEXTS), encoding="utf-8")
        loaded = load_text_lines(path)
        self.assertEqual(len(loaded), len(SAMPLE_TEXTS))
        self.assertEqual(loaded[0].source, "manual")

    def test_text_import_skips_noise(self):
        path = self.tmp / "c.txt"
        path.write_text("正常评论\n看高清大图，打开贴吧App\nhttps://x.com/a\n"
                        "另一条评论", encoding="utf-8")
        self.assertEqual(len(load_text_lines(path)), 2)

    def test_csv_column_aliases(self):
        path = self.tmp / "c.csv"
        path.write_text("评论内容,点赞数,IP属地\n这游戏真好玩,42,上海\n",
                        encoding="utf-8-sig")
        loaded = load_corpus(path)
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0].content, "这游戏真好玩")
        self.assertEqual(loaded[0].like, 42)
        self.assertEqual(loaded[0].location, "上海")

    def test_merge_dedupe(self):
        a = self.tmp / "a.jsonl"
        b = self.tmp / "b.jsonl"
        save_corpus(self.comments[:6], a)
        save_corpus(self.comments[4:], b)      # 故意重叠
        merged = merge_dedupe([a, b])
        self.assertEqual(len(merged), len(self.comments))

    def test_from_dict_tolerates_missing_fields(self):
        c = Comment.from_dict({"content": "只有正文"})
        self.assertEqual(c.content, "只有正文")
        self.assertEqual(c.like, 0)
        self.assertEqual(c.source, "bilibili")


class TestPipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.comments = make_comments(10)
        cls.result = analyze_comments(cls.comments)

    def test_overview_counts(self):
        o = self.result.overview
        self.assertEqual(o["total"], 10)
        self.assertEqual(o["pos"] + o["neg"] + o["neu"], 10)
        self.assertAlmostEqual(
            o["pos_ratio"] + o["neg_ratio"] + o["neu_ratio"], 1.0, places=3)

    def test_words_and_wordcloud(self):
        self.assertTrue(self.result.words)
        self.assertTrue(self.result.wordcloud)
        for item in self.result.wordcloud:
            self.assertIn(item["tone"], ("pos", "neg", "neu"))
            self.assertGreaterEqual(item["weight"], 0.0)
            self.assertLessEqual(item["weight"], 1.0)

    def test_slang_ranking_sorted(self):
        counts = [x["count"] for x in self.result.slang]
        self.assertEqual(counts, sorted(counts, reverse=True))

    def test_samples_present(self):
        self.assertIn(config.LABEL_NEG, self.result.samples)
        for item in self.result.samples[config.LABEL_NEG]:
            self.assertIn("explain", item)

    def test_summary_is_text(self):
        text = self.result.summary()
        self.assertIn("评论总数", text)
        self.assertIn("情绪分布", text)

    def test_to_dict_serializable(self):
        data = self.result.to_dict()
        json.dumps(data, ensure_ascii=False)      # 不应抛异常

    def test_meta_from_video(self):
        meta = VideoMeta(bvid="BV1test", title="测试视频", owner_name="某UP", reply=10)
        result = analyze_comments(self.comments, meta=meta)
        self.assertEqual(result.meta["title"], "测试视频")
        self.assertEqual(result.meta["source"], "bilibili")

    def test_empty_input(self):
        result = analyze_comments([])
        self.assertEqual(result.overview["total"], 0)
        self.assertEqual(result.words, [])

    def test_rerun_is_deterministic(self):
        again = analyze_comments(self.comments)
        self.assertEqual(again.overview["pos"], self.result.overview["pos"])
        self.assertEqual(again.overview["neg"], self.result.overview["neg"])


class TestReport(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.result = analyze_comments(make_comments(10))

    def test_build_report(self):
        out = build_report(self.result, self.tmp / "r.html", title="测试报告")
        self.assertTrue(out.is_file())
        html = out.read_text(encoding="utf-8")
        self.assertIn("<!DOCTYPE html>", html)
        self.assertIn("__BCLENS_DATA__", html)
        self.assertIn("测试报告", html)

    def test_report_is_self_contained(self):
        """报告不能引用任何外部资源（必须离线可用）。"""
        out = build_report(self.result, self.tmp / "r.html")
        html = out.read_text(encoding="utf-8")
        for bad in ('src="http', "src='http", 'href="http', "href='http",
                    "cdn.", "@import"):
            self.assertNotIn(bad, html.lower().replace(" ", ""))

    def test_script_tag_injection_escaped(self):
        """评论正文里的 </script> 不能提前闭合脚本标签。"""
        comments = make_comments(3)
        comments[0].content = "恶意内容 </script><script>alert(1)</script>"
        result = analyze_comments(comments)
        out = build_report(result, self.tmp / "x.html", include_comments=5)
        html = out.read_text(encoding="utf-8")
        self.assertNotIn("</script><script>alert(1)", html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
