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
        self.assertIn(copy.name, result["error"])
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
