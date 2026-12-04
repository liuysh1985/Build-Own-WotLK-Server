"""配置文件静态校验（不需要数据库）。"""

import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

CONFIG = HERE.parent / "config"

REQUIRED_KEYS = ("name", "base", "base_pk", "locale_pk", "locale_column", "columns")


class TablesConfigTest(unittest.TestCase):
    def setUp(self):
        self.tables = json.loads((CONFIG / "tables.json").read_text(encoding="utf-8"))["tables"]

    def test_required_fields(self):
        for t in self.tables:
            for key in REQUIRED_KEYS:
                self.assertIn(key, t, "%s 缺字段 %s" % (t.get("name"), key))

    def test_unique_names(self):
        names = [t["name"] for t in self.tables]
        self.assertEqual(len(names), len(set(names)))

    def test_pk_matches_columns(self):
        for t in self.tables:
            self.assertEqual(
                len(t["base_pk"]), len(t["locale_pk"]),
                "%s 的主键列数不一致" % t["name"],
            )
            self.assertTrue(t["columns"], "%s 没有列映射" % t["name"])

    def test_locale_column_not_in_columns(self):
        for t in self.tables:
            self.assertNotIn(t["locale_column"], t["columns"])

    def test_reachable_only_for_text_tables(self):
        allowed = {"npc_text_locale", "creature_text_locale", "gossip_menu_option_locale"}
        for t in self.tables:
            if t.get("reachable"):
                self.assertIn(t["name"], allowed, "%s 不该配 reachable" % t["name"])


class GlossaryTest(unittest.TestCase):
    def _load(self, name):
        pairs = []
        for raw in (CONFIG / name).read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "\t" not in line:
                continue
            en, zh = line.split("\t", 1)
            pairs.append((en.strip(), zh.strip()))
        return pairs

    def test_both_locales_have_glossary(self):
        for name in ("glossary.en-zhCN.tsv", "glossary.en-zhTW.tsv"):
            pairs = self._load(name)
            self.assertGreater(len(pairs), 50, name)
            keys = [en for en, _ in pairs]
            self.assertEqual(len(keys), len(set(keys)), "%s 有重复英文键" % name)

    def test_zhtw_glossary_has_no_simplified_terms(self):
        simplified = set("贼灵兽萨玛尔乌苏兰诺")
        for en, zh in self._load("glossary.en-zhTW.tsv"):
            hits = simplified.intersection(zh)
            self.assertFalse(hits, "zhTW 术语含简体字 %s：%s=%s" % (hits, en, zh))


if __name__ == "__main__":
    unittest.main()
