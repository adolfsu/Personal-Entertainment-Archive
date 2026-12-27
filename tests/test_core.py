# -*- coding: utf-8 -*-
"""核心数据安全测试：全部在临时目录里跑，绝不碰 data/library.json 真实档案。

运行：python -m unittest discover -s tests -v
"""
import atexit
import base64
import io
import json
import os
import runpy
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zipfile
from unittest.mock import patch

# 服务在首次导入时确定所有路径。复用宿主已加载的模块会让临时环境变量失效。
if "server" in sys.modules:
    raise RuntimeError("当前进程已经导入服务，请在独立进程中运行档案测试")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEST_ROOT = os.path.abspath(tempfile.mkdtemp(prefix="grdag-test-"))
# 多个测试模块共享夹具，在整个进程退出时再清理本次创建的目录。
atexit.register(shutil.rmtree, TEST_ROOT, ignore_errors=True)
TMP = os.path.join(TEST_ROOT, "app")
if os.path.normcase(TMP) == os.path.normcase(os.path.join(ROOT, "data")):
    raise RuntimeError("测试目录不能指向真实档案")
os.mkdir(TMP)
# 在导入服务前隔离来源设置，不继承本机令牌或使用用户配置目录。
os.environ.pop("PEA_TMDB_READ_TOKEN", None)
os.environ["PEA_PROVIDER_CONFIG_DIR"] = os.path.join(TEST_ROOT, "config")
os.environ["GRDAG_BASE_DIR"] = TMP
os.environ["GRDAG_SKIP_PROXY_DETECT"] = "1"
os.environ["GRDAG_NO_BROWSER"] = "1"
os.environ["GRDAG_PORT"] = "0"
with open(os.path.join(TMP, "VERSION"), "w", encoding="utf-8") as f:
    f.write("9.9.9\n")
sys.path.insert(0, ROOT)
import server  # noqa: E402

if (server.BASE_DIR != TMP or server.LIB_PATH != os.path.join(TMP, "data", "library.json") or
        server.BACKUP_DIR != os.path.join(TMP, "backups") or server.LOG_DIR != os.path.join(TMP, "logs") or
        server.SIBLING_BACKUP_DIR != os.path.join(TEST_ROOT, "娱乐档案_备份")):
    raise RuntimeError("档案测试目录未隔离，已停止运行")

# 退出回调按注册的逆序执行。Windows 必须先关闭本夹具打开的日志，再删除目录。
@atexit.register
def close_test_logs():
    for handler in list(server.LOG.handlers):
        if os.path.dirname(getattr(handler, "baseFilename", "")) == server.LOG_DIR:
            server.LOG.removeHandler(handler)
            handler.close()

BASE_URL = ""


