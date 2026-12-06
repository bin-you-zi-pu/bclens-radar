"""wbi 签名与视频标识解析测试。

期望值来自社区文档给出的测试向量，并且本实现的真实请求也已验证可用
（签名后的 ``x/v2/reply/wbi/main`` 返回 ``code=0``）。
"""

from __future__ import annotations

import unittest

from bclens.fetch.bili import av2bv, bv2av, parse_bvid
from bclens.fetch.wbi import (MIXIN_KEY_ENC_TAB, extract_key, get_mixin_key,
                              sign_params)

IMG_KEY = "7cd084941338484aae1ad9425b84077c"
SUB_KEY = "4932caff0ff746eab6f01bf08b70ac45"
EXPECTED_MIXIN = "ea1db124af3c7062474693fa704f4ff8"


class TestWbi(unittest.TestCase):
    def test_enc_tab_length(self):
        self.assertEqual(len(MIXIN_KEY_ENC_TAB), 64)
        self.assertEqual(sorted(MIXIN_KEY_ENC_TAB), list(range(64)))

    def test_extract_key(self):
        self.assertEqual(
            extract_key("https://i0.hdslb.com/bfs/wbi/%s.png" % IMG_KEY), IMG_KEY)
        self.assertEqual(extract_key(""), "")

    def test_mixin_key(self):
        self.assertEqual(get_mixin_key(IMG_KEY, SUB_KEY), EXPECTED_MIXIN)

    def test_sign_params_format(self):
        query = sign_params({"foo": "114", "bar": "514", "zab": 1919810},
                            IMG_KEY, SUB_KEY, wts=1702204169)
        self.assertIn("w_rid=", query)
        self.assertIn("wts=1702204169", query)
        # 参数必须按 key 升序拼接
        self.assertTrue(query.startswith("bar=514&foo=114&wts=1702204169&zab=1919810"))

    def test_sign_params_stable(self):
        """固定 wts 时签名必须可复现（否则服务端会判签名错误）。"""
        a = sign_params({"oid": 1, "type": 1}, IMG_KEY, SUB_KEY, wts=1700000000)
        b = sign_params({"type": 1, "oid": 1}, IMG_KEY, SUB_KEY, wts=1700000000)
        self.assertEqual(a, b)

    def test_sign_strips_special_chars(self):
        """值里的 !'()* 必须被剔除后再签名。"""
        query = sign_params({"q": "a!b'c(d)e*f"}, IMG_KEY, SUB_KEY, wts=1)
        self.assertIn("q=abcdef", query)

    def test_sign_encodes_space_as_percent20(self):
        """空格必须编码为 %20 而不是 +（服务端按 encodeURIComponent 校验）。"""
        query = sign_params({"q": "a b"}, IMG_KEY, SUB_KEY, wts=1)
        self.assertIn("q=a%20b", query)
        self.assertNotIn("a+b", query)


class TestVideoId(unittest.TestCase):
    def test_parse_bvid(self):
        self.assertEqual(parse_bvid("BV1GJ411x7h7"), ("BV1GJ411x7h7", 0))
        self.assertEqual(
            parse_bvid("https://www.bilibili.com/video/BV1GJ411x7h7?p=1&t=3"),
            ("BV1GJ411x7h7", 0))

    def test_parse_av(self):
        self.assertEqual(parse_bvid("av80433022"), ("", 80433022))
        self.assertEqual(parse_bvid("80433022"), ("", 80433022))

    def test_parse_invalid(self):
        with self.assertRaises(ValueError):
            parse_bvid("这不是一个视频标识")

    def test_roundtrip_legacy_id(self):
        """旧区间的 av 号往返换算应当一致（新号段不支持，见函数文档）。"""
        self.assertEqual(bv2av("BV1GJ411x7h7"), 80433022)
        self.assertEqual(av2bv(80433022), "BV1GJ411x7h7")


if __name__ == "__main__":
    unittest.main(verbosity=2)
