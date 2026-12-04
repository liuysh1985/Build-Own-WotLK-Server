"""术语表与单趟替换的回归测试。

运行：
    python3 -m unittest discover -s tools/locale/tests -v
"""

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from lib.opencc import OpenCC, load_terms  # noqa: E402

CONFIG = HERE.parent / "config"


def make_opencc():
    """不走 opencc 二进制：假设输入已是繁体，只测术语覆盖逻辑。"""
    oc = OpenCC(CONFIG)
    oc.convert_many = lambda texts, direction="s2tw": list(texts)
    return oc


class TermsFileTest(unittest.TestCase):
    def test_no_duplicate_keys(self):
        seen = {}
        for src, dst in load_terms(CONFIG):
            self.assertNotEqual(src, dst, "术语两侧相同：%s" % src)
            self.assertNotIn(src, seen, "重复的术语键：%s" % src)
            seen[src] = dst

    def test_terms_are_not_empty(self):
        self.assertGreater(len(load_terms(CONFIG)), 50)


class SinglePassTest(unittest.TestCase):
    def test_no_chained_replacement(self):
        # 侏儒 -> 地精，地精 -> 哥布林；单趟替换后不应该变成两个哥布林
        oc = make_opencc()
        self.assertEqual(oc._apply_terms("侏儒和地精"), "地精和哥布林")

    def test_longest_match_wins(self):
        # 长词「亡灵天灾」先匹配，不会被「亡灵」抢走
        oc = make_opencc()
        self.assertEqual(oc._apply_terms("亡灵天灾"), "天譴軍團")
        self.assertEqual(oc._apply_terms("亡灵"), "不死族")

    def test_unknown_text_untouched(self):
        oc = make_opencc()
        text = "这并不是术语表里的内容"
        self.assertEqual(oc._apply_terms(text), text)

    def test_empty(self):
        oc = make_opencc()
        self.assertEqual(oc._apply_terms(""), "")


if __name__ == "__main__":
    unittest.main()