def http(method, path, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json", "Origin": BASE_URL}
    req = urllib.request.Request(BASE_URL + path, data=data, method=method,
                                 headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def http_json(method, path, body=None):
    status, raw = http(method, path, body)
    try:
        return status, json.loads(raw.decode("utf-8"))
    except Exception:
        return status, {}


def clean():
    # POSIX 可以 unlink 打开的文件，原 handler 随后仍写向已删除的 inode；
    # Windows 则拒绝删除。先释放夹具自己的句柄，再按生产逻辑重建。
    close_test_logs()
    for sub in ("data", "backups", "logs"):
        shutil.rmtree(os.path.join(TMP, sub), ignore_errors=True)
    server.setup_logging()
    server._proxy_cache["value"] = None
    server._proxy_cache["at"] = 0
    server._proxy_cache["source"] = ""


def write_raw(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def sample_work(wid, title="测试作品"):
    return {"id": wid, "title": title, "category": "book", "status": "completed",
            "rating": 8, "createdAt": "2026-01-01T00:00:00", "updatedAt": "2026-01-01T00:00:00"}


class ServerCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global BASE_URL
        cls.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        BASE_URL = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        clean()


class TestStorage(ServerCase):
    def test_fixture_refuses_to_reuse_a_loaded_server(self):
        # 模拟宿主已导入服务，必须在创建临时目录和改动环境之前拒绝再次加载夹具。
        with patch.object(tempfile, "mkdtemp", side_effect=AssertionError("不应创建目录")):
            with self.assertRaisesRegex(RuntimeError, "已经导入服务"):
                runpy.run_path(__file__)
        self.assertEqual(os.environ["GRDAG_BASE_DIR"], TMP)
        self.assertEqual(server.BASE_DIR, TMP)

    def test_first_run_creates_library(self):
        lib = server.load_library()
        self.assertEqual(lib["works"], [])
        self.assertTrue(os.path.exists(server.LIB_PATH))

    def test_corrupt_file_is_never_overwritten(self):
        write_raw(server.LIB_PATH, '{"works": [broken')
        original = read_bytes(server.LIB_PATH)
        with self.assertRaises(server.LibraryCorrupt):
            server.load_library()
        self.assertEqual(read_bytes(server.LIB_PATH), original)
        self.assertEqual([f for f in os.listdir(server.DATA_DIR) if ".tmp" in f], [])

    def test_wrong_structure_is_corrupt(self):
        write_raw(server.LIB_PATH, json.dumps({"works": "not-a-list"}))
        with self.assertRaises(server.LibraryCorrupt):
            server.load_library()

    def test_legacy_defaults_are_independent_and_preserve_extensions(self):
        legacy = {"version": 1, "works": [{"id": "w", "rating": 0, "extra": "旧字段"}],
                  "series": [{"id": "s", "extra": [1]}], "settings": {"backup_keep": 5}, "extension": True}
        encoded = json.dumps(legacy)
        server.check_library(legacy)
        self.assertEqual(json.dumps(legacy), encoded)
        write_raw(server.LIB_PATH, encoded)
        first = server.load_library()
        self.assertEqual((first["version"], first["settings"]["backup_keep"]), (1, 5))
        self.assertEqual(first["works"][0]["rating"], 0)
        self.assertEqual(first["works"][0]["extra"], "旧字段")
        self.assertEqual(first["series"][0]["extra"], [1])
        self.assertTrue(first["extension"])
        first["settings"]["home_hidden_work_ids"].append("w")
        first["works"][0]["experiences"].append({"content": "新经历"})
        first["series"][0]["ratingHistory"].append({"score": 5})
        second = server.load_library()
        self.assertEqual(second["settings"]["home_hidden_work_ids"], [])
        self.assertEqual(second["works"][0]["experiences"], [])
        self.assertEqual(second["series"][0]["ratingHistory"], [])
        self.assertEqual(read_bytes(server.LIB_PATH), encoded.encode("utf-8"))

    def test_legacy_version_and_years_work_through_rating_and_undo(self):
        legacy = {"version": "1", "works": [
            {"id": "a", "title": "新作", "year": "2021", "seriesLinks": [{"id": "s"}]},
            {"id": "b", "title": "旧作", "year": 2019, "rating": 0, "seriesLinks": [{"id": "s"}],
             "experiences": [{"date": "2020-05-02", "content": "保留原文"}],
             "ratingHistory": [{"date": "2020-05-02", "score": 0}], "extension": [1]}],
            "series": [{"id": "s", "name": "合集", "rating": 0, "extension": {"enabled": True}}]}
        original = json.dumps(legacy)
        server.check_library(legacy)
        self.assertEqual(json.dumps(legacy), original)
        write_raw(server.LIB_PATH, original)
        status, view = http_json("GET", "/api/bootstrap")
        self.assertEqual(status, 200, view)
        self.assertEqual(view["series"][0]["yearRange"], "2019 – 2021")
        self.assertEqual([m["id"] for m in view["series"][0]["members"]], ["b", "a"])
        old_id = view["works"][1]["currentExperienceId"]
        self.assertTrue(old_id.startswith("legacy_"))
        self.assertEqual(read_bytes(server.LIB_PATH), original.encode())
        self.assertEqual(http_json("POST", "/api/works/b/rating", {"score": 6})[0], 200)
        saved = json.loads(read_bytes(server.LIB_PATH))
        self.assertEqual(saved["version"], 1)
        self.assertEqual(saved["works"][1]["ratingHistory"][1]["prev"], 0)
        self.assertEqual(saved["works"][1]["experiences"], legacy["works"][1]["experiences"])
        self.assertEqual(http_json("POST", "/api/undo")[0], 200)
        current = server.load_library()
        self.assertEqual(current["version"], 1)
        self.assertEqual(current["series"][0]["extension"], {"enabled": True})
        self.assertEqual(current["works"][1]["extension"], [1])
        self.assertEqual(current["works"][1]["ratingHistory"], legacy["works"][1]["ratingHistory"])
        self.assertEqual(server.work_view(current["works"][1])["currentExperienceId"], old_id)

    def test_defaults_are_per_item_and_per_archive(self):
        lib = server.fill_library_defaults({"works": [{"id": "a"}, {"id": "b"}], "series": [{"id": "s"}]})
        self.assertEqual(lib["version"], server.LIB_VERSION)
        items = [*lib["works"], *lib["series"], server.normalize_work({}), server.normalize_series({})]
        for item in items:
            self.assertIsNone(item["rating"])
            for key in ("ratingHistory", "experiences"):
                self.assertEqual(item[key], [])
                item[key].append({})
        lib["settings"]["home_hidden_work_ids"].append("a")
        self.assertEqual(server.default_library()["settings"]["home_hidden_work_ids"], [])

    def test_missing_library_is_allowed_to_create(self):
        self.assertFalse(os.path.exists(server.LIB_PATH))
        lib = server.load_library()
        self.assertEqual(len(lib["works"]), 0)

    def test_atomic_write_leaves_no_tmp(self):
        server.write_library(server.default_library())
        self.assertEqual([f for f in os.listdir(server.DATA_DIR) if ".tmp" in f], [])
        with open(server.LIB_PATH, encoding="utf-8") as f:
            json.load(f)

    def test_bootstrap_reads_existing_library_once(self):
        write_raw(server.LIB_PATH, json.dumps({"works": [sample_work("a")]}))
        with patch.object(server.json, "load", wraps=json.load) as read_json:
            status, data = http_json("GET", "/api/bootstrap")
        self.assertEqual(status, 200, data)
        self.assertEqual(data["works"][0]["id"], "a")
        self.assertEqual(data["revision"], server.library_revision())
        self.assertEqual([call.args[0].name for call in read_json.call_args_list].count(server.LIB_PATH), 1)

    def test_indented_library_round_trip_after_rating_and_undo(self):
        text = '中文「书」\n"引号"、反斜杠\\和逗号, 📚'
        work = sample_work("a", text)
        work["extra"] = {"旧字段": [text, 1.25, True, None]}
        lib = {"works": [work], "extension": {"备注": text}}
        write_raw(server.LIB_PATH, json.dumps(lib, ensure_ascii=False, indent=1))
        original = read_bytes(server.LIB_PATH)
        expected = server.load_library()
        status, data = http_json("POST", "/api/works/a/rating", {"score": 9.5, "reason": text})
        self.assertEqual(status, 200, data)
        saved = json.loads(read_bytes(server.LIB_PATH))
        self.assertEqual(saved["extension"], lib["extension"])
        updated = saved["works"][0]
        self.assertEqual(updated["title"], text)
        self.assertEqual(updated["extra"], work["extra"])
        self.assertEqual(updated["rating"], 9.5)
        self.assertEqual(updated["ratingHistory"][-1]["reason"], text)
        snapshot = os.path.join(server.BACKUP_DIR, server.write_snapshots()[-1])
        self.assertEqual(read_bytes(snapshot), original)
        status, data = http_json("POST", "/api/undo")
        self.assertEqual(status, 200, data)
        self.assertEqual(server.load_library(), expected)

    def test_newer_version_is_rejected(self):
        write_raw(server.LIB_PATH, json.dumps({"version": 99, "works": [], "series": []}))
        with self.assertRaises(server.LibraryCorrupt):
            server.load_library()


class TestDailyBackup(ServerCase):
    def test_one_per_day_and_retention(self):
        lib = server.default_library()
        lib["works"] = [sample_work("w_daily")]
        server.save_library(lib, snapshot=False)
        first = server.daily_backup_path()
        self.assertTrue(os.path.exists(first))
        server.ensure_daily_backup()
        self.assertEqual(len([f for f in os.listdir(server.DAILY_BACKUP_DIR)]), 1)
        # 造 20 份历史每日备份，清理后只保留最新 15 份
        for i in range(1, 21):
            write_raw(os.path.join(server.DAILY_BACKUP_DIR, f"library_2026-01-{i:02d}.json"), "{}")
        os.makedirs(server.PRE_RESTORE_DIR, exist_ok=True)
        keep_me = os.path.join(server.PRE_RESTORE_DIR, "恢复前_20260101_000000_000000.json")
        write_raw(keep_me, '{"works": []}')
        server.cleanup_daily()
        self.assertEqual(len(os.listdir(server.DAILY_BACKUP_DIR)), server.DAILY_KEEP)
        self.assertFalse(os.path.exists(os.path.join(server.DAILY_BACKUP_DIR, "library_2026-01-01.json")))
        self.assertTrue(os.path.exists(keep_me))

    def test_broken_library_does_not_create_daily_backup(self):
        for raw in ("not json", '{"version":"99","works":[]}', '{"works":[],"settings":null}'):
            with self.subTest(raw=raw):
                write_raw(server.LIB_PATH, raw)
                self.assertIsNone(server.ensure_daily_backup())
                self.assertFalse(os.path.exists(server.DAILY_BACKUP_DIR) and os.listdir(server.DAILY_BACKUP_DIR))


class TestBackupRestore(ServerCase):
    def _make_library(self, count):
        lib = server.default_library()
        lib["works"] = [sample_work(f"w{i}", f"作品{i}") for i in range(count)]
        server.save_library(lib, snapshot=False)
        return lib

    def test_preview_warns_about_rollback(self):
        self._make_library(3)
        backup = server.snapshot_library(30)
        self.assertTrue(backup)
        self._make_library(5)
        status, data = http_json("POST", "/api/backups/preview",
                                 {"kind": "write", "name": os.path.basename(backup)})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["stats"]["works"], 3)
        self.assertEqual(data["current"]["works"], 5)
        self.assertTrue(any("少 2 部" in w for w in data["warnings"]))

    def test_restore_requires_confirm_and_creates_safety(self):
        self._make_library(2)
        backup = server.snapshot_library(30)
        name = os.path.basename(backup)
        self._make_library(4)
        status, data = http_json("POST", "/api/backups/restore", {"kind": "write", "name": name})
        self.assertEqual(status, 400)
        self.assertEqual(len(server.load_library()["works"]), 4)
        status, data = http_json("POST", "/api/backups/restore",
                                 {"kind": "write", "name": name, "confirm": "恢复"})
        self.assertEqual(status, 200)
        self.assertEqual(data["count"], 2)
        self.assertEqual(len(server.load_library()["works"]), 2)
        self.assertEqual(len(os.listdir(server.PRE_RESTORE_DIR)), 1)

    def test_invalid_backup_does_not_touch_library(self):
        self._make_library(2)
        bad_dir = server.BACKUP_DIR
        write_raw(os.path.join(bad_dir, "library_20260101_000000.json"), "{oops")
        status, data = http_json("POST", "/api/backups/preview",
                                 {"kind": "write", "name": "library_20260101_000000.json"})
        self.assertEqual(status, 400)
        status, data = http_json("POST", "/api/backups/restore",
                                 {"kind": "write", "name": "library_20260101_000000.json", "confirm": "恢复"})
        self.assertEqual(status, 400)
        self.assertEqual(len(server.load_library()["works"]), 2)

    def test_restore_keeps_first_duplicate_legacy_work_and_its_extensions(self):
        self._make_library(1)
        name = "library_20260403_112233.json"
        backup = {"version": "1", "works": [{"id": "a", "title": "第一条", "extra": 1},
                                              {"id": "a", "title": "第二条"}]}
        write_raw(os.path.join(server.BACKUP_DIR, name), json.dumps(backup))
        body = {"kind": "write", "name": name, "confirm": "恢复"}
        status, preview = http_json("POST", "/api/backups/preview", body)
        self.assertEqual(status, 200, preview)
        self.assertEqual(preview["stats"]["duplicates"], 1)
        self.assertEqual(http_json("POST", "/api/backups/restore", body)[0], 200)
        work, = server.load_library()["works"]
        self.assertEqual((work["title"], work["extra"]), ("第一条", 1))

    def test_restore_starts_new_undo_history_and_keeps_manual_snapshots(self):
        self._make_library(1)
        first = os.path.basename(server.snapshot_library(30))
        self._make_library(2)
        previous = os.path.basename(server.snapshot_library(30))
        self._make_library(3)
        request = {"kind": "write", "name": first, "confirm": "恢复"}
        before = read_bytes(server.LIB_PATH)
        with patch.object(server, "reset_undo_history", side_effect=OSError("full")):
            self.assertEqual(http_json("POST", "/api/backups/restore", request)[0], 500)
        self.assertEqual(read_bytes(server.LIB_PATH), before)
        self.assertEqual(server.write_snapshots(), [first, previous])
        status, result = http_json("POST", "/api/backups/restore", request)
        self.assertEqual(status, 200, result)
        self.assertEqual(read_bytes(os.path.join(server.PRE_RESTORE_DIR, result["safety"])), before)
        _, view = http_json("GET", "/api/bootstrap")
        self.assertFalse(view["undoAvailable"])
        self.assertEqual({i["name"] for i in view["backups"] if i["kind"] == "write"}, {first, previous})
        self.assertEqual(http_json("POST", "/api/undo")[0], 400)
        http_json("PATCH", "/api/works/w0", {"title": "新修改"})
        status, data = http_json("POST", "/api/undo")
        self.assertEqual((status, data["remaining"]), (200, 0))
        self.assertEqual(server.load_library()["works"][0]["title"], "作品0")
        self.assertEqual(http_json("POST", "/api/undo")[0], 400)
        request["name"] = previous
        self.assertEqual(http_json("POST", "/api/backups/restore", request)[1]["count"], 2)

    def test_clear_preserves_history_in_external_zip_and_rolls_back_failures(self):
        lib = self._make_library(2)
        lib["settings"]["backup_keep"] = 17
        lib["works"][0]["cover"] = "covers/fixture.jpg"
        server.save_library(lib)
        cover = os.path.join(server.COVER_DIR, "fixture.jpg")
        write_raw(cover, "local cover")
        server.snapshot_before_restore()
        server.snapshot_before_restore("撤销")
        used = os.path.join(server.UNDO_USED_DIR, "library_20240101_000000.json")
        write_raw(used, "{}")
        server.reset_undo_history()
        manual = os.path.join(server.BACKUP_DIR, "我的导出.json")
        write_raw(manual, "{}")
        extra = os.path.join(server.AUDIO_DIR, "手工文件.txt")
        write_raw(extra, "keep")
        snapshots = {path: read_bytes(path) for path in server.managed_snapshots()}
        self.assertEqual(len(snapshots), 5)
        originals = {path: read_bytes(path) for path in (server.LIB_PATH, cover, server.UNDO_BOUNDARY, manual)}

        def clear():
            return http_json("POST", "/api/clear-data", {"confirm": "清空全部"})

        rename = os.rename

        def occupied(source, target):
            if source == cover:
                raise PermissionError("cover in use")
            return rename(source, target)

        for failure in (patch.object(server, "write_backup_zip", side_effect=OSError("disk full")),
                        patch.object(server, "write_library", side_effect=OSError("disk full")),
                        patch.object(server.os, "rename", side_effect=occupied)):
            with tempfile.TemporaryDirectory(dir=TMP) as folder, patch.object(server, "SIBLING_BACKUP_DIR", folder), \
                    failure:
                status, result = clear()
                self.assertEqual(status, 500, result)
                for path, raw in {**originals, **snapshots}.items():
                    self.assertEqual(read_bytes(path), raw)
                self.assertFalse(any(name.startswith(".clear-") for name in os.listdir(server.DATA_DIR)))
        with tempfile.TemporaryDirectory(dir=TMP) as folder, patch.object(server, "SIBLING_BACKUP_DIR", folder):
            status, result = clear()
            self.assertEqual(status, 200, result)
            self.assertEqual(result["cleared"]["backups"], 5)
            self.assertFalse(list(server.managed_snapshots()))
            self.assertFalse(os.path.exists(server.UNDO_BOUNDARY))
            self.assertFalse(os.path.exists(cover))
            self.assertEqual(read_bytes(manual), b"{}")
            self.assertEqual(read_bytes(extra), b"keep")
            self.assertEqual(server.load_library()["works"], [])
            self.assertEqual(server.load_library()["settings"]["backup_keep"], 17)
            with zipfile.ZipFile(result["backup_path"]) as archive:
                for path, raw in snapshots.items():
                    self.assertEqual(archive.read(os.path.relpath(path, TMP).replace(os.sep, "/")), raw)
            self.assertEqual(server.import_zip(result["backup_path"], "replace")["count"], 2)
            self.assertEqual(read_bytes(cover), b"local cover")
            self.assertEqual(server.load_library()["works"][0]["cover"], "covers/fixture.jpg")
            # 导入是一笔新写入，生成的当日备份可能与清空前同名。
            self.assertEqual(read_bytes(server.daily_backup_path()), read_bytes(server.LIB_PATH))
            self.assertFalse(any(os.path.exists(path) for path in snapshots if path != server.daily_backup_path()))
            self.assertEqual(len(server.write_snapshots()), 1)
            self.assertEqual(http_json("POST", "/api/undo")[1]["works"], 0)
            self.assertEqual(http_json("POST", "/api/undo")[0], 400)

    def test_clear_continues_rollback_after_a_second_file_is_locked(self):
        self._make_library(2)
        snapshot = server.snapshot_library(30)
        safety = server.snapshot_before_restore()
        original = read_bytes(server.LIB_PATH)
        rename = os.rename

        def block_return(source, target):
            if target == safety:
                raise PermissionError("still locked")
            return rename(source, target)

        with tempfile.TemporaryDirectory(dir=TMP) as folder, patch.object(server, "SIBLING_BACKUP_DIR", folder), \
                patch.object(server, "write_library", side_effect=OSError("full")), \
                patch.object(os, "rename", side_effect=block_return):
            status, result = http_json("POST", "/api/clear-data", {"confirm": "清空全部"})
            self.assertEqual(status, 500, result)
            self.assertEqual(read_bytes(server.LIB_PATH), original)
            self.assertEqual(read_bytes(snapshot), original)
            staged, = [name for name in os.listdir(server.DATA_DIR) if name.startswith(".clear-")]
            self.assertEqual(result["error"], "本地服务暂时失败，请查看日志")
            self.assertEqual(read_bytes(os.path.join(server.DATA_DIR, staged, os.path.relpath(safety, TMP))), original)

    def test_path_traversal_is_rejected(self):
        self._make_library(1)
        status, data = http_json("POST", "/api/backups/preview",
                                 {"kind": "write", "name": "../data/library.json"})
        self.assertEqual(status, 404)


class TestCorruptMode(ServerCase):
    def test_bootstrap_reports_corrupt_and_writes_are_blocked(self):
        write_raw(server.LIB_PATH, "{broken")
        original = read_bytes(server.LIB_PATH)
        status, data = http_json("GET", "/api/bootstrap")
        self.assertEqual(status, 200)
        self.assertEqual(data["dataState"], "corrupt")
        self.assertEqual(data["works"], [])
        self.assertEqual(data["dataError"], server.library_health()["reason"])
        self.assertEqual(data["corruptFile"]["size"], len(original))
        self.assertTrue(data["corruptFile"]["mtime"])
        self.assertFalse(data["undoAvailable"])
        status, data = http_json("POST", "/api/works", {"title": "不该写进去", "category": "book"})
        self.assertEqual(status, 409)
        self.assertEqual(read_bytes(server.LIB_PATH), original)

    def test_bootstrap_reports_invalid_structure(self):
        write_raw(server.LIB_PATH, '{"works": "invalid"}')
        status, data = http_json("GET", "/api/bootstrap")
        self.assertEqual(status, 200, data)
        self.assertEqual(data["dataState"], "corrupt")
        self.assertEqual(data["dataError"], "缺少 works 列表")
        self.assertEqual(read_bytes(server.LIB_PATH), b'{"works": "invalid"}')

    def test_invalid_library_header_and_records_use_recovery_mode(self):
        for fields in (
            {"version": "99"}, {"version": "bad"}, {"version": True}, {"version": 1.5},
            {"version": 0}, {"version": None}, {"settings": None}, {"settings": []},
            {"settings": {"proxy": 12}}, {"works": [{"id": "a"}, None]},
            {"works": [{"id": "a"}, {}]}, {"series": [{}]}, {"series": [{"id": []}]},
            {"works": [{"id": "a", "seriesLinks": [{}]}]},
            {"works": [{"id": "a", "experiences": [None]}]},
            {"works": [{"id": "a", "experiences": [{"createdAt": 123}]}]},
            {"works": [{"id": "a", "ratingHistory": [None]}]},
            {"series": [{"id": "s", "ratingHistory": [{"at": 12}]}]},
            {"series": [{"id": "s", "experiences": [{"id": [1]}]}]},
            {"series": [{"id": "s", "memberOrder": [{}]}]},
        ):
            with self.subTest(fields=fields):
                original = json.dumps({"works": [], **fields})
                write_raw(server.LIB_PATH, original)
                status, view = http_json("GET", "/api/bootstrap")
                self.assertEqual(status, 200, view)
                self.assertEqual(view["dataState"], "corrupt")
                health = server.library_health()
                self.assertEqual(health["state"], "corrupt")
                self.assertEqual(view["dataError"], health["reason"])
                self.assertFalse(view["undoAvailable"])
                self.assertEqual(http_json("POST", "/api/settings", {"backup_keep": 20})[0], 409)
                self.assertEqual(read_bytes(server.LIB_PATH), original.encode())
                self.assertEqual(server.write_snapshots(), [])

    def test_undo_preserves_unreadable_library_and_explicit_restore_still_works(self):
        server.load_library()
        snapshot = server.snapshot_library(30)
        before = read_bytes(snapshot)
        original = b'{"version":"99","works":[{"id":"newer"}]}'
        write_raw(server.LIB_PATH, original.decode())
        self.assertEqual(http_json("POST", "/api/undo")[0], 409)
        self.assertEqual(read_bytes(server.LIB_PATH), original)
        self.assertEqual(read_bytes(snapshot), before)
        self.assertEqual(server.write_snapshots(), [os.path.basename(snapshot)])
        body = {"kind": "write", "name": os.path.basename(snapshot), "confirm": "恢复"}
        status, data = http_json("POST", "/api/backups/restore", body)
        self.assertEqual(status, 200, data)
        self.assertEqual(read_bytes(os.path.join(server.PRE_RESTORE_DIR, data["safety"])), original)
        self.assertEqual(server.library_health()["state"], "normal")

    def test_invalid_settings_cannot_break_bootstrap_or_future_snapshots(self):
        server.load_library()
        before = read_bytes(server.LIB_PATH)
        for change in ({"proxy": [1]}, {"backup_keep": -1}, {"backup_keep": "bad"}, {"backup_keep": True}):
            with self.subTest(change=change):
                self.assertEqual(http_json("POST", "/api/settings", change)[0], 400)
                self.assertEqual(read_bytes(server.LIB_PATH), before)
        self.assertEqual(http_json("POST", "/api/settings", {"backup_keep": "10"})[0], 200)
        self.assertEqual(http_json("GET", "/api/bootstrap")[1]["settings"]["backup_keep"], 10)

    def test_recover_new_start_keeps_corrupt_copy(self):
        server.load_library()
        server.snapshot_library(30)
        write_raw(server.LIB_PATH, "{broken")
        original = read_bytes(server.LIB_PATH)
        status, data = http_json("POST", "/api/recover/new-start", {"confirm": "新建空档案"})
        self.assertEqual(status, 200)
        self.assertTrue(os.path.exists(os.path.join(server.DATA_DIR, data["corruptCopy"])))
        self.assertEqual(read_bytes(os.path.join(server.DATA_DIR, data["corruptCopy"])), original)
        self.assertEqual(len(server.load_library()["works"]), 0)
        self.assertEqual(http_json("POST", "/api/undo")[0], 400)

    def test_recover_requires_corrupt_state(self):
        server.load_library()
        status, data = http_json("POST", "/api/recover/new-start", {"confirm": "新建空档案"})
        self.assertEqual(status, 400)


class TestWorksApi(ServerCase):
    def test_reject_invalid_series_links_and_members_before_saving(self):
        lib = server.default_library()
        lib["works"] = [sample_work("w")]
        lib["series"] = [{"id": "s", "name": "系列", "memberOrder": []}]
        server.write_library(lib)
        before = read_bytes(server.LIB_PATH)
        for method, path, body in (
            ("POST", "/api/works", {"title": "作品", "seriesLinks": [{"id": 12}]}),
            ("PATCH", "/api/works/w", {"seriesLinks": [{"id": " "}]}),
            ("POST", "/api/works/w/series", {"links": [{"id": []}]}),
            ("POST", "/api/series/s/members", {"workIds": ["w", 2]}),
        ):
            with self.subTest(path=path):
                status, result = http_json(method, path, body)
                self.assertEqual(status, 400, result)
                self.assertEqual(read_bytes(server.LIB_PATH), before)
                self.assertEqual(server.write_snapshots(), [])

    def test_source_rating_and_cover_refill_preserve_personal_records(self):
        _, data = http_json("POST", "/api/works", {"title": "影片", "category": "movie", "rating": 8,
            "ratingRef": 6.7, "ratingMeta": {"votes": 30}, "cover": "covers/original.jpg"})
        work = data["work"]
        self.assertEqual((work["ratingRef"], work["ratingMeta"]), (6.7, {"votes": 30}))
        path = "/api/works/" + work["id"]
        draft = {"title": "更新影片", "ratingRef": 0, "ratingMeta": {"total": 0, "rank": 5},
                 "coverUrl": "https://example.org/missing.jpg", "coverReferer": "source", "coverProxy": True}
        with patch.object(server, "save_cover", return_value=None) as download:
            status, data = http_json("POST", path + "/refill", {"draft": draft})
            self.assertEqual(status, 200, data)
            download.assert_called_once_with(draft["coverUrl"], referer="source", proxy=True)
        self.assertEqual(data["work"]["cover"], work["cover"])
        self.assertEqual(data["work"]["title"], draft["title"])
        with patch.object(server, "save_cover", return_value="covers/new.jpg"):
            http_json("POST", path + "/refill", {"draft": {"coverUrl": draft["coverUrl"], "ratingRef": None}})
        _, saved = http_json("PATCH", path, {"summary": "仅改简介"})
        current = saved["work"]
        self.assertEqual((current["ratingRef"], current["ratingMeta"]), (0, draft["ratingMeta"]))
        self.assertEqual(current["cover"], "covers/new.jpg")
        self.assertEqual(current["ratingHistory"], work["ratingHistory"])
        self.assertEqual(current["rating"], 8)
        _, saved = http_json("PATCH", path, {"ratingRef": 7.6})
        self.assertEqual((saved["work"]["ratingRef"], saved["work"]["ratingMeta"]), (7.6, {}))
        _, saved = http_json("PATCH", path, {"ratingRef": 18, "ratingMeta": {"votes": 800}})
        self.assertEqual((saved["work"]["ratingRef"], saved["work"]["ratingMeta"]), (7.6, {}))

    def test_tmdb_initial_and_source_ratings_merge_and_overwrite(self):
        film = {"title": "电影", "source": {"name": "tmdb", "url": "https://www.themoviedb.org/movie/12"},
                "ratingRef": 8.1, "ratingMeta": {"source": "TMDB", "total": "32"}}
        _, data = http_json("POST", "/api/tmdb/import", {"json": film, "rating": 7.5})
        work = data["work"]
        history = work["ratingHistory"]
        self.assertRegex(history[0]["at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")
        self.assertIsNone(history[0]["prev"])
        self.assertEqual((work["ratingRef"], work["ratingMeta"]), (8.1, {"source": "TMDB", "total": 32}))
        film.update(ratingRef=9.2, ratingMeta=None, infobox=[{"key": "评分人数", "value": "53"}])
        for mode, expected in [("merge", (8.1, 32)), ("overwrite", (9.2, 53))]:
            status, data = http_json("POST", "/api/tmdb/import", {"mode": mode, "json": film, "rating": 4})
            self.assertEqual(status, 200, data)
            current = data["work"]
            self.assertEqual((current["ratingRef"], current["ratingMeta"]["total"]), expected)
            self.assertEqual((current["rating"], current["ratingHistory"]), (7.5, history))

    def test_record_dates_validate_calendar_before_import(self):
        for value, expected in [("2024", "2024-01-01"), ("2024年2月", "2024-02-01"), ("2024-2", "2024-02-01"),
                                ("2024/2/29", "2024-02-29"), ("2024年2月29日", "2024-02-29"),
                                ("2024-02-29T00:01:00+08:00", "2024-02-29"), ("", "")]:
            self.assertEqual(server.parse_date_loose(value), expected)
        for invalid in ("2023-2-29", "2023-13-01", "2024/4/31", "2020.0.1", "0000", "2024-05-01xx"):
            self.assertEqual(server.parse_date_loose(invalid), "")
        server.load_library()
        original = read_bytes(server.LIB_PATH)
        with patch.object(server, "save_cover") as download:
            request = {"title": "错误", "coverUrl": "https://example.org/image.jpg",
                       "firstExperience": {"date": "2025-04-31", "status": "active"}}
            self.assertEqual(http_json("POST", "/api/works", request)[0], 400)
            request["firstExperience"] = {"status": ["active"]}
            self.assertEqual(http_json("POST", "/api/works", request)[0], 400)
            download.assert_not_called()
        for text in ("标题,经历日期\n正常,2020\n错误,2023/2/29", json.dumps([{"title": "错误", "experiences": [{"date": "2025-04-31"}]}])):
            status, result = http_json("POST", "/api/import-records", {"text": text})
            self.assertEqual(status, 400, result)
            self.assertIn("错误", result["error"])
            self.assertEqual(read_bytes(server.LIB_PATH), original)
            self.assertFalse(server.write_snapshots())

    def test_invalid_date_does_not_create_work_or_series_experiences(self):
        _, work = http_json("POST", "/api/works", {"title": "测试作品"})
        _, series = http_json("POST", "/api/series", {"name": "测试系列"})
        before = read_bytes(server.LIB_PATH)
        snapshots = server.write_snapshots()
        bad_date = {"date": "2026-02-29", "content": "日期错误", "status": "active"}
        tmdb = {"title": "新电影", "source": {"name": "tmdb", "url": "https://www.themoviedb.org/movie/42"}}
        for path, body in (("/api/works/" + work["work"]["id"] + "/experience", bad_date),
                           ("/api/series/" + series["series"]["id"] + "/experience", bad_date),
                           ("/api/tmdb/import", {"json": tmdb, "firstExperience": bad_date})):
            status, result = http_json("POST", path, body)
            self.assertEqual(status, 400, result)
            self.assertIn("日期", result["error"])
            self.assertEqual(read_bytes(server.LIB_PATH), before)
            self.assertEqual(server.write_snapshots(), snapshots)

    def test_import_records_keeps_same_day_status_changes_and_retries_are_noops(self):
        text = "标题,分类,经历日期,经历状态,经历内容\n旅途,游戏,2024/5/1,在玩,记录\n旅途,游戏,2024年5月1日,已通关,记录\n旅途,游戏,2024,搁置,旧记录"
        status, result = http_json("POST", "/api/import-records", {"text": text})
        self.assertEqual(status, 200, result)
        self.assertEqual(result["experiences"], 3)
        before = read_bytes(server.LIB_PATH)
        snapshots = server.write_snapshots()
        new_text = json.dumps([{"title": "旅途", "category": "game", "experiences": [
            {"status": st, "date": "2024-05-01", "content": " 记录 "} for st in ("active", "completed")]}])
        for same in (text, new_text):
            _, data = http_json("POST", "/api/import-records", {"text": same})
            self.assertEqual((data["created"], data["updated"], data["experiences"]), (0, 0, 0))
            self.assertEqual(read_bytes(server.LIB_PATH), before)
            self.assertEqual(server.write_snapshots(), snapshots)
        work = server.load_library()["works"][0]
        self.assertEqual(server.effective_status(work), "completed")
        self.assertEqual([e["status"] for e in work["experiences"]], ["active", "completed", "paused"])

    def test_crud_rating_and_experience(self):
        status, data = http_json("POST", "/api/works",
                                 {"title": "测试书", "category": "book", "rating": 8.3})
        self.assertEqual(status, 200, data)
        wid = data["work"]["id"]
        self.assertEqual(data["work"]["rating"], 8.5)

        status, data = http_json("POST", f"/api/works/{wid}/rating",
                                 {"score": 7, "reason": "看完了"})
        self.assertEqual(status, 200, data)
        self.assertEqual(data["work"]["rating"], 7)

        status, data = http_json("POST", f"/api/works/{wid}/experience",
                                 {"status": "completed", "content": "读完第一章"})
        self.assertEqual(status, 200, data)
        self.assertEqual(len(data["work"]["experiences"]), 1)

        status, data = http_json("PATCH", f"/api/works/{wid}", {"title": "改名了"})
        self.assertEqual(status, 200, data)
        self.assertEqual(data["work"]["title"], "改名了")

        status, data = http_json("DELETE", f"/api/works/{wid}")
        self.assertEqual(status, 200, data)
        self.assertEqual(len(server.load_library()["works"]), 0)

    def test_validation_error_is_clear(self):
        status, data = http_json("POST", "/api/works", {"title": "", "category": "book"})
        self.assertEqual(status, 400)
        self.assertIn("标题", data["error"])

    def test_export_and_import_roundtrip(self):
        http_json("POST", "/api/works", {"title": "导出测试", "category": "book"})
        status, raw = http("GET", "/api/export")
        self.assertEqual(status, 200)
        exported = json.loads(raw.decode("utf-8"))
        self.assertEqual(len(exported["works"]), 1)
        status, data = http_json("POST", "/api/import", {"data": raw.decode("utf-8"), "mode": "merge"})
        self.assertEqual(status, 200, data)
        self.assertEqual(data["count"], 1)
        lib_text = json.dumps({"works": [sample_work("w9", "导入测试")], "series": [],
                               "version": 2, "settings": {"proxy": "auto"}}, ensure_ascii=False)
        status, data = http_json("POST", "/api/import", {"data": lib_text, "mode": "merge"})
        self.assertEqual(status, 200, data)
        self.assertEqual(data["count"], 2)


class TestImportIntegrity(ServerCase):
    def setUp(self):
        super().setUp()
        lib = server.default_library()
        lib["works"] = [sample_work("old")]
        server.write_library(lib)
        self.before = read_bytes(server.LIB_PATH)

    def test_invalid_records_fail_before_save(self):
        for data in (
            {"works": [{"title": "缺少 ID"}]},
            {"works": [{"id": "a"}, {"id": " "}]},
            {"works": [{"id": "a"}, {"id": "a"}]},
            {"works": [], "series": [{"id": "s"}, {"id": "s"}]},
            {"works": [], "series": {}}, {"works": [], "series": [{}]},
            {"works": [], "version": "999"}, {"works": [], "settings": []},
            {"works": [], "settings": {"backup_keep": "bad"}},
            {"works": [], "settings": {"proxy": [1]}},
            {"works": [{"id": "a", "rating": "abc"}]},
            {"works": [{"id": "a", "seriesLinks": [{}]}]},
            {"works": [{"id": "a", "experiences": [{"date": 12}]}]},
            {"works": [], "series": [{"id": "s", "memberOrder": [{}]}]},
        ):
            with self.subTest(data=data):
                status, result = http_json("POST", "/api/import", {"mode": "replace", "data": data})
                self.assertEqual(status, 400, result)
                self.assertEqual(read_bytes(server.LIB_PATH), self.before)
                self.assertEqual(server.write_snapshots(), [])

    def test_legacy_merge_generates_ids_but_rejects_duplicates(self):
        data = {"works": [{"title": "旧作品", "year": 2020}], "series": [{"name": "旧系列"}]}
        status, result = http_json("POST", "/api/import", {"data": data})
        self.assertEqual(status, 200, result)
        _, current = http_json("GET", "/api/bootstrap")
        self.assertEqual(current["works"][1]["year"], "2020")
        self.assertTrue(current["works"][1]["id"])
        self.assertTrue(current["series"][0]["id"])
        before = read_bytes(server.LIB_PATH)
        data = {"works": [{"id": "old"}, {"id": "old"}]}
        self.assertEqual(http_json("POST", "/api/import", {"data": data})[0], 400)
        self.assertEqual(read_bytes(server.LIB_PATH), before)

    def test_zip_errors_only_rollback_new_media(self):
        server.store_media("covers", "existing.jpg", b"original")
        history = server.write_snapshots()
        for failure in ("record", "audio", "snapshot", "write"):
            with self.subTest(failure=failure):
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w") as archive:
                    data = {"works": [{}] if failure == "record" else []}
                    archive.writestr("library.json", json.dumps(data))
                    archive.writestr("covers/existing.jpg", b"different")
                    archive.writestr("covers/new.jpg", b"new")
                    if failure == "audio":
                        archive.writestr("audio/invalid.mp3", b"invalid")
                body = {"mode": "replace", "zip": base64.b64encode(buf.getvalue()).decode()}
                with patch.object(server, "snapshot_library", return_value=None) if failure == "snapshot" else \
                        patch.object(server, "write_library", side_effect=OSError("full")):
                    status, result = http_json("POST", "/api/import", body)
                self.assertEqual(status, 400 if failure in ("record", "audio") else 500, result)
                self.assertEqual(read_bytes(server.LIB_PATH), self.before)
                self.assertEqual(server.write_snapshots(), history)
                self.assertIsNone(server.find_media("covers", "new.jpg"))
                self.assertEqual(read_bytes(server.find_media("covers", "existing.jpg")), b"original")

    def test_tmdb_duplicate_keeps_media_and_explicit_unbind_still_works(self):
        raw = {"title": "Film", "source": {"name": "tmdb", "url": "https://www.themoviedb.org/movie/456"}}
        media = {"immersiveBackgroundUrls": ["https://example.org/bg.jpg"],
                 "bgm": {"src": "https://example.org/song.mp3", "title": "demo", "artist": ""}}
        empty = {"immersiveBackgroundUrls": [], "bgm": None}
        status, result = http_json("POST", "/api/tmdb/import", {"json": raw, "overrides": media})
        self.assertEqual(status, 200, result)
        wid = result["work"]["id"]
        for mode in ("merge", "overwrite"):
            status, result = http_json("POST", "/api/tmdb/import", {"mode": mode, "json": raw, "overrides": empty})
            self.assertEqual(status, 200, result)
            self.assertEqual(result["work"]["id"], wid)
            for key, value in media.items():
                self.assertEqual(result["work"][key], value)
        _, result = http_json("POST", "/api/tmdb/import", {"json": raw, "targetId": wid, "overrides": empty})
        self.assertNotIn("bgm", result["work"])
        self.assertNotIn("immersiveBackgroundUrls", result["work"])

    def test_tmdb_conflict_is_blocked_even_if_bound_after_preview(self):
        first = {"title": "A", "source": {"name": "tmdb", "url": "https://www.themoviedb.org/movie/101"}}
        second = {"title": "B", "summary": "B 简介", "source": {"name": "tmdb", "url": "https://www.themoviedb.org/movie/202"}}
        _, work = server.import_tmdb_work(first)
        body = {"targetId": work["id"], "json": second}
        _, preview = http_json("POST", "/api/tmdb/preview", body)
        self.assertEqual(preview["change"], {"from": "movie/101", "to": "movie/202"})
        _, other = server.import_tmdb_work(second)
        before = read_bytes(server.LIB_PATH)
        _, conflict = http_json("POST", "/api/tmdb/preview", body)
        self.assertEqual(conflict["action"], "conflict")
        self.assertEqual(conflict["match"]["id"], other["id"])
        self.assertNotIn("change", conflict)
        for mode in ("merge", "overwrite"):
            status, result = http_json("POST", "/api/tmdb/import", {
                **body, "mode": mode, "confirmedChange": preview["change"],
            })
            self.assertEqual(status, 400, result)
            self.assertIn("已绑定", result["error"])
            self.assertEqual(read_bytes(server.LIB_PATH), before)

    def test_tmdb_manual_binding_and_confirmed_change_require_exact_identities(self):
        _, data = http_json("POST", "/api/works", {"title": "手动作品", "category": "movie", "rating": 9})
        wid = data["work"]["id"]
        raw = {"title": "A", "source": {"name": "tmdb", "url": "https://www.themoviedb.org/movie/101"}, "ratingRef": 7.9}
        body = {"targetId": wid, "json": raw}
        _, result = http_json("POST", "/api/tmdb/import", body)
        self.assertEqual(result["work"]["title"], "手动作品")
        self.assertEqual(result["work"]["ratingRef"], 7.9)
        self.assertEqual(server._tmdb_work_identity(result["work"]), ("movie", "101"))
        del raw["ratingRef"]
        raw["source"]["url"] = "https://www.themoviedb.org/tv/101"
        _, preview = http_json("POST", "/api/tmdb/preview", body)
        self.assertIsNone(preview["match"])
        change = preview["change"]
        before = read_bytes(server.LIB_PATH)
        for mode, confirmation in (("merge", change), ("overwrite", None),
                                   ("overwrite", {**change, "from": "movie/100"}),
                                   ("overwrite", {**change, "to": "tv/102"})):
            status, result = http_json("POST", "/api/tmdb/import", {
                **body, "mode": mode, "confirmedChange": confirmation,
            })
            self.assertEqual(status, 400, result)
            self.assertEqual(read_bytes(server.LIB_PATH), before)
        status, result = http_json("POST", "/api/tmdb/import", {
            **body, "mode": "overwrite", "confirmedChange": change,
        })
        self.assertEqual(status, 200, result)
        self.assertEqual(server._tmdb_work_identity(result["work"]), ("tv", "101"))
        self.assertEqual(result["work"]["rating"], 9)
        self.assertNotIn("ratingRef", result["work"])
        self.assertNotIn("ratingMeta", result["work"])


class TestUndo(ServerCase):
    def test_failed_rating_commit_keeps_prior_undo_until_retry_succeeds(self):
        lib = server.default_library()
        lib["settings"]["backup_keep"] = 1
        lib["works"] = [sample_work("a")]
        server.write_library(lib)
        path = "/api/works/a/rating"
        self.assertEqual(http_json("POST", path, {"score": 7})[0], 200)
        previous = server.write_snapshots()
        original = read_bytes(server.LIB_PATH)
        revision = server.library_revision()
        replace = os.replace

        def block_commit(source, target):
            if target == server.LIB_PATH:
                raise PermissionError("library busy")
            return replace(source, target)

        with patch.object(os, "replace", side_effect=block_commit):
            status, result = http_json("POST", path, {"score": 9})
        self.assertEqual(status, 500, result)
        self.assertEqual(read_bytes(server.LIB_PATH), original)
        self.assertEqual(server.write_snapshots(), previous)
        previous_data = read_bytes(os.path.join(server.BACKUP_DIR, previous[0]))
        self.assertEqual(json.loads(previous_data)["works"][0]["rating"], 8)
        self.assertFalse(any(".tmp-" in name for name in os.listdir(server.DATA_DIR)))

        status, result = http_json("POST", path, {"score": 9})
        self.assertEqual(status, 200, result)
        self.assertEqual(result["baseRevision"], revision)
        self.assertEqual(result["revision"], server.library_revision())
        latest, = server.write_snapshots()
        self.assertEqual(read_bytes(os.path.join(server.BACKUP_DIR, latest)), original)
        self.assertEqual(http_json("POST", "/api/undo")[1]["remaining"], 0)
        self.assertEqual(server.load_library()["works"][0]["rating"], 7)

    def test_retention_failure_after_commit_keeps_new_snapshot_and_retries_cleanup(self):
        lib = server.default_library()
        lib["settings"]["backup_keep"] = 1
        lib["works"] = [sample_work("a")]
        server.write_library(lib)
        path = "/api/works/a/rating"
        self.assertEqual(http_json("POST", path, {"score": 7})[0], 200)
        before = read_bytes(server.LIB_PATH)
        with patch.object(server, "all_write_snapshots", side_effect=PermissionError("busy")):
            status, data = http_json("POST", path, {"score": 9})
        self.assertEqual(status, 200, data)
        self.assertEqual(server.load_library()["works"][0]["rating"], 9)
        snapshots = server.write_snapshots()
        self.assertEqual(len(snapshots), 2)
        self.assertEqual(read_bytes(os.path.join(server.BACKUP_DIR, snapshots[-1])), before)
        self.assertEqual(http_json("POST", path, {"score": 6})[0], 200)
        self.assertEqual(len(server.write_snapshots()), 1)
        self.assertEqual(http_json("POST", "/api/undo")[0], 200)
        self.assertEqual(server.load_library()["works"][0]["rating"], 9)

    def test_failed_snapshot_move_rolls_back_undo_and_allows_retry(self):
        http_json("POST", "/api/works", {"title": "尚未撤销"})
        before = read_bytes(server.LIB_PATH)
        snapshots = server.write_snapshots()
        replace = os.replace

        def block_move(source, target):
            if os.path.dirname(target) == server.UNDO_USED_DIR:
                raise PermissionError("in use")
            return replace(source, target)

        with patch.object(os, "replace", side_effect=block_move):
            status, result = http_json("POST", "/api/undo")
        self.assertEqual(status, 500, result)
        self.assertEqual(read_bytes(server.LIB_PATH), before)
        self.assertEqual(server.write_snapshots(), snapshots)
        status, result = http_json("POST", "/api/undo")
        self.assertEqual(status, 200, result)
        self.assertEqual((result["works"], result["remaining"]), (0, 0))

    def test_failed_snapshot_cancels_mutations_and_keeps_undo_history(self):
        _, result = http_json("POST", "/api/works", {"title": "原作品", "category": "book"})
        path = "/api/works/" + result["work"]["id"]
        before = read_bytes(server.LIB_PATH)
        snapshots = server.write_snapshots()
        with patch.object(server, "snapshot_library", return_value=None):
            for method, url, body in (("POST", path + "/rating", {"score": 9}),
                                      ("PATCH", path, {"title": "修改"}), ("DELETE", path, None)):
                status, data = http_json(method, url, body)
                self.assertEqual(status, 500, data)
                self.assertEqual(data["error"], "本地服务暂时失败，请查看日志")
                self.assertEqual(read_bytes(server.LIB_PATH), before)
                self.assertEqual(server.write_snapshots(), snapshots)

    def test_undo_steps_back_one_write(self):
        server.load_library()
        lib = server.load_library()
        lib["works"] = [sample_work("a")]
        server.save_library(lib)
        lib = server.load_library()
        lib["works"].append(sample_work("b"))
        server.save_library(lib)
        self.assertEqual(len(server.load_library()["works"]), 2)

        status, data = http_json("POST", "/api/undo")
        self.assertEqual(status, 200, data)
        self.assertEqual(data["works"], 1)
        self.assertEqual(len(server.load_library()["works"]), 1)

        status, data = http_json("POST", "/api/undo")
        self.assertEqual(status, 200, data)
        self.assertEqual(data["works"], 0)

        status, data = http_json("POST", "/api/undo")
        self.assertEqual(status, 400)

    def test_undo_disabled_state_reported(self):
        server.load_library()
        status, data = http_json("GET", "/api/bootstrap")
        self.assertFalse(data["undoAvailable"])

    def test_edit_save_creates_snapshot_and_undo_restores(self):
        """复现验收路径：编辑作品保存 → 顶栏撤销。"""
        status, data = http_json("POST", "/api/works", {"title": "原标题", "category": "book"})
        self.assertEqual(status, 200, data)
        wid = data["work"]["id"]
        status, data = http_json("PATCH", f"/api/works/{wid}", {"title": "修改后"})
        self.assertEqual(status, 200, data)
        snaps = server.write_snapshots()
        self.assertTrue(snaps, "编辑保存后必须留下写前快照")
        with open(os.path.join(server.BACKUP_DIR, snaps[-1]), encoding="utf-8") as f:
            pre = json.load(f)
        self.assertEqual(pre["works"][0]["title"], "原标题")
        status, data = http_json("GET", "/api/bootstrap")
        self.assertTrue(data["undoAvailable"], "编辑保存后 /api/bootstrap 应报告可撤销")
        status, data = http_json("POST", "/api/undo")
        self.assertEqual(status, 200, data)
        self.assertEqual(server.load_library()["works"][0]["title"], "原标题")

    def test_consecutive_undo_after_multiple_edits(self):
        status, data = http_json("POST", "/api/works", {"title": "A", "category": "book"})
        wid = data["work"]["id"]
        http_json("PATCH", f"/api/works/{wid}", {"title": "B"})
        http_json("PATCH", f"/api/works/{wid}", {"title": "C"})
        status, data = http_json("POST", "/api/undo")
        self.assertEqual(status, 200, data)
        self.assertEqual(server.load_library()["works"][0]["title"], "B")
        status, data = http_json("POST", "/api/undo")
        self.assertEqual(status, 200, data)
        self.assertEqual(server.load_library()["works"][0]["title"], "A")
        status, data = http_json("POST", "/api/undo")
        self.assertEqual(status, 200, data)
        self.assertEqual(len(server.load_library()["works"]), 0)

    def test_rating_change_is_undoable(self):
        status, data = http_json("POST", "/api/works", {"title": "评分测试", "category": "book", "rating": 8})
        wid = data["work"]["id"]
        status, data = http_json("POST", f"/api/works/{wid}/rating", {"score": 5, "reason": "改主意"})
        self.assertEqual(status, 200, data)
        status, data = http_json("POST", "/api/undo")
        self.assertEqual(status, 200, data)
        self.assertEqual(server.load_library()["works"][0]["rating"], 8)


class TestVersionAndLogs(ServerCase):
    def test_version_from_file(self):
        self.assertEqual(server.VERSION, "9.9.9")

    def test_version_bom_and_prefix(self):
        with open(server.VERSION_FILE, "wb") as f:
            f.write("\ufeffv1.2.3\n".encode("utf-8"))
        server._VERSION_CACHE.update({"mtime": None, "value": ""})
        self.assertEqual(server.read_version(), "1.2.3")

    def test_log_redacts_secrets(self):
        server.log_event("test", "login", "ok", "deepseek_key=sk-supersecret123456 token=abcdef123456")
        path = os.path.join(server.LOG_DIR, "app.log")
        self.assertTrue(os.path.exists(path))
        with open(path, encoding="utf-8") as f:
            text = f.read()
        self.assertNotIn("sk-supersecret123456", text)
        self.assertNotIn("abcdef123456", text)
        self.assertIn("***", text)

    def test_log_reopens_current_file_after_fixture_reset(self):
        server.log_event("test", "before-reset")
        clean()
        server.log_event("test", "after-reset")
        text = read_bytes(os.path.join(server.LOG_DIR, "app.log")).decode("utf8")
        self.assertIn("after-reset", text)
        self.assertNotIn("before-reset", text)

    def test_log_write_failure_does_not_raise(self):
        try:
            server.log_event("test", "noop", "ok", "x" * 1000)
        except Exception as e:
            self.fail(f"日志写入不应抛异常：{e}")

    def test_web_import_unified_entry(self):
        server.load_library()
        status, data = http_json("POST", "/api/web-import",
                                 {"input": json.dumps({"title": "通用草稿", "tags": ["测试"]})})
        self.assertEqual(status, 200, data)
        self.assertEqual(data["kind"], "json")
        self.assertEqual(data["draft"]["title"], "通用草稿")

        status, data = http_json("POST", "/api/web-import", {"input": "{不是 JSON"})
        self.assertEqual(status, 400)

        status, data = http_json("POST", "/api/web-import", {"input": "https://example.com/x"})
        self.assertEqual(status, 400)
        self.assertIn("暂不支持", data["error"])

    def test_tmdb_bookmark_json_still_works(self):
        """移除独立粘贴框后，TMDB 书签 JSON 仍走原有的校验/预览接口。"""
        payload = {"source": {"name": "tmdb", "type": "movie", "id": "123",
                              "url": "https://www.themoviedb.org/movie/123"},
                   "title": "测试电影", "year": "2024", "summary": "简介"}
        status, data = http_json("POST", "/api/tmdb/preview", {"json": json.dumps(payload)})
        self.assertEqual(status, 200, data)
        self.assertTrue(data["ok"])
        self.assertEqual(data["draft"]["title"], "测试电影")

        status, data = http_json("POST", "/api/web-import", {"input": json.dumps(payload)})
        self.assertEqual(status, 200, data)
        self.assertEqual(data["kind"], "json")
        self.assertEqual(data["draft"]["title"], "测试电影")


if __name__ == "__main__":
    unittest.main(verbosity=2)
