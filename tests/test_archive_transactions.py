"""临时档案的提交、快照顺序和失败回退。"""
import base64
import io
import json
import os
import zipfile
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import test_core as core
from test_background_media import png

server = core.server


class TestArchiveTransactions(core.ServerCase):
    def setUp(self):
        super().setUp()
        self.main = Path(server.LIB_PATH)
        self.backups = Path(server.BACKUP_DIR)
        self.safety = Path(server.PRE_RESTORE_DIR)
        self.used = Path(server.UNDO_USED_DIR)
        lib = server.default_library()
        lib["works"] = [core.sample_work("a")]
        server.write_library(lib)

    def rate(self, score):
        status, result = core.http_json("POST", "/api/works/a/rating", {"score": score})
        self.assertEqual(status, 200, result)

    def test_source_config_invalidates_only_api_candidates_including_late_detail(self):
        raw = {"title": "影视", "source": {"name": "tmdb", "url": "https://www.themoviedb.org/movie/3"}}
        generation = server._tmdb_generation
        key = server.remember_tmdb(raw, generation)
        body = {"apiPreviewId": key}
        self.assertEqual(core.http_json("POST", "/api/tmdb/preview", body)[0], 200)
        with patch.object(server._tmdb_client, "configure") as configure:
            server.configure_tmdb({"enabled": False})
            configure.assert_called_once()
        with self.assertRaises(ValueError):
            server.remember_tmdb(raw, generation)
        for endpoint in ("preview", "import"):
            self.assertEqual(core.http_json("POST", "/api/tmdb/" + endpoint, body)[0], 400)
        self.assertEqual(core.http_json("POST", "/api/tmdb/preview", {"json": raw})[0], 200)
        self.assertFalse(server.write_snapshots())

    def test_patch_cannot_restore_stale_binding_during_cover_download(self):
        raw = {"title": "影视", "source": {"name": "tmdb", "url": "https://www.themoviedb.org/movie/3"}}
        _, work = server.import_tmdb_work(raw)
        newer = {**raw, "source": {"name": "tmdb", "url": "https://www.themoviedb.org/tv/3"}}

        def change_binding(*args, **kwargs):
            server.import_tmdb_work(newer, work["id"], mode="overwrite",
                                    confirmed_change={"from": "movie/3", "to": "tv/3"})
            return None

        with patch.object(server, "save_cover", side_effect=change_binding):
            status, reply = core.http_json("PATCH", "/api/works/" + work["id"], {
                "source": work["source"], "cover": "https://image.tmdb.org/t/p/original/synthetic.png"})
        self.assertEqual(status, 409, reply)
        self.assertEqual(server._tmdb_work_identity(server.load_library()["works"][-1]), ("tv", "3"))
        self.assertEqual(len(server.write_snapshots()), 2)

    def test_tmdb_cover_fetch_does_not_hold_lock_or_overwrite_concurrent_change(self):
        raw = {"title": "候选", "source": {"name": "tmdb", "url": "https://www.themoviedb.org/movie/123"},
               "coverUrl": "https://image.tmdb.org/t/p/original/synthetic.png"}

        def concurrent_rating(*args, **kwargs):
            self.assertFalse(server._lock.locked())
            self.rate(9)
            return None

        with patch.object(server, "save_cover", side_effect=concurrent_rating):
            status, reply = core.http_json("POST", "/api/tmdb/import", {"json": raw})
        self.assertEqual(status, 409, reply)
        self.assertEqual([w["rating"] for w in server.load_library()["works"]], [9])
        self.assertEqual(len(server.write_snapshots()), 1)

    def test_tmdb_matching_draft_does_not_add_undo_entry(self):
        raw = {"title": "候选", "source": {"name": "tmdb", "url": "https://www.themoviedb.org/movie/123"}}
        self.assertEqual(core.http_json("POST", "/api/tmdb/import", {"json": raw})[0], 200)
        before, revision = self.main.read_bytes(), server.library_revision()
        with patch.object(server, "now_iso", return_value="2026-12-20T00:00:00"):
            status, reply = core.http_json("POST", "/api/tmdb/import", {"json": raw})
        self.assertEqual(status, 200, reply)
        self.assertFalse(reply["changed"])
        self.assertEqual((self.main.read_bytes(), server.library_revision()), (before, revision))
        self.assertEqual(len(server.write_snapshots()), 1)

    def test_changed_cover_at_same_url_keeps_undo_image(self):
        url = "https://image.tmdb.org/t/p/original/synthetic.png"
        before, after = png((12, 80, 180)), png((180, 80, 12))
        with patch.object(server, "_download_image", side_effect=[before, after, after]):
            old = server.save_cover(url)
            lib = server.load_library()
            lib["works"][0]["cover"] = old
            server.write_library(lib)
            status, preview = core.http_json("POST", "/api/sources/preview", {
                "id": "a", "draft": {"source": {"name": "douban"}, "coverUrl": url}})
            self.assertEqual(status, 200, preview)
            self.assertFalse(server.write_snapshots())
            status, reply = core.http_json("POST", "/api/works/a/refill", {
                "previewId": preview["previewId"], "baseRevision": preview["baseRevision"], "fields": ["cover"]})
            self.assertEqual(status, 200, reply)
            new = server.load_library()["works"][0]["cover"]
            self.assertNotEqual(new, old)
            self.assertEqual(server.save_cover(url), new)
        self.assertEqual((Path(server.DATA_DIR) / new).read_bytes(), after)
        self.assertEqual(len(server.write_snapshots()), 1)
        self.assertEqual(core.http_json("POST", "/api/undo")[0], 200)
        self.assertEqual(server.load_library()["works"][0]["cover"], old)
        self.assertEqual((Path(server.DATA_DIR) / old).read_bytes(), before)

    def test_schema_rejection_reaches_bootstrap_without_rewriting_archive(self):
        from archive_core import schema

        before = self.main.read_bytes()
        self.assertEqual(schema.LIB_VERSION, server.LIB_VERSION)
        self.assertEqual(schema.default_library(), server.default_library())
        for name in ("check_library", "fill_library_defaults"):
            with self.subTest(entry=name), patch.object(server, name, side_effect=ValueError("拒绝读取")) as blocked:
                status, view = core.http_json("GET", "/api/bootstrap")
                blocked.assert_called_once()
                self.assertEqual((status, view["dataState"]), (200, "corrupt"))
                self.assertEqual(self.main.read_bytes(), before)
                self.assertFalse(server.write_snapshots())
        self.assertEqual(core.http_json("GET", "/api/bootstrap")[1]["dataState"], "normal")

    def test_atomic_write_hook_sees_snapshot_then_failed_commit(self):
        self.rate(7)
        before, history = self.main.read_bytes(), server.write_snapshots()
        write = server.atomic_write_bytes
        writes = []

        def reject_main(path, data):
            writes.append((Path(path), data))
            if Path(path) == self.main:
                raise OSError("模拟主档案写入失败")
            write(path, data)

        with patch.object(server, "atomic_write_bytes", side_effect=reject_main):
            status, reply = core.http_json("POST", "/api/series", {"name": "未提交的系列"})
        self.assertEqual(status, 500, reply)
        snapshot, commit = writes
        self.assertEqual((snapshot[0].parent, snapshot[1]), (self.backups, before))
        self.assertEqual(commit[0], self.main)
        self.assertEqual(json.loads(commit[1])["series"][0]["name"], "未提交的系列")
        self.assertFalse(snapshot[0].exists())
        self.assertEqual(self.main.read_bytes(), before)
        self.assertEqual(server.write_snapshots(), history)

    def test_rejected_backup_settings_leave_undo_available(self):
        self.rate(7)
        before = self.main.read_bytes()
        name, = server.write_snapshots()
        with patch.object(server, "check_settings", side_effect=ValueError("备份设置错误")) as check:
            status, result = core.http_json("POST", "/api/undo")
            check.assert_called_once()
        self.assertEqual(status, 400, result)
        self.assertIn("备份设置错误", result["error"])
        self.assertEqual(self.main.read_bytes(), before)
        self.assertEqual(server.write_snapshots(), [name])
        self.assertFalse(list(self.safety.iterdir()))
        self.assertEqual(core.http_json("POST", "/api/undo")[0], 200)
        self.assertEqual(server.load_library()["works"][0]["rating"], 8)

    def test_legacy_series_edit_and_undo_preserve_nested_extensions(self):
        entry = {"date": "2024-02-29", "content": "同日记录", "extra": {"旧格式": [0, False, None]}}
        link = {"id": "s", "role": "side", "required": False, "extra": "关联备注"}
        series = {"id": "s", "name": "旧系列", "experiences": [entry, entry], "memberOrder": ["w"],
                  "rating": 0, "ratingHistory": [{"date": "2024-02-29", "score": 0, "extra": 2}]}
        legacy = {"version": "1", "extra": {"imported": True}, "settings": {"extra": ["保留"]},
                  "works": [{"id": "w", "year": 1999, "seriesLinks": [link]}], "series": [series]}
        raw = json.dumps(legacy, ensure_ascii=False).encode()
        self.main.write_bytes(raw)
        status, first = core.http_json("GET", "/api/bootstrap")
        self.assertEqual(status, 200, first)
        records = first["series"][0]["experiences"]
        self.assertNotEqual(records[0]["id"], records[1]["id"])
        self.assertEqual(self.main.read_bytes(), raw)
        path = "/api/series/s/experience/" + records[1]["id"]
        status, edited = core.http_json("PATCH", path, {"content": "已修订"})
        self.assertEqual(status, 200, edited)
        saved = json.loads(self.main.read_bytes())
        self.assertEqual(saved["series"], [dict(series, experiences=[records[0], dict(records[1], content="已修订")])])
        self.assertEqual(edited["baseRevision"], first["revision"])
        name, = server.write_snapshots()
        self.assertEqual((self.backups / name).read_bytes(), raw)
        status, undo = core.http_json("POST", "/api/undo")
        self.assertEqual((status, undo["remaining"]), (200, 0))
        restored = json.loads(self.main.read_bytes())
        self.assertEqual((restored["version"], restored["extra"]), (1, legacy["extra"]))
        self.assertEqual(restored["settings"]["extra"], ["保留"])
        self.assertEqual(restored["works"][0]["seriesLinks"], [link])
        self.assertEqual(restored["series"], [series])
        self.assertEqual(core.http_json("GET", "/api/bootstrap")[1]["series"], first["series"])

    def test_clock_rollback_and_repeated_timestamp_keep_each_undo(self):
        class Clock(datetime):
            instant = datetime(2026, 11, 1, 1, 59, 30)

            @classmethod
            def now(cls):
                return cls.instant

        with patch.object(server, "datetime", Clock):
            self.rate(7)
            Clock.instant = datetime(2026, 11, 1, 1, 0, 10)
            self.rate(6)
            self.rate(5)
            self.assertEqual(len(server.write_snapshots()), 3)
            for score in (6, 7, 8):
                self.assertEqual(core.http_json("POST", "/api/undo")[0], 200)
                self.assertEqual(server.load_library()["works"][0]["rating"], score)
            self.assertEqual(server.write_snapshots(), [])
            self.assertEqual(len(list(self.safety.glob("*.json"))), 3)
            self.assertEqual(len(list(self.used.glob("*.json"))), 3)

    def test_future_legacy_snapshot_cannot_evict_the_only_new_undo(self):
        legacy = self.backups / "library_20990101_100000.json"
        legacy.write_bytes(self.main.read_bytes())
        server.reset_undo_history()
        self.assertEqual(core.http_json("POST", "/api/settings", {"backup_keep": 1})[0], 200)
        self.rate(6)
        self.assertEqual(len(server.write_snapshots()), 1)
        self.assertEqual(core.http_json("POST", "/api/undo")[0], 200)
        self.assertEqual(server.load_library()["works"][0]["rating"], 8)
        self.assertEqual(server.write_snapshots(), [])

    def test_unusable_snapshot_date_cannot_block_saving_or_replace_the_last_undo(self):
        manual = self.backups / "library_99999999_999999.json"
        manual.write_bytes(b'{"works":[]}')
        self.assertEqual(core.http_json("POST", "/api/settings", {"backup_keep": 1})[0], 200)
        self.rate(7)
        self.assertEqual(core.http_json("POST", "/api/undo")[0], 200)
        self.assertEqual(server.load_library()["works"][0]["rating"], 8)
        self.assertEqual(server.write_snapshots(), [])
        self.assertEqual(manual.read_bytes(), b'{"works":[]}')

    def test_daily_retention_keeps_current_day_after_clock_rollback(self):
        daily = Path(server.DAILY_BACKUP_DIR)
        for day in range(1, server.DAILY_KEEP + 1):
            (daily / f"library_2099-12-{day:02d}.json").write_bytes(b'{"works":[]}')
        manual = daily / "自存.json"
        manual.write_bytes(b"manual")
        current = Path(server.ensure_daily_backup())
        self.assertTrue(current.is_file())
        self.assertEqual(current.read_bytes(), self.main.read_bytes())
        self.assertEqual(len(list(daily.glob("library_*.json"))), server.DAILY_KEEP)
        self.assertEqual(manual.read_bytes(), b"manual")

    def test_safety_snapshot_failure_cancels_restore_and_undo(self):
        self.rate(7)
        before = self.main.read_bytes()
        history = server.write_snapshots()
        request = {"name": history[0], "kind": "write", "confirm": "恢复"}
        with patch.object(os, "fsync", side_effect=OSError("disk full")):
            for path in ("/api/backups/restore", "/api/undo"):
                with self.subTest(path=path):
                    self.assertEqual(core.http_json("POST", path, request)[0], 500)
                    self.assertEqual(self.main.read_bytes(), before)
                    self.assertEqual(server.write_snapshots(), history)
                    self.assertFalse(list(self.safety.iterdir()))

    def test_undo_preserves_same_named_consumed_snapshot(self):
        self.rate(7)
        name, = server.write_snapshots()
        existing = self.used / name
        existing.write_bytes(b'{"works":[]}')
        self.assertEqual(core.http_json("POST", "/api/undo")[0], 200)
        self.assertEqual(existing.read_bytes(), b'{"works":[]}')
        self.assertEqual(len(list(self.used.glob("*.json"))), 2)
        self.assertEqual(server.write_snapshots(), [])

    def test_failed_file_sync_keeps_main_and_daily_without_temporary_files(self):
        before = self.main.read_bytes()
        daily = Path(server.ensure_daily_backup())
        self.rate(7)
        current = self.main.read_bytes()
        history = server.write_snapshots()
        with patch.object(os, "fsync", side_effect=OSError("disk full")):
            self.assertIsNone(server.ensure_daily_backup(force=True))
            self.assertEqual(core.http_json("POST", "/api/settings", {"backup_keep": 5})[0], 500)
        self.assertEqual(daily.read_bytes(), before)
        self.assertEqual(self.main.read_bytes(), current)
        self.assertEqual(server.write_snapshots(), history)
        self.assertFalse(list(Path(core.TMP).rglob("*.tmp-*")))

    def test_unavailable_backup_directory_reports_failure_then_allows_reload(self):
        self.rate(7)
        scan = os.scandir

        def blocked(folder):
            if folder == server.DAILY_BACKUP_DIR:
                raise PermissionError("busy")
            return scan(folder)

        with patch.object(os, "scandir", side_effect=blocked):
            status, boot = core.http_json("GET", "/api/bootstrap")
            self.assertEqual(status, 200, boot)
            self.assertEqual(boot["works"][0]["rating"], 7)
            self.assertTrue(boot["undoAvailable"])
            self.assertEqual(core.http_json("GET", "/api/backups")[0], 500)
        status, result = core.http_json("GET", "/api/backups")
        self.assertEqual(status, 200, result)
        self.assertEqual({item["kind"] for item in result["backups"]}, {"daily", "write"})

    def test_confirmed_preview_rechecks_main_and_selected_backup(self):
        self.rate(7)
        name, = server.write_snapshots()
        request = {"name": name, "kind": "write", "confirm": "恢复"}
        for changed in ("library", "backup"):
            with self.subTest(changed=changed):
                status, preview = core.http_json("POST", "/api/backups/preview", request)
                self.assertEqual(status, 200, preview)
                if changed == "library":
                    self.rate(6)
                else:
                    (self.backups / name).write_bytes(b'{"works":[]}')
                before = self.main.read_bytes()
                history = server.write_snapshots()
                status, result = core.http_json("POST", "/api/backups/restore",
                                                dict(request, revisions=preview.get("revisions")))
                self.assertEqual(status, 409, result)
                self.assertEqual(self.main.read_bytes(), before)
                self.assertEqual(server.write_snapshots(), history)
                self.assertFalse(list(self.safety.iterdir()))
        _, preview = core.http_json("POST", "/api/backups/preview", request)
        request["revisions"] = preview["revisions"]
        self.assertEqual(core.http_json("POST", "/api/backups/restore", request)[0], 200)
        self.assertEqual(server.load_library()["works"], [])

    def test_valid_but_incorrect_readback_rolls_back_restore_and_undo(self):
        self.rate(7)
        history = server.write_snapshots()
        before = self.main.read_bytes()
        request = {"name": history[-1], "kind": "write", "confirm": "恢复"}

        def wrong_content(*args, **kwargs):
            server.atomic_write_bytes(server.LIB_PATH, b'{"works":[]}')

        for path in ("/api/backups/restore", "/api/undo"):
            with self.subTest(path=path), patch.object(server, "write_library", side_effect=wrong_content):
                status, result = core.http_json("POST", path, request)
                self.assertEqual(status, 500, result)
                self.assertEqual(self.main.read_bytes(), before)
                self.assertEqual(server.write_snapshots(), history)
                self.assertFalse(list(self.used.iterdir()))
        self.assertEqual(core.http_json("POST", "/api/undo")[0], 200)
        self.assertEqual(server.load_library()["works"][0]["rating"], 8)

    def test_undo_double_failure_identifies_the_safety_copy(self):
        self.rate(7)
        before = self.main.read_bytes()
        replace = os.replace

        def fail_finish_and_rollback(src, dest):
            if os.path.dirname(dest) == server.UNDO_USED_DIR or (dest == server.LIB_PATH and self.main.read_bytes() != before):
                raise PermissionError("locked")
            return replace(src, dest)

        with patch.object(os, "replace", side_effect=fail_finish_and_rollback):
            status, result = core.http_json("POST", "/api/undo")
        self.assertEqual(status, 500, result)
        copy, = self.safety.iterdir()
        self.assertEqual(result["error"], "本地服务暂时失败，请查看日志")
        self.assertEqual(copy.read_bytes(), before)
        self.assertEqual(len(server.write_snapshots()), 1)

    def test_invalid_new_start_readback_preserves_original_and_boundary(self):
        self.rate(7)
        server.reset_undo_history()
        self.rate(6)
        before = Path(server.UNDO_BOUNDARY).read_bytes()
        self.main.write_bytes(b'{broken')
        with patch.object(server, "write_library", return_value=None):
            status, result = core.http_json("POST", "/api/recover/new-start", {"confirm": "新建空档案"})
        self.assertEqual(status, 500, result)
        self.assertEqual(self.main.read_bytes(), b'{broken')
        self.assertEqual(Path(server.UNDO_BOUNDARY).read_bytes(), before)
        self.assertEqual(len(server.write_snapshots()), 1)

    def test_zip_commit_survives_revision_lookup_failure(self):
        buf = io.BytesIO()
        work = dict(core.sample_work("new"), cover="covers/new.jpg")
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("library.json", json.dumps({"works": [work]}))
            archive.writestr("covers/new.jpg", b"cover")
        body = {"mode": "replace", "zip": base64.b64encode(buf.getvalue()).decode()}
        read_revision = server.library_revision
        before = read_revision()

        def locked_after_commit():
            if read_revision() != before:
                raise PermissionError("busy after replace")
            return before

        with patch.object(server, "library_revision", side_effect=locked_after_commit):
            status, result = core.http_json("POST", "/api/import", body)
        self.assertEqual(status, 200, result)
        self.assertEqual(server.load_library()["works"][0]["id"], "new")
        self.assertEqual(Path(server.find_media("covers", "new.jpg")).read_bytes(), b"cover")
        self.assertEqual(core.http_json("POST", "/api/undo")[0], 200)
        self.assertEqual(server.load_library()["works"][0]["id"], "a")
