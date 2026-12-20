import base64
import io
import json
from pathlib import Path
import time
import os
from unittest.mock import patch
import zipfile

import test_core as core
from test_audio import MP3, request


class TestMediaOrganize(core.ServerCase):
    def organize(self):
        status, result = core.http_json("POST", "/api/media-organize", {"organize": True})
        self.assertEqual(status, 200, result)
        return result

    def test_moves_bound_files_and_keeps_old_urls_and_backups(self):
        server = core.server
        server.ensure_dirs()
        cover_name = "1" * 16 + ".jpg"
        background_name = "background_" + "2" * 64 + ".png"
        cover_path = Path(server.COVER_DIR, cover_name)
        cover_path.write_bytes(b"cover")
        Path(server.COVER_DIR, background_name).write_bytes(b"background")
        _, raw, _ = request("POST", "/api/audio", MP3, {"Content-Type": "audio/mpeg"})
        bgm = json.loads(raw)["bgm"]
        audio_name = bgm["src"].rsplit("/", 1)[1]
        book = core.sample_work("book")
        book.update(cover="covers/" + cover_name, bgm=bgm,
                    immersiveBackgroundUrl="/covers/" + background_name)
        game = dict(core.sample_work("game"), category="game", bgm=bgm)
        lib = server.default_library()
        lib["works"] = [book, game]
        server.write_library(lib)
        legacy_snapshot = server.snapshot_library(30)
        before = Path(server.LIB_PATH).read_bytes()

        moved = self.organize()
        self.assertEqual((moved["covers"], moved["audio"], moved["missing"], moved["skipped"]), (2, 1, [], []))
        self.assertEqual(Path(server.LIB_PATH).read_bytes(), before)
        self.assertFalse(cover_path.exists())
        self.assertTrue(Path(server.COVER_DIR, "book", cover_name).is_file())
        self.assertTrue(Path(server.AUDIO_DIR, "shared", audio_name).is_file())
        self.assertEqual((self.organize()["covers"], self.organize()["audio"]), (0, 0))
        self.assertEqual(core.http("GET", "/covers/" + cover_name), (200, b"cover"))
        self.assertEqual(core.http("GET", "/covers/" + background_name), (200, b"background"))
        self.assertEqual(request("GET", bgm["src"], headers={"Range": "bytes=3-8"})[:2], (206, MP3[3:9]))
        self.assertEqual(request("HEAD", bgm["src"])[0], 200)

        with zipfile.ZipFile(moved["backup"]) as backup:
            self.assertEqual(backup.read("library.json"), before)
            self.assertEqual(backup.read("audio/" + audio_name), MP3)
        status, exported = core.http("GET", "/api/export?covers=1")
        self.assertEqual(status, 200)
        with zipfile.ZipFile(io.BytesIO(exported)) as archive:
            self.assertEqual(archive.getinfo("library.json").compress_type, zipfile.ZIP_DEFLATED)
            for key in ("covers/" + background_name, "audio/" + audio_name):
                self.assertEqual(archive.getinfo(key).compress_type, zipfile.ZIP_STORED)
            self.assertEqual(archive.read("covers/" + background_name), b"background")
            self.assertEqual(archive.read("audio/" + audio_name), MP3)
        Path(server.AUDIO_DIR, "shared", audio_name).unlink()
        status, result = core.http_json("POST", "/api/import", {
            "mode": "replace", "zip": base64.b64encode(exported).decode("ascii"),
        })
        self.assertEqual(status, 200, result)
        self.assertEqual(result["audio"], 1)
        self.assertTrue(Path(server.AUDIO_DIR, "shared", audio_name).is_file())
        status, result = core.http_json("POST", "/api/backups/restore", {
            "kind": "write", "name": os.path.basename(legacy_snapshot), "confirm": "恢复",
        })
        self.assertEqual(status, 200, result)
        self.assertEqual(core.http("GET", "/covers/" + cover_name), (200, b"cover"))

    def test_text_edits_skip_relocation_and_shared_files_follow_membership(self):
        server = core.server
        server.ensure_dirs()
        for name in ("book.jpg", "series.jpg", "other.jpg"):
            Path(server.COVER_DIR, name).write_bytes(b"image")
        lib = server.default_library()
        lib["works"] = [dict(core.sample_work("w"), cover="covers/book.jpg", seriesLinks=[{"id":"s"}]),
                        dict(core.sample_work("other"), cover="covers/other.jpg")]
        lib["series"] = [{"id":"s", "name":"test", "cover":"covers/series.jpg"}]
        server.write_library(lib)
        self.organize()
        with patch.object(server, "media_relocation_plan", wraps=server.media_relocation_plan) as plan:
            for method, path, data in [
                ("POST", "/api/works/w/rating", {"score":9}),
                ("POST", "/api/works/w/experience", {"content":"text"}),
                ("POST", "/api/series/s/rating", {"score":8}),
                ("PATCH", "/api/works/w", {"title":"edited"}),
                ("PATCH", "/api/series/s", {"summary":"summary"}),
                ("POST", "/api/settings", {"backup_keep":20}),
            ]:
                status, result = core.http_json(method, path, data)
                self.assertEqual(status, 200, result)
                self.assertTrue(result["ok"], result)
            plan.assert_not_called()
        with patch.object(server, "find_media", wraps=server.find_media) as find:
            status, result = core.http_json("PATCH", "/api/works/w", {"category":"movie"})
            self.assertEqual(status, 200, result)
            self.assertEqual({call.args[1] for call in find.call_args_list}, {"book.jpg", "series.jpg"})
        self.assertTrue(Path(server.COVER_DIR, "movie", "series.jpg").exists())
        self.assertEqual(core.http_json("POST", "/api/series/s/members", {"workIds":["other"]})[0], 200)
        self.assertTrue(Path(server.COVER_DIR, "shared", "series.jpg").exists())
        self.assertEqual(core.http_json("DELETE", "/api/works/w")[0], 200)
        self.assertTrue(Path(server.COVER_DIR, "book", "series.jpg").exists())

    def test_binary_zip_upload_modes_and_late_crc_error(self):
        server = core.server
        lib = server.default_library()
        lib["works"] = [core.sample_work("original")]
        server.write_library(lib)
        before = Path(server.LIB_PATH).read_bytes()
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("old/library.json", json.dumps({"works":[core.sample_work("incoming")]}))
            archive.writestr("old/covers/one.jpg", b"x" * (server.ZIP_CHUNK_SIZE + 1))
            archive.writestr("old/covers/two.jpg", b"second-image")
        headers = {"Content-Type":"application/zip", "X-Import-Mode":"merge"}
        raw = buf.getvalue()
        for invalid in (raw[:-20], raw.replace(b"second-image", b"broken-image")):
            status, result, _ = request("POST", "/api/import", invalid, headers)
            self.assertEqual(status, 400, result)
            self.assertEqual(Path(server.LIB_PATH).read_bytes(), before)
            self.assertEqual(list(Path(server.COVER_DIR).iterdir()), [])
        for mode, count, covers in [("merge", 2, 2), ("replace", 1, 0)]:
            headers["X-Import-Mode"] = mode
            status, result, _ = request("POST", "/api/import", raw, headers)
            self.assertEqual(status, 200, result)
            self.assertEqual(json.loads(result), {"ok":True, "count":count, "covers":covers, "audio":0})
        self.assertEqual(server.load_library()["works"][0]["id"], "incoming")

    def test_future_binding_and_cleanup_keep_snapshot_only_files(self):
        server = core.server
        server.load_library()
        self.assertIsNone(self.organize()["backup"])
        name = "a" * 16 + ".jpg"
        core.write_raw(os.path.join(server.COVER_DIR, name), "poster")
        status, result = core.http_json("POST", "/api/works", {
            "category": "novel", "draft": {"title": "Novel", "cover": "covers/" + name},
        })
        self.assertEqual(status, 200, result)
        work = result["work"]
        saved = Path(server.COVER_DIR, "novel", name)
        self.assertTrue(saved.is_file())
        self.assertEqual(work["cover"], "covers/" + name)
        self.assertEqual(core.http_json("DELETE", "/api/works/" + work["id"])[0], 200)
        orphan = Path(server.COVER_DIR, "novel", "b" * 16 + ".jpg")
        orphan.write_bytes(b"unused")
        old = time.time() - 2 * server.MEDIA_GRACE_SECONDS
        os.utime(orphan, (old, old))
        status, scanned = core.http_json("GET", "/api/media-cleanup")
        self.assertEqual(status, 200, scanned)
        self.assertEqual(scanned["backupOnly"], 1)
        self.assertEqual([(f["bucket"], f["name"]) for f in scanned["files"]], [("novel", orphan.name)])
        status, staged = core.http_json("POST", "/api/media-cleanup/stage", {"token": scanned["token"]})
        self.assertEqual(status, 200, staged)
        self.assertTrue(saved.is_file())
        self.assertFalse(orphan.exists())
        self.assertTrue(Path(staged["folder"], "covers", "novel", orphan.name).is_file())

    def test_failed_backup_leaves_assets_and_automatic_organization_disabled(self):
        server = core.server
        server.ensure_dirs()
        source = Path(server.COVER_DIR, "poster.jpg")
        source.write_bytes(b"cover")
        lib = server.default_library()
        lib["works"] = [dict(core.sample_work("book"), cover="covers/poster.jpg")]
        server.write_library(lib)
        with patch.object(server, "backup_media_layout", side_effect=OSError("disk full")):
            status, _ = core.http_json("POST", "/api/media-organize", {"organize": True})
        self.assertEqual(status, 500)
        self.assertTrue(source.is_file())
        self.assertFalse(Path(server.MEDIA_LAYOUT_PATH).exists())
