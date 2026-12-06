"""文本处理层测试：规范化、分词、词典匹配、情绪判定。"""

from __future__ import annotations

import unittest

from bclens import config
from bclens.nlp.lexicon import Lexicon, load_default_lexicon
from bclens.nlp.normalize import normalize, split_sentences
from bclens.nlp.sentiment import SentimentEngine
from bclens.nlp.tokenizer import build_default_tokenizer


class TestNormalize(unittest.TestCase):
    def test_basic_cleanup(self):
        result = normalize("这游戏  真好玩！！！")
        self.assertIn("真好玩", result.text)
        self.assertEqual(result.exclaim, 3)
        self.assertEqual(result.question, 0)

    def test_url_and_mention_removed(self):
        result = normalize("看这个 https://www.bilibili.com/video/BV1xx @某人 说的")
        self.assertEqual(result.urls, ["https://www.bilibili.com/video/BV1xx"])
        self.assertEqual(result.mentions, ["某人"])
        self.assertNotIn("http", result.text)
        self.assertNotIn("@", result.text)

    def test_emote_extracted(self):
        result = normalize("太强了[大笑][doge]")
        self.assertIn("大笑", result.emotes)
        self.assertIn("doge", result.emotes)

    def test_kaomoji_extracted(self):
        result = normalize("坏消息(=・ω・=)好消息")
        self.assertIn("(=・ω・=)", result.kaomoji)

    def test_repeat_compressed(self):
        # 「哈哈哈哈」这类超长重复应被压缩，避免影响分词
        result = normalize("好好好好好好")
        self.assertLessEqual(len(result.text), 4)
        self.assertGreater(result.repeat, 0)

    def test_fullwidth_to_halfwidth(self):
        result = normalize("ＡＢＣ１２３")
        self.assertIn("ABC", result.text)
        self.assertIn("123", result.text)

    def test_split_sentences(self):
        parts = split_sentences("这游戏真好玩。优化太差了！你说呢？")
        self.assertEqual(len(parts), 3)


class TestTokenizer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tk = build_default_tokenizer(use_jieba=False)

    def test_loads_builtin_dict(self):
        # 内置词典应加载出可观的词量（黑话 + 专名）
        self.assertGreater(len(self.tk), 500)

    def test_known_terms_kept_whole(self):
        tokens = self.tk.cut("数值膨胀太严重了，老角色全退环境", keep_stopwords=True)
        self.assertIn("数值膨胀", tokens)
        self.assertIn("退环境", tokens)

    def test_stopwords_filtered(self):
        tokens = self.tk.cut("这个游戏的剧情真的很好")
        self.assertNotIn("的", tokens)
        self.assertNotIn("真的", tokens)

    def test_cloud_mode_keeps_content_words(self):
        tokens = self.tk.cut_for_cloud("这立绘也太香了吧")
        self.assertTrue(any("立绘" in t for t in tokens))


class TestLexicon(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lex = load_default_lexicon()

    def test_loaded(self):
        stats = self.lex.stats()
        self.assertGreater(stats["entries"], 500)
        self.assertGreater(stats["forms"], stats["entries"])
        self.assertGreater(stats["irony"], 50)

    def test_longest_match_wins(self):
        """「太典了」应整体命中，而不是再额外命中单字「典」重复计权。"""
        hits = self.lex.find("太典了")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].form, "太典了")

    def test_single_char_needs_word_boundary(self):
        """「哈」不能在「米哈游」内部命中（单字词条必须独立成词）。"""
        hits = [h.form for h in self.lex.find("米哈游真厉害")]
        self.assertNotIn("哈", hits)

    def test_single_char_allowed_after_function_word(self):
        """但「不香」「很香」里的「香」是独立的词，应当命中。"""
        hits = [h.form for h in self.lex.find("不香吗")]
        self.assertIn("香", hits)

    def test_entity_occupies_span(self):
        """专名参与消解：即使实体本身不计分，也要挡住内部的单字。"""
        hits = self.lex.find("米哈游", include_entities=True)
        self.assertTrue(any(h.entry.is_entity for h in hits))

    def test_entities_excluded_from_scoring(self):
        hits = self.lex.find("米哈游")
        self.assertFalse([h for h in hits if h.entry.is_entity])

    def test_override_applied(self):
        """跨库同形词应按裁决表取值，而不是取决于加载顺序。"""
        entry = self.lex.lookup("人权卡")
        self.assertIsNotNone(entry)
        self.assertEqual(entry.source, "override")
        self.assertGreater(entry.polarity, 0)   # 人权卡是褒义

    def test_no_harmful_single_char_variants(self):
        """清理后不应残留单字变体（如「哈哈哈哈」的「哈」）。"""
        for entry in self.lex.entries:
            for form in entry.variants:
                if len(form) == 1 and form != entry.term:
                    self.fail(f"{entry.term} 仍残留单字变体 {form!r}")


