"""封面包只使用临时生成的图片和内存 WebDAV。"""
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

try:
    from PIL import Image
except ImportError:
    raise unittest.SkipTest("封面包测试需要 Pillow；请安装 requirements-test.txt") from None

from archive_core import cover_pack


class MemoryDAV:
    def __init__(self, destination="mock"):
        self.destination = destination
        self.files = {}
        self.fail_at = None

    def upload(self, name, data):
        if self.fail_at == len(self.files):
            raise ValueError("模拟断网")
        if name in self.files:
            raise FileExistsError(name)
        self.files[name] = data

    def manifest(self, result):
        return json.loads(self.files["covers/" + result["manifest"]])


class CoverPackTests(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.cache = Path(sandbox.name) / "cache"
        self.covers = Path(sandbox.name) / "covers"
        (self.covers / "movie").mkdir(parents=True)
        self.lib = {"works": [{"id": "w_a", "cover": "covers/one.jpg"},
                              {"id": "w_b", "cover": "/covers/two.png"}]}
        Image.new("RGB", (600, 900), "red").save(self.covers / "movie" / "one.jpg", comment=b"private")
        Image.new("RGBA", (90, 80), (0, 0, 0, 0)).save(self.covers / "two.png")

    def export(self, reader=None):
        data = cover_pack.export_zip(self.lib, "rev", reader or self.covers, self.cache)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            self.assertIsNone(archive.testzip())
            files = {name: archive.read(name) for name in archive.namelist()}
        return json.loads(files.pop("covers-manifest.json")), files

    def sync(self, client, revision="rev"):
        return cover_pack.sync(self.lib, revision, self.covers, self.cache, client)

    def check_files(self, manifest, files):
        self.assertEqual(set(manifest), {"protocolVersion", "type", "baseRevision", "generatedAt", "items", "skipped"})
        self.assertEqual((manifest["protocolVersion"], manifest["type"]), (1, "cover_pack_manifest"))
        self.assertIsNotNone(datetime.fromisoformat(manifest["generatedAt"]).tzinfo)
        self.assertCountEqual([w["id"] for w in self.lib["works"]],
                              [row["workId"] for row in manifest["items"] + manifest["skipped"]])
        for item in manifest["items"]:
            self.assertEqual(set(item), {"workId", "file", "sha256", "width", "height", "bytes"})
            raw = files[item["file"]]
            self.assertEqual(item["sha256"], hashlib.sha256(raw).hexdigest())
            self.assertEqual(item["bytes"], len(raw))
            self.assertLessEqual(len(raw), 500 * 1024)
            with Image.open(io.BytesIO(raw)) as image:
                self.assertEqual(image.format, "JPEG")
                self.assertEqual(image.size, (item["width"], item["height"]))
                self.assertLessEqual(image.width, 300)
                self.assertNotIn("comment", image.info)
                image.verify()

    def test_zip_formats_dimensions_and_skipped(self):
        Image.new("RGB", (400, 100), "blue").save(self.covers / "three.webp")
        Image.new("RGB", (32, 40), "green").save(self.covers / "four.gif")
        (self.covers / "broken.png").write_bytes(b"not a png")
        self.lib["works"].extend([{"id": "w_c", "cover": "covers/three.webp"},
                                  {"id": "w_d", "cover": "covers/four.gif"},
                                  {"id": "no"}, {"id": "bad", "cover": "covers/broken.png"},
                                  {"id": "gone", "cover": "covers/lost.jpg"}])
        manifest, files = self.export()
        self.check_files(manifest, files)
        self.assertEqual(manifest["baseRevision"], "rev")
        self.assertEqual(set(files), {"w_a.jpg", "w_b.jpg", "w_c.jpg", "w_d.jpg"})
        self.assertEqual([(item["width"], item["height"]) for item in manifest["items"]],
                         [(300, 450), (90, 80), (300, 75), (32, 40)])
        with Image.open(io.BytesIO(files["w_b.jpg"])) as image:
            self.assertEqual(image.getpixel((0, 0)), (255, 255, 255))
        self.assertEqual({item["workId"] for item in manifest["skipped"] if item["reason"]}, {"no", "bad", "gone"})

    def test_only_local_filenames_are_passed_to_server_reader(self):
        self.lib["works"] = [{"id": "ok", "cover": "/covers/two%2Epng?version=3"},
                             {"id": "../escape", "cover": "covers/two.png"},
                             {"id": "remote", "cover": "https://host/covers/two.png"},
                             {"id": "outside", "cover": "covers/..%2Ftwo.png"}]
        reader = Mock(return_value=(self.covers / "two.png").read_bytes())
        manifest, files = self.export(reader)
        reader.assert_called_once_with("two.png")
        self.assertEqual(list(files), ["ok.jpg"])
        self.check_files(manifest, files)

    def test_ambiguous_legacy_ids_are_skipped_instead_of_reusing_another_cover(self):
        self.lib['works'].append({'id': 'W_A', 'cover': 'covers/two.png'})
        manifest, files = self.export()
        self.assertEqual(list(files), ['w_b.jpg'])
        self.assertEqual([row['workId'] for row in manifest['skipped']], ['w_a', 'W_A'])
        self.check_files(manifest, files)

    def test_cache_reuses_unchanged_jpegs_and_repairs_corruption(self):
        original, files = self.export()
        with patch.object(cover_pack, "_thumbnail", wraps=cover_pack._thumbnail) as render:
            self.assertEqual(self.export()[1], files)
            render.assert_not_called()
            Image.new("RGB", (90, 80), "blue").save(self.covers / "two.png")
            changed, images = self.export()
            self.assertEqual(render.call_count, 1)
            self.assertEqual(files["w_a.jpg"], images["w_a.jpg"])
            self.assertNotEqual(files["w_b.jpg"], images["w_b.jpg"])
            self.check_files(changed, images)
            (self.cache / (original["items"][0]["sha256"] + ".jpg")).write_bytes(b"damaged")
            self.assertEqual(self.export()[1], images)
            self.assertEqual(render.call_count, 2)

    def test_oversize_retries_once_and_records_failure(self):
        huge = b"a" * (500 * 1024 + 1)
        with patch.object(cover_pack, "_jpeg", return_value=huge) as encode:
            manifest, files = self.export()
        self.assertEqual([call.args[1] for call in encode.call_args_list], [80, 55, 80, 55])
        self.assertFalse(files)
        self.assertEqual(len(manifest["skipped"]), 2)
        self.assertTrue(all("500 KB" in row["reason"] for row in manifest["skipped"]))

    def test_sync_after_zip_updates_one_image_and_keeps_old_version(self):
        client = MemoryDAV()
        self.export()
        with patch.object(cover_pack, "_thumbnail", wraps=cover_pack._thumbnail) as render:
            first = self.sync(client)
            self.assertEqual(first["uploaded"], 2)
            self.assertRegex(first["manifest"], r"^covers-manifest_\d{8}_\d{6}_\d{6}\.json$")
            old = client.files.copy()
            self.assertFalse(self.sync(client)["manifestUploaded"])
            self.assertEqual(client.files, old)
            render.assert_not_called()
            Image.new("RGB", (90, 80), "blue").save(self.covers / "two.png")
            result = self.sync(client, "rev2")
            self.assertEqual(render.call_count, 1)
        self.assertEqual((result["uploaded"], result["count"], result["skipped"]), (1, 2, 0))
        manifest = client.manifest(result)
        self.assertEqual(manifest["baseRevision"], "rev2")
        self.check_files(manifest, {name.removeprefix("covers/"): data for name, data in client.files.items()})
        second = manifest["items"][1]
        self.assertEqual(second["file"], f'w_b_{second["sha256"][:12]}.jpg')
        self.assertEqual(len(client.files), len(old) + 2)
        self.assertTrue(all(client.files[name] == data for name, data in old.items()))
        self.assertEqual(self.sync(MemoryDAV("other"))["uploaded"], 2)
        self.lib["works"][0]["cover"] = ""
        removed = self.sync(client, "rev3")
        self.assertEqual((removed["uploaded"], removed["skipped"]), (0, 1))
        self.assertEqual(client.manifest(removed)["skipped"][0]["workId"], "w_a")

    def test_upload_interruption_resumes_before_publishing_manifest(self):
        client = MemoryDAV()
        for fail_at in (1, 2):
            client.fail_at = fail_at
            with self.assertRaisesRegex(ValueError, "模拟断网"):
                self.sync(client)
            self.assertTrue(all(name.endswith(".jpg") for name in client.files))
        client.fail_at = None
        result = self.sync(client)
        self.assertEqual(result["uploaded"], 0)
        self.assertEqual(len(client.files), 3)
        self.assertEqual(list(client.files)[-1], "covers/" + result["manifest"])

    def test_existing_remote_file_is_never_replaced_without_local_history(self):
        client = MemoryDAV()
        client.files["covers/w_a.jpg"] = b"previous image"
        manifest = client.manifest(self.sync(client))
        self.assertRegex(manifest["items"][0]["file"], r"^w_a_[0-9a-f]{12}\.jpg$")
        self.assertEqual(client.files["covers/w_a.jpg"], b"previous image")
