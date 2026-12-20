"""隔离档案中核对作品、系列的局部响应和重新载入的结果。"""
import io
import json
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

import test_core as core
from archive_core import provenance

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

    def bundle(self):
        entry = dict(op='append_experience', targetWorkId='a', date='2026-01-02', status='completed', content='重温')
        return dict(protocolVersion=1, type='operation_bundle', baseRevision=server.library_revision(), operations=[
            dict(op='create_work', work=dict(category='movie', title='新作', seriesLinks=[{'id': 's'}],
                 refs=[dict(provider='tmdb', kind='season', id='82765:7')])), entry,
            dict(op='set_rating', targetWorkId='a', score=9), entry, dict(entry, targetWorkId='missing')])

    def test_T10_operations_preview_without_writes(self):
        bundle = self.bundle()
        lib = server.load_library()
        with patch.object(server, 'save_cover', side_effect=AssertionError('禁止下载')):
            result = server.plan_assistant(lib, bundle)
        self.assertEqual([i['state'] for i in result['items']], ['created','updated','updated','duplicate','failed'])
        self.assertEqual(server.library_revision(), bundle['baseRevision'])
        self.assertEqual(lib['series'][0]['memberOrder'][-1], lib['works'][-1]['id'])
        self.assertEqual(provenance.active_identity(lib['works'][-1], 'tmdb'), ('season', '82765:7'))
        self.assertEqual(len(server.load_library()['works']), 2)

    def test_muse_conflicts_invalid_fields_and_unsupported_actions(self):
        bundle = self.bundle()
        bundle['operations'] = [dict(op='create_work', work=dict(category='book', title='测试作品')),
                                dict(op='delete', targetWorkId='a'),
                                dict(op='create_work', work=dict(category='book', title='B', coverUrl='file:///')),
                                dict(op='set_rating', targetWorkId='a', score=True)]
        result = server.plan_assistant(server.load_library(), bundle)
        self.assertEqual((result['changed'], result['failed'], result['skipped']), (False, 3, 1))
        self.assertEqual(result['items'][0]['state'], 'conflict')

    def test_T11_stale_preview_and_cancel_cannot_apply(self):
        original = self.main.read_bytes()
        bundle = self.bundle()
        p = self.request('POST', 'assistant/preview', {'bundle': bundle})
        self.assertEqual(self.main.read_bytes(), original)
        self.request('POST', 'assistant/cancel', p)
        self.assertEqual(core.http_json('POST', '/api/assistant/apply', p)[0], 409)
        self.assertEqual(self.main.read_bytes(), original)
        p = self.request('POST', 'assistant/preview', {'bundle': bundle})
        server.write_library(server.load_library())
        self.assertEqual(core.http_json('POST', '/api/assistant/apply', p)[0], 409)
        self.assertEqual(core.http_json('POST', '/api/assistant/preview', {'bundle': bundle})[0], 409)
        self.assertEqual(len(server.load_library()['works']), 2)

    def test_T12_repeat_after_explicit_repreview_is_noop(self):
        bundle = self.bundle()
        p = self.request('POST', 'assistant/preview', {'bundle': bundle})
        result = self.request('POST', 'assistant/apply', p)
        p = self.request('POST', 'assistant/preview', {'bundle': bundle, 'repreviewRevision': result['revision']})
        second = self.request('POST', 'assistant/apply', p)
        self.assertEqual(second['revision'], result['revision'])
        self.assertEqual([i['state'] for i in second['items']], ['matched','duplicate','duplicate','duplicate','failed'])
        lib = server.load_library()
        self.assertEqual(len(lib['works']), 3)
        self.assertEqual(len(lib['works'][0]['experiences']), 1)
        self.assertEqual(len(lib['works'][0]['ratingHistory']), 1)

    def test_T13_partial_success_report_and_undo(self):
        p = self.request('POST', 'assistant/preview', {'bundle': self.bundle()})
        self.assertEqual(p['baseRevision'], server.library_revision())
        p['items'] = []  # 不能由前端替换预览计划
        result = self.request('POST', 'assistant/apply', p)
        self.assertEqual([result[k] for k in ('created','updated','skipped','failed')], [1,2,1,1])
        self.assertEqual(result['revision'], server.library_revision())
        self.assertIn('不存在', result['items'][-1]['reason'])
        self.assertTrue(all(i['reason'] for i in result['items']))
        self.request('POST', 'undo', {})
        self.assertEqual(len(server.load_library()['works']), 2)

    def test_muse_files_not_accepted_as_backup_or_old_records(self):
        snapshot = self.request('GET', 'assistant/mirror')
        for path, body in [('import', dict(data=snapshot, mode='replace')), ('import-records', dict(text=json.dumps(snapshot)))]:
            self.assertEqual(core.http_json('POST', '/api/' + path, body)[0], 400)
        self.assertEqual(snapshot['revision'], server.library_revision())

    def test_doctor_y_search_resolve_preview_apply_repeat(self):
        from test_tmdb_api import DoctorYClient
        client = DoctorYClient(core.TMP)
        with patch.object(server, '_tmdb_client', client):
            query = dict(category='movie', source='tmdb', keyword='Doctor Y')
            ref = self.request('POST', 'search', query)['items'][0]['ref']
            draft = self.request('POST', 'resolve', dict(query, ref=ref))['draft']
            body = dict(apiPreviewId=draft['apiPreviewId'], seasonBatch=True)
            for index in range(2):
                p = self.request('POST', 'tmdb/preview', body)
                self.assertEqual(len(p['seasons']['rows']), 7)
                self.assertEqual(sum(bool(r['match']) for r in p['seasons']['rows']), index * 7)
                body.update(baseRevision=p['baseRevision'], seasonPreviewId=p['seasonPreviewId'])
                with patch.object(server, 'save_cover', side_effect=AssertionError('fixture 不下载')):
                    result = self.request('POST', 'tmdb/import', body)
                self.assertEqual(result['changed'], index == 0)
                self.assertEqual(len(server.load_library()['works']), 9)
                self.assertEqual(core.http_json('POST', '/api/tmdb/import', body)[0], 409)

    def test_season_identity_resolves_directly_and_matches(self):
        from test_tmdb_api import DoctorYClient
        with patch.object(server, '_tmdb_client', DoctorYClient(core.TMP)):
            ref = dict(source='tmdb', kind='season', id='82765:7')
            draft = self.request('POST', 'resolve', dict(source='tmdb', category='movie', ref=ref))['draft']
            self.assertEqual(draft['source']['id'], ref['id'])
            self.assertEqual(draft['title'], 'Doctor Y 第7季')
            p = self.request('POST', 'tmdb/preview', dict(apiPreviewId=draft['apiPreviewId']))
            self.assertEqual(p['identity'], {'id': '82765:7', 'type': 'season'})

    def test_disagreeing_ratings_do_not_replay_history(self):
        bundle = self.bundle()
        op = bundle['operations'][2]
        bundle['operations'] = [op, dict(op, score=6), op]
        lib = server.load_library()
        for _ in range(2):
            result = server.plan_assistant(lib, bundle)
            self.assertEqual(result['items'][1]['state'], 'conflict')
        self.assertEqual(len(lib['works'][0]['ratingHistory']), 1)
        self.assertFalse(result['changed'])

    def test_T08_mirror_is_readonly_and_whitelisted(self):
        lib = server.load_library()
        lib['works'][0].update(bgm={'url': 'private.mp3'}, cover='private.jpg',
                              creators=[{'name': '甲', 'photo': 'private.png'}],
                              source={'name': 'tmdb', 'type': 'season', 'id': '82765:7'},
                              summary=r'C:\private\notes', experiences=[dict(date='2024-01-01', status='active',
                              content='文'*180, imageUrls=['private.jpg'])])
        server.write_library(lib)
        before = server.library_revision()
        r = self.request('GET', 'assistant/mirror')
        self.assertEqual(before, server.library_revision())
        self.assertEqual(r['revision'], before)
        self.assertTrue(r['complete'])
        self.assertEqual(r['works'][0]['refs'][0]['id'], '82765:7')
        self.assertEqual(len(r['works'][0]['experiences'][0]['content']), 120)
        for key in ('private', 'settings', 'imageUrls', 'cover', 'bgm', 'userFields', 'ratingHistory'):
            self.assertNotIn(key, json.dumps(r))

    def test_T09_invalid_snapshot_never_replaces_previous(self):
        from archive_core.assistant_exchange import validate_mirror
        old = self.request('GET', 'assistant/mirror')
        current = old
        for bad in ('{', dict(old, protocolVersion=2), dict(old, complete=False), dict(old, works=[{}])):
            with self.assertRaises(ValueError):
                current = validate_mirror(bad)
            self.assertIs(current, old)
        self.assertEqual(validate_mirror(json.dumps(old)), old)

    def test_create_compares_final_values_and_manual_locks_preserve_origin(self):
        source = {"name": "bangumi", "id": "101"}
        draft = {"title": "原题", "summary": "站点简介", "source": source,
                 "year": 2024, "coverUrl": "https://bgm.tv/old.jpg"}
        with patch.object(server, "save_cover", return_value="covers/other.jpg"):
            work = server.normalize_work(dict(draft, title="自定标题", year="2024", originalDraft=draft,
                                              coverUrl="https://bgm.tv/new.jpg", provenance={"v": 999}))
        marks = work["provenance"]["fields"]
        self.assertTrue(marks["title"]["locked"])
        self.assertEqual(marks["cover"]["via"], "manual")
        self.assertEqual(marks["year"]["via"], "api")
        self.assertNotIn("originalDraft", work)
        changed = server.normalize_work({"summary": "站点简介", "lockFields": ["summary"]}, existing=work)
        self.assertEqual(changed["provenance"]["fields"]["summary"], {**marks["summary"], "locked": True})
        self.assertNotIn("locked", marks["summary"])
        cleared = server.normalize_work({"summary": ""}, existing=changed)
        diff = provenance.preview(cleared, draft, "r1")
        row = next(field for field in diff["fields"] if field["key"] == "summary")
        self.assertTrue(row["locked"])
        self.assertFalse(row["selected"])

    def test_preview_is_read_only_and_bound_to_work_revision_and_allowed_fields(self):
        work = server.load_library()["works"][0]
        draft = {"title": "外部标题", "summary": "新简介", "coverUrl": "https://bgm.tv/image.jpg",
                 "rating": 1, "userFields": [], "source": {"name": "bangumi", "id": "3"}}
        before = self.main.read_bytes()
        result = provenance.preview(work, draft, "r1")
        rows = {item["key"]: item for item in result["fields"]}
        self.assertEqual(set(rows), {"title", "summary", "cover"})
        self.assertEqual(rows["title"]["currentSource"], "未记录")
        self.assertFalse(rows["title"]["selected"])
        self.assertTrue(rows["summary"]["selected"])
        request = {"previewId": result["previewId"], "baseRevision": "r1", "fields": ["cover"]}
        download = Mock()
        for target, revision in ((work, "r2"), (dict(work, id="b"), "r1")):
            with self.assertRaises(provenance.Conflict):
                provenance.apply_preview(target, request, revision, download)
        with self.assertRaises(ValueError):
            provenance.apply_preview(work, dict(request, fields=["rating"]), "r1", download)
        with patch.object(provenance.time, "monotonic", return_value=float("inf")):
            with self.assertRaises(provenance.Conflict):
                provenance.apply_preview(work, request, "r1", download)
        download.assert_not_called()
        self.assertEqual(self.main.read_bytes(), before)
        self.assertEqual(server.write_snapshots(), [])

    def test_selected_fields_preserve_failed_cover_and_replace_rating_as_pair(self):
        work = server.normalize_work({"title": "手动", "cover": "covers/old.jpg", "ratingRef": 8,
                                      "ratingMeta": {"votes": 17}, "source": {"name": "bangumi", "id": "9"}})
        work.update(rating=0, ratingHistory=[{"score": 0}], experiences=[{"content": "个人记录"}],
                    userFields=[{"key": "自填", "value": "保留"}], seriesLinks=[{"id": "s"}])
        draft = {"source": {"name": "cinemeta", "id": "tt0000001", "type": "movie"},
                 "title": "新名", "ratingRef": 0, "ratingMeta": {"source": "IMDb"},
                 "coverUrl": "https://images.metahub.space/cover.jpg", "rating": 10, "experiences": []}
        preview = provenance.preview(work, draft, "r1")
        draft["ratingRef"] = 7
        body = {**preview, "fields": ["ratingRef", "cover"]}
        changed, report = provenance.apply_preview(work, body, "r1", Mock(return_value=None))
        self.assertEqual(report["changedFields"], ["ratingRef"])
        self.assertTrue(report["warnings"] and report["bindingsChanged"])
        self.assertEqual((changed["ratingRef"], changed["ratingMeta"]), (0, {"source": "IMDb"}))
        marks = changed["provenance"]["fields"]
        self.assertEqual(marks["ratingRef"]["origin"], "IMDb")
        self.assertEqual(marks["cover"], work["provenance"]["fields"]["cover"])
        for key in ("cover", "title", "rating", "ratingHistory", "experiences", "userFields", "seriesLinks"):
            self.assertEqual(changed[key], work[key])
        self.assertEqual(work["ratingRef"], 8)

    def test_group_selection_keeps_duplicate_keys_and_local_extensions(self):
        existing = [{"key": "地区", "value": "甲"}, {"key": "地区", "value": "乙"},
                    {"key": "日期", "value": "2020", "extra": 9}]
        work = server.normalize_work({"title": "本地", "tags": ["旧标签"], "infobox": existing})
        draft = {"tags": ["新标签"], "aliases": ["别名"], "creators": [{"name": "演员", "role": "主演"}],
                 "infobox": [{"key": "地区", "value": "丙"}, {"key": "日期", "value": "2025"},
                             {"key": "文字", "value": "新"}], "source": {"name": "douban", "id": "1"}}
        preview = provenance.preview(work, draft, "r1")
        self.assertEqual([f["key"] for f in preview["fields"] if f["selected"]], ["aliases", "creators"])
        body = {**preview, "fields": ["aliases", "creators", "infobox"]}
        changed, report = provenance.apply_preview(work, body, "r1", Mock())
        self.assertTrue(report["warnings"])
        self.assertEqual(changed["infobox"], [*existing[:2], dict(existing[2], value="2025"), draft["infobox"][2]])
        self.assertEqual(changed["tags"], ["旧标签"])
        self.assertEqual(changed["aliases"], draft["aliases"])
        self.assertEqual(changed["creators"], draft["creators"])
        self.assertTrue(changed["provenance"]["fields"]["infobox"]["mixed"])

    def test_different_tmdb_types_and_old_client_edits_do_not_share_binding(self):
        movie = {"name": "tmdb", "type": "movie", "id": "101"}
        tv = {**movie, "type": "tv"}
        old = server.normalize_work({"category": "movie", "title": "同名", "summary": "旧简介", "source": movie})
        candidate = {"id": "other", "category": "movie", "title": "同名", "source": tv}
        provenance.ensure_unique({"works": [old]}, candidate)
        with self.assertRaises(provenance.Conflict):
            provenance.ensure_unique({"works": [old]}, {**candidate, "source": movie})
        changed = provenance.adopt(old, {**old, "source": tv, "title": "剧版"}, candidate, via="bookmark")
        self.assertEqual(provenance.active_identity(changed, "tmdb"), ("tv", "101"))
        refs = changed["provenance"]["refs"]
        self.assertFalse(refs[changed["provenance"]["fields"]["summary"]["ref"]]["active"])
        legacy = {**old, "title": "旧程序手改"}
        view = server.work_view(legacy)
        self.assertIn("provenanceWarning", view)
        self.assertNotIn("title", view["provenance"]["fields"])
        self.assertIn("summary", view["provenance"]["fields"])
        legacy["source"] = tv
        self.assertEqual(provenance.active_identity(legacy, "tmdb"), ("tv", "101"))
        self.assertNotIn("provenance", server.work_view(legacy))

    def test_provenance_round_trip_and_optional_metadata_failure(self):
        work = self.request("POST", "works", {"title": "资料", "category": "game",
                                             "source": {"name": "steam", "id": 17}})["work"]
        marks = work["provenance"]
        self.request("PATCH", "works/" + work["id"], {"title": "手填"})
        self.request("POST", "undo")
        self.assertEqual(server.load_library()["works"][-1]["provenance"], marks)
        status, exported = core.http_json("GET", "/api/export")
        self.assertEqual(status, 200)
        self.assertEqual(exported["works"][-1]["provenance"], marks)
        status, raw = core.http("GET", "/api/export?covers=1")
        self.assertEqual(status, 200)
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            self.assertEqual(json.loads(archive.read("library.json"))["works"][-1]["provenance"], marks)
        before, history = self.main.read_bytes(), server.write_snapshots()
        bad = {"v": 1, "refs": {}, "fields": {"title": {"via": "api", "ref": "r1"}}}
        exported["works"][-1]["provenance"] = bad
        status, _ = core.http_json("POST", "/api/import", {"mode": "merge", "data": json.dumps(exported)})
        self.assertEqual(status, 400)
        self.assertEqual((self.main.read_bytes(), server.write_snapshots()), (before, history))
        for data in (bad, {"v": 2, "future": 1}):
            damaged = dict(work, provenance=data)
            server.check_library({"works": [damaged]})
            view = server.work_view(damaged)
            self.assertIn("provenanceWarning", view)
            self.assertNotIn("provenance", view)
            self.assertEqual(server.normalize_work({"title": "新题"}, existing=damaged)["provenance"], data)

    def test_preview_api_writes_once_and_rejects_stale_and_duplicate_binding(self):
        before = self.main.read_bytes()
        rev = server.library_revision()
        draft = {"summary": "来源简介", "title": "站点标题", "rating": 3, "source": {"name": "bangumi", "id": "77"}}
        preview = self.request("POST", "sources/preview", {"id": "a", "draft": draft, "baseRevision": rev})
        body = {"previewId": preview["previewId"], "baseRevision": rev, "fields": []}
        response = self.request("POST", "works/a/refill", body)
        self.assertFalse(response["changed"])
        self.assertEqual(self.main.read_bytes(), before)
        self.assertEqual(server.library_revision(), rev)
        self.assertFalse(server.write_snapshots())
        body.update(fields=["summary"], draft={"summary": "伪造"})
        result = self.request("POST", "works/a/refill", body)
        self.assertEqual(result["changedFields"], ["summary"])
        self.assertEqual(result["work"]["summary"], "来源简介")
        self.assertEqual(result["work"]["title"], "测试作品")
        self.assertEqual(result["work"]["rating"], 8)
        self.assertEqual(result["revision"], server.library_revision())
        self.assertEqual(len(server.write_snapshots()), 1)
        saved = self.main.read_bytes()
        self.assertEqual(core.http_json("POST", "/api/works/a/refill", body)[0], 409)
        other = self.request("POST", "sources/preview", {"id": "b", "draft": draft})
        self.assertEqual(core.http_json("POST", "/api/works/b/refill", dict(other, fields=["summary"]))[0], 409)
        self.assertEqual(self.main.read_bytes(), saved)
        self.assertEqual(self.request("POST", "undo")["remaining"], 0)
        self.assertNotIn("provenance", server.load_library()["works"][0])

    def test_preview_cover_completion_cannot_overwrite_concurrent_change(self):
        draft = {"coverUrl": "https://bgm.tv/new.jpg", "source": {"name": "bangumi", "id": "9"}}
        preview = self.request("POST", "sources/preview", {"id": "a", "draft": draft})

        def concurrent_edit(*args, **kwargs):
            self.rate_during_cover = self.request("POST", "works/a/rating", {"score": 7})
            return "covers/new.jpg"

        with patch.object(server, "save_cover", side_effect=concurrent_edit) as download:
            status, _ = core.http_json("POST", "/api/works/a/refill", dict(preview, fields=["cover"]))
        download.assert_called_once()
        self.assertEqual(status, 409)
        self.assertEqual(self.rate_during_cover["revision"], server.library_revision())
        saved = server.load_library()["works"][0]
        self.assertEqual(saved["rating"], 7)
        self.assertFalse(saved.get("cover"))
        self.assertEqual(len(server.write_snapshots()), 1)

    def test_youshu_applied_fields_and_later_manual_edits_are_distinct(self):
        old = server.normalize_work({"title": "自定书名", "category": "novel"})
        draft = {"source": {"name": "youshu", "id": "125"}, "summary": "书签简介", "tags": ["旧标签"]}
        saved = server.normalize_work(dict(draft, tags=["手写"], originalDraft=draft), existing=old)
        marks = saved["provenance"]["fields"]
        self.assertEqual(provenance.active_identity(saved, "youshu"), ("book", "125"))
        self.assertEqual(marks["summary"]["via"], "bookmark")
        self.assertEqual(marks["tags"]["via"], "manual")
        self.assertTrue(marks["tags"]["locked"])
        changed = server.normalize_work({"summary": "修订"}, existing=saved)
        self.assertTrue(changed["provenance"]["fields"]["summary"]["locked"])

    def test_tmdb_import_protects_manual_title_and_original_source_after_edit(self):
        work = self.request("POST", "works", {"title": "自定题名", "category": "movie"})["work"]
        source = {"name": "tmdb", "url": "https://www.themoviedb.org/movie/98"}
        draft = {"source": source, "title": "资料标题", "summary": "书签简介"}
        result = self.request("POST", "tmdb/import", {"targetId": work["id"], "json": draft, "mode": "overwrite"})
        updated = result["work"]
        self.assertEqual(updated["title"], "自定题名")
        self.assertEqual(updated["summary"], "书签简介")
        self.assertEqual(updated["provenance"]["fields"]["summary"]["via"], "bookmark")
        self.assertEqual(provenance.active_identity(updated, "tmdb"), ("movie", "98"))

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