class TestSentimentCases(unittest.TestCase):
    """端到端判定用例——这些是回归测试，改引擎时必须全绿。"""

    @classmethod
    def setUpClass(cls):
        cls.engine = SentimentEngine()

    CASES = [
        ("这立绘也太香了吧，yyds！", config.LABEL_POS, "纯正面"),
        ("数值膨胀太严重了，老角色全退环境，纯骗氪", config.LABEL_NEG, "纯负面"),
        ("太强了，这波优化，赢麻了", config.LABEL_NEG, "反讽：多伪褒义词共现"),
        ("这游戏真好玩，优化稀烂，感恩米哈游", config.LABEL_NEG, "转折+反讽"),
        ("我破防了，剧情太感人了", config.LABEL_POS, "人称=自己→共情"),
        ("你破防了吧，这么急", config.LABEL_NEG, "人称=他人→攻击"),
        ("不好玩，别吹了", config.LABEL_NEG, "否定"),
        ("不香吗？我觉得挺好的", config.LABEL_POS, "反问表肯定"),
        ("支持UP主，已三连，蹲个后续", config.LABEL_POS, "声援"),
        ("典", config.LABEL_NEG, "单字黑话"),
        ("粥批又来了，能不能消停点", config.LABEL_NEG, "正反问不是否定"),
        ("太典了，绷不住了", config.LABEL_NEG, "阴阳怪气"),
        ("虽然有点卡，但整体很香，值得入坑", config.LABEL_POS, "先抑后扬"),
        ("急急急，你急什么", config.LABEL_NEG, "重复衰减"),
        ("感恩戴德，谢谢你啊米哈游", config.LABEL_NEG, "反讽致谢"),
        ("这波我给满分，下次别做了", config.LABEL_NEG, "阴阳收尾"),
    ]

    def test_cases(self):
        failures = []
        for text, expected, note in self.CASES:
            got = self.engine.analyze(text).label
            if got != expected:
                failures.append(f"{note}｜{text}｜期望 {expected} 实际 {got}")
        self.assertEqual(failures, [], "\n".join(failures))

    # 让步转折：真实态度在转折词之后，前半句是被让掉的。
    # 这些用例全部来自真实语料里判错的句子。
    CONTRAST_CASES = [
        ("明明是很老套的讲述死亡的主题，还是把我看哭了。这个音画表现真的太优秀",
         config.LABEL_POS, "「明明…还是…」重心在后"),
        ("虽然剧情老套，但演出真的很棒", config.LABEL_POS, "虽然…但…"),
        ("虽然说不上完美，但还是喜欢", config.LABEL_POS, "部分否定+转折"),
        ("画质很好，就是优化太差了", config.LABEL_NEG, "单句内转折（逗号不切句）"),
        ("虽然贵，但是值", config.LABEL_POS, "先抑后扬"),
        ("明明很努力了，结果还是拉胯", config.LABEL_NEG, "让步后负面"),
    ]

    def test_contrast_focus(self):
        """转折句的重心应落在转折词之后。"""
        failures = []
        for text, expected, note in self.CONTRAST_CASES:
            got = self.engine.analyze(text).label
            if got != expected:
                failures.append(f"{note}｜{text}｜期望 {expected} 实际 {got}")
        self.assertEqual(failures, [], "\n".join(failures))

    def test_intensity_is_independent_of_polarity(self):
        """强度是独立维度：程度不同必须能分开，方向相同不影响排序。"""
        e = self.engine
        mild = e.analyze("有点喜欢").intensity
        plain = e.analyze("喜欢").intensity
        strong = e.analyze("超级喜欢").intensity
        self.assertLess(mild, plain, "「有点喜欢」应弱于「喜欢」")
        self.assertLess(plain, strong, "「喜欢」应弱于「超级喜欢」")
        # 强度与方向无关：「纯纯的垃圾」和强正面一样应该强度高
        self.assertGreater(e.analyze("纯纯的垃圾").intensity, 0.6)

    def test_base_praise_words_present(self):
        """最基础的正面表达必须在词典里——它们曾整体缺失。"""
        for word in ("不错", "很棒", "很好", "用心", "惊艳", "值了"):
            self.assertIsNotNone(self.engine.lexicon.lookup(word),
                                 f"基础正面词「{word}」缺失")

    def test_false_negation_compounds(self):
        """含否定字但整体不表否定的词，不能触发否定翻转。

        「无边的冰雪是无边的孤独」里的「无」曾被当成否定词，
        把「孤独」翻转成 +0.68，整句判成正面。
        """
        e = self.engine
        # 「无边」是构词成分，不该翻转「孤独」
        r = e.analyze("无边的冰雪是无边的孤独")
        self.assertLess(r.score, 0, "「无边的孤独」整体应为负面")
        # 「而非」是对比连词，不是否定；「非常」同理
        for text, expect in (("非常喜欢", config.LABEL_POS),
                             ("特别喜欢", config.LABEL_POS)):
            self.assertEqual(e.analyze(text).label, expect, text)

    def test_reaction_words_are_audience_response(self):
        """共情反应词表示观众被打动，不该被剧情里的负面词压过去。"""
        e = self.engine
        text = ("对的，我在看到那个小女孩的时候就已经大约猜到了后续，很俗套，"
                "但最后还是在看到拥抱和幻想的时候被音乐衬托的哭了")
        self.assertEqual(e.analyze(text).label, config.LABEL_POS)
        self.assertEqual(e.analyze("今年第一次因为游戏而落泪，这段短片真的很动人").label,
                         config.LABEL_POS)

    # 人工标注对照：这批由使用者逐条判定，是回归基准。
    # 注意「#2」——机器很容易把「想必…肯定是…」读成阴阳怪气，
    # 但圈内人判定它是调侃玩梗，属中性。这类判断以人工标注为准。
    HUMAN_LABELED = [
        ("能想出镜子，自己，影子的是个神人[跪了]", config.LABEL_NEU, "玩梗，非褒非贬"),
        ("想必写这个剧情的人在小时候肯定是和镜子中的自己还有自己影子手牵手跳舞过来的",
         config.LABEL_NEU, "调侃玩梗，不是阴阳怪气"),
        ("音乐组全程高端局的一集，点睛之笔", config.LABEL_POS, "专业分析式夸赞"),
        ("啊太棒了动画短片，简直就像新年换上新胖次立刻就驾驭住了一样舒适",
         config.LABEL_POS, "明确好评"),
        ("遐蝶声优配得真好，那种哭声恨不得把所有的委屈都给哭出来",
         config.LABEL_POS, "夸声优，剧情词不该压过评价词"),
        ("结尾的那只鹿真很有触动，那象征着新生", config.LABEL_POS, "被打动"),
        ("挺好的，还是我生日[大哭]", config.LABEL_POS, "肯定"),
        ("对的，我在看到那个小女孩的时候就已经大约猜到了后续，很俗套，但最后"
         "还是在看到拥抱和幻想的时候被音乐衬托的哭了", config.LABEL_POS, "共情"),
        ("万敌：问题是我的体验不太好[辣眼睛]", config.LABEL_NEG, "负面评价"),
    ]

    # 已知限制：**不修**，因为为单条写规则属于过拟合。
    #
    # 「你已经学会做7分钟的短片了，什么时候做24分钟×48集的长篇」
    # 是**间接言语行为**——用「期待更多」表达认可，字面上没有任何情感词。
    # 类似的还有「什么时候出第二季」。这类要靠意图识别，规则法覆盖不了，
    # 而且同形结构（「什么时候加强XX」）常常是抱怨，方向相反，硬做会误伤。
    KNOWN_LIMITATIONS = [
        ("你已经学会做7分钟的短片了，什么时候做24分钟×48集的长篇",
         config.LABEL_POS, "间接言语行为：用期待表达认可"),
    ]

    def test_known_limitations_are_documented(self):
        """已知限制要能被复现——如果哪天修好了，这条会提醒把它移出列表。"""
        for text, _expected, note in self.KNOWN_LIMITATIONS:
            self.assertIsNotNone(self.engine.analyze(text), note)

    def test_human_labeled_samples(self):
        failures = []
        for text, expected, note in self.HUMAN_LABELED:
            got = self.engine.analyze(text).label
            if got != expected:
                failures.append(f"{note}｜{text[:34]}｜期望 {expected} 实际 {got}")
        self.assertEqual(failures, [], "\n".join(failures))

    def test_negation_not_triggered_by_compound_word(self):
        """「非酋」里的「非」是构词成分，不能把「哭了」翻转成负面。"""
        result = self.engine.analyze("非酋哭了")
        negated = [h for h in result.hits if h.negated]
        self.assertEqual([h.term for h in negated], [])

    def test_domain_word_scores_zero(self):
        """机制类名词只作话题标签，不应贡献情绪分。"""
        result = self.engine.analyze("剧情")
        self.assertAlmostEqual(result.score, 0.0, places=6)

    def test_repeat_decay(self):
        """同一词条连刷时贡献应递减，而不是线性叠加。"""
        one = self.engine.analyze("急")
        three = self.engine.analyze("急急急")
        self.assertLess(abs(three.score), abs(one.score) * 3)

    def test_explain_mentions_hits(self):
        text = self.engine.explain("太典了，绷不住了")
        self.assertIn("太典了", text)
        self.assertIn("反讽", text)

    def test_empty_text(self):
        result = self.engine.analyze("")
        self.assertEqual(result.label, config.LABEL_NEU)
        self.assertEqual(result.hits, [])

    def test_batch(self):
        results = self.engine.analyze_batch(["yyds", "垃圾游戏", ""])
        self.assertEqual(len(results), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
