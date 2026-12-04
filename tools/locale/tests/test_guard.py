# -*- coding: utf-8 -*-
"""guard.validate 的简体字泄漏检测（no_simplified）回归测试。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lib import guard  # noqa: E402


class TestSimplifiedGuard(unittest.TestCase):
    def test_traditional_text_passes(self):
        """纯繁体/两岸同形文本不得误报。"""
        cases = [
            "這座小雕像裡一定藏了個暗格……",
            "血色十字軍護胸",
            "你身上有天譴軍團的印記。",
            "看起來你必須馬上趕到棘齒城，然後告訴斯布特瓦夫我弄壞了這臺機器。",
            "南海鎮傳令官死亡。",
        ]
        for text in cases:
            ok, reasons = guard.validate("en source", text, no_simplified=True)
            self.assertTrue(ok, "%r 误报：%s" % (text, reasons))

    def test_simplified_chars_fail(self):
        """简体专用字必须被拦下。"""
        cases = [
            ("你敢傷害索爾里森皇帝试试！", "试"),
            ("随你便，我看你也没那麼餓。", "随"),
            ("天灾军团入侵", "灾" ),
        ]
        for text, _ in cases:
            ok, reasons = guard.validate("en source", text, no_simplified=True)
            self.assertFalse(ok, "%r 应被拦截" % text)
            self.assertTrue(
                any(r.startswith("simplified_chars=") for r in reasons),
                "%r reasons=%s" % (text, reasons),
            )

    def test_flag_off_by_default(self):
        """不传 no_simplified 时行为不变（zhCN 目标不受影响）。"""
        ok, reasons = guard.validate("en source", "你敢傷害索爾里森皇帝试试！")
        self.assertTrue(ok, reasons)

    def test_no_false_positive_chars(self):
        """字符集里不得包含 s2twp 转换后不变的字符（两岸同形字）。"""
        from lib.opencc import OpenCC

        oc = OpenCC(Path(__file__).resolve().parent.parent / "config")
        for ch in guard.SIMPLIFIED_ONLY_CHARS:
            self.assertNotEqual(
                oc.s2tw(ch), ch, "字符 %r 两岸同形，不应在简体专用字集里" % ch
            )


if __name__ == "__main__":
    unittest.main()


class TestJunkFilter(unittest.TestCase):
    def test_junk_name_detected(self):
        cases = [
            "NPC Equip 10006", "Chows Blade of DOOM! (Test)", "Spawn Test One",
            "Doodad_GeneralChairLoEnd27", "AuctionNode", "[UNUSED] Josh Test",
            "Waypoint (Only GM can see it)", "zzOLD", "Fast Test Dagger",
            "<TEST> HEY MISTER WILSON!", "<UNUSED>",
        ]
        for c in cases:
            self.assertTrue(guard.is_junk(c, kind="name"), "应识别为垃圾：%r" % c)

    def test_real_items_not_junk(self):
        cases = [
            "Wishbringer", "Bloodcurse Shroud", "Ironforge Main Gate",
            "Testament of Knowledge", "Latest News",
            "Protest Testimony", "Contest Winner's Medallion",
        ]
        for c in cases:
            self.assertFalse(guard.is_junk(c, kind="name"), "误判为垃圾：%r" % c)

    def test_prose_with_test_word_not_junk(self):
        """任务正文里出现 test 这个普通单词不是垃圾。"""
        cases = [
            "You are learning, $c.  Let us test your skills with the mature.",
            "Now I'm going to up the stakes on you and truly test your skills.",
            "Dwarves aiding the humans?  Damn those filthy little beasts.",
        ]
        for c in cases:
            self.assertFalse(guard.is_junk(c, kind="prose"), "误判为垃圾：%r" % c)

    def test_prose_explicit_markers_junk(self):
        cases = ["<TEST> something", "<UNUSED>", "NPC Equip 5"]
        for c in cases:
            self.assertTrue(guard.is_junk(c, kind="prose"), "应识别为垃圾：%r" % c)
