"""仅使用合成的公开字段测试豆瓣游戏离线预览，不依赖服务和站点。"""
import unittest
from unittest.mock import patch

from archive_core import provenance
from archive_core.douban_game import parse


class DoubanGameTests(unittest.TestCase):
    def test_public_template_to_game_draft(self):
        raw = """标题：星海：远征
原名: Voyage: Beyond
豆瓣游戏 ID：9007199254740993
平台： PC / Switch 2
游戏类型：策略
版本：重制版
开发商：合成工坊
发行商：测试发行
发售日：2028-02-29
豆瓣评分（10分制）：8.4
评分人数：125
简介：故事始于：星港。"""
        with patch("socket.socket", side_effect=AssertionError("离线预览不应联网")):
            draft = parse(raw.replace("\n", "\r\n"))
        self.assertEqual(draft["category"], "game")
        self.assertEqual(draft["title"], "星海：远征")
        self.assertEqual(draft["originalTitle"], "Voyage: Beyond")
        self.assertEqual(draft["source"], {"name": "douban_game", "label": "豆瓣游戏",
                                          "type": "game", "id": "9007199254740993", "via": "import"})
        self.assertEqual(draft["year"], "2028")
        self.assertEqual(draft["summary"], "故事始于：星港。")
        self.assertEqual({row["key"]: row["value"] for row in draft["infobox"]}, {
            "平台": "PC / Switch 2", "游戏类型": "策略", "版本": "重制版",
            "开发商": "合成工坊", "发行商": "测试发行", "发行日期": "2028-02-29"})
        self.assertEqual(draft["ratingRef"], 8.4)
        self.assertEqual(draft["ratingMeta"], {"source": "豆瓣游戏", "total": 125})
        for key in ("rating", "ratingHistory", "status", "experiences", "cover", "coverUrl", "url"):
            self.assertNotIn(key, draft)

    def test_optional_fields_do_not_create_identity_or_rating(self):
        draft = parse("标题：星海\n原名：\n豆瓣游戏ID：\n平台：\n发售日：\n豆瓣评分（10分制）：\n评分人数：\n简介：")
        self.assertNotIn("id", draft["source"])
        self.assertNotIn("url", draft["source"])
        self.assertNotIn("ratingRef", draft)
        self.assertNotIn("ratingMeta", draft)
        self.assertEqual(draft["infobox"], [])
        self.assertEqual(draft["year"], "")

    def test_explicit_id_is_separate_from_steam_and_bangumi(self):
        raw = "标题：星海\n豆瓣游戏ID：8765\n豆瓣评分：8.4/10"
        draft = parse(raw)
        work = provenance.record_edit(None, {**draft, "id": "work1"}, draft)
        self.assertEqual(provenance.active_identity(work, "douban_game"), ("game", "8765"))
        data, warning = provenance.display(work)
        self.assertFalse(warning)
        self.assertEqual(data["fields"]["ratingRef"]["origin"], "豆瓣游戏")
        self.assertEqual(data["fields"]["ratingRef"]["via"], "import")
        other = {"id": "work2", "category": "game", "title": "星海"}
        for provider in ("steam", "bangumi"):
            candidate = {**other, "source": {"name": provider, "id": "8765"}}
            provenance.ensure_unique({"works": [work]}, candidate)
        with self.assertRaises(provenance.Conflict):
            provenance.ensure_unique({"works": [work]}, {**other, "source": draft["source"]})
        loose = parse("标题：星海")
        unbound = provenance.record_edit(None, {**other, **loose}, loose)
        self.assertIsNone(provenance.active_identity(unbound, "douban_game"))
        self.assertEqual(unbound["provenance"]["refs"], {})
        provenance.ensure_unique({"works": [work]}, unbound)

    def test_release_is_not_an_invented_date_or_personal_status(self):
        for release, year in (("2027年", "2027"), ("2028年2月29日", "2028"), ("预计 2027 年", ""),
                              ("待定", ""), ("PC 2025 / Switch 2 2027", "")):
            with self.subTest(release=release):
                draft = parse("标题：星海\n发售日：" + release)
                self.assertEqual(draft["infobox"], [{"key": "发行日期", "value": release}])
                self.assertEqual(draft["year"], year)
                self.assertNotIn("status", draft)

    def test_score_requires_scale_and_never_fabricates_votes(self):
        draft = parse("标题：星海\n豆瓣评分：10/10")
        self.assertEqual(draft["ratingRef"], 10)
        self.assertEqual(draft["ratingMeta"], {"source": "豆瓣游戏"})
        for line in ("豆瓣评分：暂无评分", "豆瓣评分（10分制）：8.4\n评分人数：0", "评分人数：123"):
            with self.subTest(line=line):
                draft = parse("标题：星海\n" + line)
                self.assertNotIn("ratingRef", draft)
                self.assertNotIn("ratingMeta", draft)

    def test_only_expected_public_fields_accepted(self):
        for line in ("标题：重复", "个人评分：9", "玩过：是", "来源：steam", "类型：movie", "ID：10",
                     "豆瓣游戏ID：0", "豆瓣游戏ID：1.5", "豆瓣游戏ID：-1", "豆瓣游戏ID：001",
                     "豆瓣评分：8.4", "豆瓣评分：5/5", "豆瓣评分：11/10", "豆瓣评分（10分制）：NaN",
                     "评分人数：1.1", "发行日期：2027-02-29", "发售日：2027\n发行日期：2028",
                     "简介：<img src='x'>", "简介：https://example.invalid/", "简介：\ud800",
                     "封面：x", "Cookie：test-only", "文字片段"):
            with self.subTest(line=line), self.assertRaises(ValueError) as error:
                parse("标题：星海\n" + line)
            self.assertNotIn("test-only", str(error.exception))

    def test_empty_invalid_or_oversized_input(self):
        for raw in (None, 42, {}, [], "", "标题：  ", "原名：仅原名", "标题：" + "甲" * 501,
                    "标题：星海\n简介：" + "甲" * 16000, '{"title":"星海"}'):
            with self.subTest(kind=type(raw)), self.assertRaises(ValueError):
                parse(raw)
