"""隔离档案中核对作品、系列的局部响应和重新载入的结果。"""
from pathlib import Path
from unittest.mock import patch

import test_core as core

server = core.server


class TestCatalog(core.ServerCase):
    def setUp(self):
        super().setUp()
        lib = server.default_library()
        lib["works"] = [
            dict(core.sample_work("a"), seriesLinks=[{"id": "s", "role": "side", "required": False},
                                                   {"id": "t", "role": "main"}],
                 userFields=[{"key": "自填", "value": "旧值"}], extra="保留"),
            dict(core.sample_work("b"), seriesLinks=[{"id": "s"}]),
        ]
        lib["series"] = [{"id": "s", "name": "甲", "memberOrder": ["a", "b"], "cover": "covers/old.jpg"},
                         {"id": "t", "name": "乙", "memberOrder": ["a"]}]
        server.write_library(lib)
        self.main = Path(server.LIB_PATH)

    def request(self, method, path, body=None):
        status, result = core.http_json(method, "/api/" + path, body)
        self.assertEqual(status, 200, result)
        return result

    def test_work_side_membership_and_deletion_update_order_and_undo(self):
        for method, route, payload in (("POST", "works/a/series", {"links": [{"id": "t"}]}),
                                       ("PATCH", "works/a", {"seriesLinks": [{"id": "t"}]}),
                                       ("DELETE", "works/a", None)):
            with self.subTest(method=method):
                result = self.request(method, route, payload)
                view = self.request("GET", "bootstrap")
                first, second = view["series"]
                self.assertEqual(first["memberOrder"], ["b"])
                self.assertEqual(second["memberOrder"], [] if method == "DELETE" else ["a"])
                self.assertEqual(result["relatedSeries"], view["series"])
                self.request("POST", "undo")
                restored = self.request("GET", "bootstrap")
                self.assertEqual(restored["series"][0]["memberOrder"], ["a", "b"])
                self.assertFalse(restored["works"][0]["seriesLinks"][0]["required"])

    def test_create_with_null_first_content_updates_related_series_and_undo(self):
        created = self.request("POST", "works", {
            "title": "旧表单", "firstExperience": {"status": "planned", "content": None},
            "seriesLinks": [{"id": "s"}],
        })
        current = self.request("GET", "bootstrap")
        self.assertEqual(created["work"]["experiences"][0]["content"], "")
        self.assertEqual(created["revision"], current["revision"])
        self.assertEqual(created["relatedSeries"], current["series"][:1])
        self.assertEqual(current["series"][0]["memberOrder"], ["a", "b", created["work"]["id"]])
        self.request("POST", "undo")
        self.assertEqual(server.load_library()["series"][0]["memberOrder"], ["a", "b"])

    def test_only_existing_members_join_order_and_first_link_wins(self):
        self.request("POST", "series/t/members", {"workIds": ["missing", "b", "b"]})
        result = self.request("PATCH", "works/b", {"seriesLinks": [
            {"id": "t", "role": "side", "required": False}, {"id": "t", "role": "main"}]})
        self.assertEqual(result["work"]["seriesLinks"], [{"id": "t", "role": "side", "required": False}])
        view = self.request("GET", "bootstrap")
        self.assertEqual(view["series"][1]["memberOrder"], ["a", "b"])
        self.assertEqual(result["relatedSeries"], view["series"])
        self.assertEqual(view["series"][1]["members"][1]["role"], "side")

    def test_failed_series_cover_and_explicit_empty_user_fields(self):
        with patch.object(server, "save_cover", return_value=None):
            saved = self.request("PATCH", "series/s", {"cover": "https://example.org/cover.jpg", "name": "改名"})
        self.assertEqual(saved["series"]["cover"], "covers/old.jpg")
        self.assertEqual(saved["series"]["name"], "改名")
        work = self.request("PATCH", "works/a", {"userFields": []})["work"]
        self.assertEqual(work["userFields"], [])
        self.assertEqual(work["extra"], "保留")
        self.request("POST", "undo")
        self.assertEqual(server.load_library()["works"][0]["userFields"][0]["value"], "旧值")

    def test_tmdb_merges_legacy_numeric_year_and_retains_private_records(self):
        lib = server.load_library()
        work = lib["works"][0]
        work.update(category="movie", year=2018, infobox=[{"key": "私有", "value": "备注", "extra": 3}])
        server.write_library(lib)
        film = {"title": "影片", "year": "2025", "summary": "新简介",
                "source": {"name": "tmdb", "url": "https://www.themoviedb.org/movie/122"}}
        for mode, year in (("merge", "2018"), ("overwrite", "2025")):
            saved = self.request("POST", "tmdb/import", {"json": film, "targetId": "a", "mode": mode})["work"]
            self.assertEqual(saved["year"], year)
            self.assertEqual(saved["summary"], "新简介")
            self.assertEqual(saved["infobox"][0]["extra"], 3)
            self.assertEqual(saved["rating"], 8)
            self.assertEqual(saved["seriesLinks"][0]["role"], "side")
            self.assertEqual(saved["userFields"], work["userFields"])

    def test_shared_rating_and_experience_history_and_stale_delete(self):
        for path, key, status in (("works/a", "work", "active"), ("series/t", "series", "")):
            with self.subTest(path=path):
                result = self.request("POST", path + "/rating", {"score": "0", "reason": " 归零 "})[key]
                self.assertEqual(result["ratingHistory"][-1]["reason"], "归零")
                before = self.main.read_bytes()
                self.assertFalse(self.request("POST", path + "/rating", {"score": 0})["ok"])
                self.assertEqual(before, self.main.read_bytes())
                saved = self.request("POST", path + "/experience", {"date": "2024/2/29", "content": " 一条 "})
                record = saved[key]["experiences"][-1]
                self.assertEqual((record["date"], record["content"], record["status"]), ("2024-02-29", "一条", status))
                url = path + "/experience/" + record["id"]
                self.request("DELETE", url)
                before = self.main.read_bytes()
                history = server.write_snapshots()
                self.assertEqual(core.http_json("DELETE", "/api/" + url)[0], 404)
                self.assertEqual(before, self.main.read_bytes())
                self.assertEqual(history, server.write_snapshots())
                self.request("POST", "undo")
                collection, ident = path.split("/")
                owner = next(item for item in server.load_library()[collection] if item["id"] == ident)
                self.assertEqual(owner["experiences"][-1], record)

    def test_grouped_import_fills_later_fields_once_and_keeps_first_matching_work(self):
        rows = "标题,分类,原名,年份,评分,经历日期,经历内容\n测试作品,出版书,,,,2021,一\n测试作品,出版书,原名,2019,7,2022,二"
        result = self.request("POST", "import-records", {"text": rows})
        self.assertEqual((result["created"], result["updated"], result["experiences"]), (0, 1, 2))
        first, second = server.load_library()["works"]
        self.assertEqual((first["originalTitle"], first["year"], first["rating"]), ("原名", "2019", 8))
        self.assertEqual(second["experiences"], [])
        before = self.main.read_bytes()
        self.assertEqual(self.request("POST", "import-records", {"text": rows})["updated"], 0)
        self.assertEqual(self.main.read_bytes(), before)
        self.assertEqual(len(server.write_snapshots()), 1)

    def test_legacy_null_content_with_date_and_json_tags_round_trip(self):
        for path, key in (("works/a", "work"), ("series/s", "series")):
            with self.subTest(path=path):
                saved = self.request("POST", path + "/experience", {"date": "2026-01-02", "content": None})
                self.assertEqual(saved[key]["experiences"][-1]["content"], "")
        result = self.request("POST", "import-records", {"text": '[{"title":"新记录","tags":"悬疑， 推理"}]'})
        self.assertEqual(result["created"], 1)
        current = server.load_library()
        self.assertEqual(current["works"][-1]["tags"], ["悬疑", "推理"])
        server.validate_backup(current)
        before = self.main.read_bytes()
        invalid = {"text": '[{"title":"不要写入"},{"title":"无效标签","tags":[1]}]'}
        status, error = core.http_json("POST", "/api/import-records", invalid)
        self.assertEqual(status, 400)
        self.assertIn("标签", error["error"])
        self.assertEqual(self.main.read_bytes(), before)

    def test_invalid_ratings_and_experience_types_are_rejected_before_writing(self):
        before = self.main.read_bytes()
        for path in ("works/a", "series/s"):
            for action, body in (("rating", {"score": True}), ("rating", {"score": "NaN"}),
                                 ("experience", {"content": [1]})):
                self.assertEqual(core.http_json("POST", f"/api/{path}/{action}", body)[0], 400)
        self.assertEqual(self.main.read_bytes(), before)
        self.assertFalse(server.write_snapshots())
