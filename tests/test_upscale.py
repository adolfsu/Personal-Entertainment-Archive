"""Regression checks for grouped background upscaling on an isolated archive."""
import hashlib
import io
import json
import struct
import tempfile
import zlib
from pathlib import Path
from unittest import mock

import test_core as core

server = core.server


def png(w, h, color=b"\x55\x88\xaa"):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress((b"\0" + color * w) * h)) + chunk(b"IEND", b""))


class TestUpscale(core.ServerCase):
    def setUp(self):
        super().setUp()
        self.httpd.upscale = server.UpscaleJobs()
        self.raw = png(67, 42)
        self.url = server.save_uploaded_immersive_image(self.raw)["url"]
        self.other = server.save_uploaded_immersive_image(png(30, 1440))["url"]
        self.alias = "covers/old.png"
        server.store_media("covers", "old.png", self.raw)
        lib = server.load_library()
        first, second = core.sample_work("a"), core.sample_work("b")
        first.update(cover=self.url, immersiveBackgroundUrls=[self.url, self.other],
                     immersiveBackgroundUrl=self.url, experiences=[{"imageUrls": [self.url]}])
        second["immersiveBackgroundUrl"] = self.alias
        lib["works"] = [first, second]
        lib["series"] = [{"id": "s", "name": "系列", "immersiveBackgroundUrl": self.url}]
        server.write_library(lib)

    def test_catalog_counts_by_content_and_height_and_shows_exclusions(self):
        lib = server.load_library()
        slots = [self.url, self.other, "/covers/missing.png", "https://example.org/remote.jpg"]
        for h in (899, 900, 1259, 1260, 1799, 1800, 2399, 2400):
            slots.append(server.save_uploaded_immersive_image(png(13, h))["url"])
        lib["works"][0]["immersiveBackgroundUrls"] = slots
        server.write_library(lib)
        status, result = core.http_json("GET", "/api/upscale/catalog")
        self.assertEqual(status, 200)
        self.assertEqual([g["count"] for g in result["groups"]], [2, 2, 3, 2, 1])
        self.assertEqual(result["groups"][2]["eligible"]["1440"], 1)
        self.assertEqual(result["excluded"], {"文件缺失": 1, "外链": 1})
        status, _ = core.http_json("POST", "/api/upscale/start", {})
        self.assertEqual(status, 400)

    def test_rotation_and_animation_metadata(self):
        # One real GIF frame, then two frames with the same palette.
        header = bytes.fromhex("47494638396101000100800000000000ffffff")
        frame = bytes.fromhex("2c0000000001000100000202440100")
        self.assertEqual(server.upscale_metadata(header + frame + b";"), (1, ""))
        self.assertEqual(server.upscale_metadata(header + frame * 2 + b";"), (1, "动图"))
        self.assertEqual(server.upscale_metadata(header + frame[:-2]), (1, "图片无法读取"))
        tiff = b"Exif\0\0II*\0\x08\0\0\0" + struct.pack("<HHHIH", 1, 274, 3, 1, 6) + bytes(6)
        from PIL import Image
        stream = io.BytesIO()
        Image.new("RGB", (1400, 600)).save(stream, "JPEG", exif=tiff)
        jpeg = stream.getvalue()
        rotated = server.save_uploaded_immersive_image(jpeg)["url"]
        lib = server.load_library()
        lib["works"][0]["immersiveBackgroundUrls"].append(rotated)
        server.write_library(lib)
        _, rows = server.upscale_inventory()
        row = rows[hashlib.sha256(jpeg).hexdigest()]
        self.assertEqual((row["orientation"], row["displayHeight"], row["group"]), (6, 1400, "1440p"))

    def test_commit_preserves_concurrent_edits_legacy_and_shared_uses_and_undo(self):
        _, rows = server.upscale_inventory()
        digest = hashlib.sha256(self.raw).hexdigest()
        row = rows[digest]
        out = png(1723, 1080)
        name = "background_" + hashlib.sha256(out).hexdigest() + ".png"
        new = "/covers/" + name
        lib = server.load_library()
        lib["works"][0]["immersiveBackgroundUrls"].reverse()
        lib["works"][0]["title"] = "同时改名"
        lib["series"][0]["immersiveBackgroundUrl"] = self.other
        lib["works"].append(dict(id="new", immersiveBackgroundUrl=self.url))
        server.write_library(lib)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / name
            path.write_bytes(out)
            history = server.write_snapshots()
            before = Path(server.LIB_PATH).read_bytes()
            with mock.patch.object(server, "store_media", side_effect=OSError("full")):
                with self.assertRaises(OSError):
                    server.commit_upscale([(row, path, name)])
            self.assertEqual(server.write_snapshots(), history)
            self.assertEqual(Path(server.LIB_PATH).read_bytes(), before)
            self.assertEqual(server.commit_upscale([(row, path, name)]), (1, 2))
            self.assertEqual(server.commit_upscale([(row, path, name)]), (0, 0))
        after = server.load_library()
        self.assertEqual(after["works"][0]["immersiveBackgroundUrls"], [self.other, new])
        self.assertEqual(after["works"][0]["immersiveBackgroundUrl"], self.other)
        self.assertEqual(after["works"][0]["title"], "同时改名")
        self.assertEqual(after["works"][0]["cover"], self.url)
        self.assertEqual(after["works"][0]["experiences"], [{"imageUrls": [self.url]}])
        self.assertEqual(after["works"][1]["immersiveBackgroundUrl"], new)
        self.assertEqual(after["works"][2]["immersiveBackgroundUrl"], self.url)
        self.assertEqual(after["series"][0]["immersiveBackgroundUrl"], self.other)
        self.assertEqual(core.http("GET", self.url)[1], self.raw)
        snapshot = next(Path(server.BACKUP_DIR).glob("library_*.json"))
        self.assertEqual(json.loads(snapshot.read_bytes()), lib)

    def test_failed_cancelled_and_stale_jobs_keep_originals(self):
        catalog, rows = server.upscale_inventory()
        group = catalog["groups"][0]
        job = self.httpd.upscale
        row = next(r for r in rows.values() if r["group"] == group["id"])
        original = Path(server.LIB_PATH).read_bytes()
        with mock.patch.object(server, "render_upscale", side_effect=ValueError("bad input")):
            self.assertIn("失败 1 张", job.batch(None, [row], 1440))
        with mock.patch.object(server, "render_upscale", side_effect=lambda *a: (job.stop(), a[-1]())):
            with self.assertRaises(server.UpscaleCancelled):
                job.batch(None, [row], 1440)
        job.run("start", dict(group=group["id"], height=1440, token="old"))
        self.assertIn("已有变化", job.status()["message"])
        self.assertEqual(Path(server.LIB_PATH).read_bytes(), original)

    def test_progress_stops_at_failed_image_and_commits_only_preceding_images(self):
        lib = server.load_library()
        extra = []
        for key, title in [('c', '第二部'), ('d', '第三部')]:
            raw = png(64, 32, key.encode() * 3)
            url = server.save_uploaded_immersive_image(raw)['url']
            lib['works'].append(dict(core.sample_work(key, title), immersiveBackgroundUrl=url))
            extra.append(url)
        server.write_library(lib)
        group = server.upscale_inventory()[0]['groups'][0]
        job = self.httpd.upscale
        job.tested = True
        progress = []

        def render(component, stage, raw, row, height, check):
            status, state = core.http_json('GET', '/api/upscale/status')
            self.assertEqual(status, 200)
            progress.append((state['phase'], state['done'], state['total'], state['current']))
            if len(progress) == 2:
                raise ValueError('internal upstream ' + str(stage))
            return png(1723, height), '.png'

        with mock.patch.object(server, 'prepare_upscale_component', return_value=None), \
             mock.patch.object(server, 'render_upscale', side_effect=render):
            job.run('start', dict(group=group['id'], height=1080, token=group['token']))
        self.assertEqual(progress, [('running', 0, 3, 1), ('running', 1, 3, 2)])
        state = job.status()
        self.assertEqual((state['phase'], state['active'], state['done'], state['saved']), ('failed', False, 1, 1))
        report = state['report']
        self.assertEqual(report['title'], '第二部')
        self.assertIn('第 2 张', report['record'])
        self.assertNotIn('internal upstream', str(state))
        self.assertNotIn('pea-upscale-', str(state))
        works = server.load_library()['works']
        self.assertNotEqual(works[0]['immersiveBackgroundUrl'], self.url)
        self.assertEqual([w['immersiveBackgroundUrl'] for w in works[-2:]], extra)

    def test_commit_failure_reports_local_data_without_exposing_paths(self):
        group = server.upscale_inventory()[0]['groups'][0]
        job = self.httpd.upscale
        job.tested = True
        with mock.patch.object(server, 'prepare_upscale_component', return_value=None), \
             mock.patch.object(server, 'render_upscale', return_value=(png(1723, 1080), '.png')), \
             mock.patch.object(server, 'commit_upscale', side_effect=OSError(server.LIB_PATH)):
            job.run('start', dict(group=group['id'], height=1080, token=group['token']))
        state = job.status()
        self.assertEqual(state['phase'], 'failed')
        self.assertEqual(state['report']['category'], '本地数据问题')
        self.assertEqual(state['report']['record'], '保存图片及绑定')
        self.assertNotIn('library.json', str(state))

    def test_partial_download_cannot_replace_a_usable_component(self):
        with tempfile.TemporaryDirectory() as temp:
            dest = Path(temp) / "component"
            files = {"bin/a": (1, hashlib.sha256(b"a").hexdigest()), "bin/b": (1, "0" * 64)}
            with mock.patch.multiple(server, upscale_component=lambda: dest, upscale_locations=lambda: [],
                                     UPSCALE_FILES=files, fetch_upscale_file=mock.Mock(side_effect=[b"a", b"wrong"])):
                with self.assertRaises(ValueError):
                    server.prepare_upscale_component("", True, lambda _: None, lambda: None)
            self.assertFalse(dest.exists())
