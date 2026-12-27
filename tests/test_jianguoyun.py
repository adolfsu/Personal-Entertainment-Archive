"""隔离的本机配置与模拟 WebDAV 服务。禁止发出真实网络请求。"""
import base64
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

from archive_core import jianguoyun as dav


class Response(io.BytesIO):
    def __init__(self, status, body=b"", **headers):
        super().__init__(body)
        self.status = status
        self.headers = headers

    def getheader(self, key):
        return self.headers.get(key)


class WebDAVTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="pea-dav-")
        self.addCleanup(temp.cleanup)
        self.app = Path(temp.name) / "app"
        self.env = {"PEA_PROVIDER_CONFIG_DIR": str(Path(temp.name) / "config")}
        self.config = dav.Config(self.app, self.env)
        self.password = "synthetic.password.fixture"
        self.options = dict(account="tester@example.invalid", password=self.password)
        self.client = self.config.client(self.options)
        self.bundle = "operation_bundle_20261223_091122_123456_abc123def456.json"
        self.output = "operation_result_abc123def456.json"
        mock = patch.object(dav.http.client, "HTTPSConnection")
        self.https = mock.start()
        self.addCleanup(mock.stop)
        self.connection = self.https.return_value
        self.request = self.connection.request

    def replies(self, *responses):
        self.connection.getresponse.side_effect = [Response(r) if isinstance(r, int) else r for r in responses]

    def calls(self):
        return [(call.args[0], call.args[1]) for call in self.request.call_args_list]

    def test_configuration_and_unsaved_test_are_local(self):
        self.assertFalse(self.config.status()["configured"])
        with self.assertRaisesRegex(ValueError, "尚未配置"):
            self.config.client()
        self.replies(201, 405, 404)
        self.client.test()
        self.assertFalse(self.config.path.exists())
        self.assertEqual(self.calls(), [("MKCOL", "/dav/PEA-Exchange/"), ("MKCOL", "/dav/PEA-Exchange/from-local/"),
                                        ("PROPFIND", "/dav/PEA-Exchange/from-assistant/")])
        saved = self.config.configure(self.options)
        self.assertTrue(saved["configured"])
        self.assertTrue(self.config.configure({"password": ""})["configured"])
        self.assertNotIn(self.password, json.dumps(saved))
        self.assertNotIn(self.password, repr(self.client))
        self.assertNotIn(self.password, self.config.path.read_text(encoding="utf-8"))
        self.assertFalse(self.app.exists())
        fresh = dav.Config(self.app, self.env)
        self.assertEqual(fresh.status()["configured"], dav._DPAPI)
        if dav._DPAPI:
            self.assertEqual(fresh.client(), self.client)
            self.assertEqual(saved["credentialSource"], "dpapi")
        self.config.configure({"folder": "个人 交换"})
        self.assertNotEqual(self.config.client().destination, self.client.destination)
        self.assertEqual(self.client.folder, "PEA-Exchange")
        self.assertFalse(self.config.configure({"clearPassword": True})["configured"])
        self.assertFalse(dav.Config(self.app, self.env).status()["configured"])

    @patch.object(dav, "_DPAPI", False)
    def test_session_only_and_atomic_config_failure(self):
        self.assertEqual(self.config.configure(self.options)["credentialSource"], "session")
        self.assertFalse(dav.Config(self.app, self.env).status()["configured"])
        with patch.object(dav.storage.os, "replace", side_effect=OSError(self.password)):
            with self.assertRaisesRegex(ValueError, "无法保存") as caught:
                self.config.configure({"folder": "other"})
        self.assertNotIn(self.password, str(caught.exception))
        self.assertEqual(self.config.client(), self.client)
        self.assertEqual(dav.Config(self.app, self.env).status()["folder"], self.client.folder)
        self.assertEqual(list(self.config.path.parent.iterdir()), [self.config.path])

    def test_unsafe_path_and_credential_reuse_are_rejected_before_network(self):
        self.config.configure(self.options)
        for url in ("http://dav.invalid/", f"https://user:{self.password}@dav.invalid/", "https://dav.invalid/%2e%2e/",
                    "https://dav.invalid/dav?x", "https://dav.invalid/#x", "https://dav.invalid/%252F/", "https://new.invalid/"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.config.client({"url": url})
        for folder in ("..", "a/b", "\\outside", "%2F", "bad\nname", ""):
            with self.assertRaises(ValueError):
                self.config.configure({"folder": folder})
        for name in ("../from-assistant/x", "from-assistant/" + self.bundle, "covers/../file.jpg",
                     "covers/%2E%2E%2Fphoto.jpg", "covers/.tmp-123", "covers/unsafe\\file.jpg", "random.json"):
            with self.assertRaises(ValueError):
                self.client.upload(name, b"fixture")
            with self.assertRaises(ValueError):
                self.client.download(name)
        self.https.assert_not_called()

    def test_list_and_download_are_confined_to_inbox(self):
        client = self.config.client(dict(self.options, folder="我的 交换"))
        prefix = "/dav/" + quote(client.folder) + "/from-assistant/"
        hrefs = [prefix, prefix + self.bundle, "https://dav.jianguoyun.com" + prefix + self.bundle,
                 prefix + self.bundle + ".tmp", prefix + "nested/" + self.bundle, prefix + "%2f" + self.bundle,
                 prefix + "old.json", "/dav/elsewhere/" + self.bundle, "https://other.invalid" + prefix + self.bundle]
        rows = "".join(f"<d:response><d:href>{value}</d:href></d:response>" for value in hrefs)
        xml = f'<d:multistatus xmlns:d="DAV:">{rows}</d:multistatus>'.encode()
        self.replies(Response(207, xml), Response(200, b'{"test":1}'))
        self.assertEqual(client.list_bundles(), [self.bundle])
        self.assertEqual(client.download(self.bundle), b'{"test":1}')
        self.assertEqual(self.calls(), [("PROPFIND", prefix), ("GET", prefix + self.bundle)])
        self.assertEqual(self.request.call_args_list[0].kwargs["headers"]["Depth"], "1")
        for call in self.request.call_args_list:
            auth = base64.b64encode((client.account + ":" + self.password).encode()).decode()
            self.assertEqual(call.kwargs["headers"]["Authorization"], "Basic " + auth)
            self.assertNotIn(self.password, call.args[1])

    def test_truncated_download_malformed_listing_and_limit(self):
        self.replies(Response(200, b"{}", **{"Content-Length": "12"}), Response(200, bytes(2_000_001)),
                     Response(207, b"<unfinished"), Response(200, b"<html/>"), 206)
        with self.assertRaisesRegex(ValueError, "不完整"):
            self.client.download(self.bundle)
        with self.assertRaisesRegex(ValueError, "过大"):
            self.client.download(self.bundle)
        for _ in range(2):
            with self.assertRaisesRegex(ValueError, "目录响应无效"):
                self.client.list_bundles()
        with self.assertRaises(ValueError):
            self.client.download(self.bundle)

    def test_unique_temporary_put_then_no_overwrite_move_and_covers(self):
        self.replies(405, 405, 201, 201, 201, 201, 201, 201, 201)
        names = [self.output, "covers/作品 1.jpg", "covers/covers-manifest_20261223_201122_002345.json"]
        for name in names:
            self.client.upload(name, b"fixture")
        self.assertEqual([method for method, _ in self.calls()],
                         ["MKCOL", "MKCOL", "PUT", "MOVE", "MKCOL", "PUT", "MOVE", "PUT", "MOVE"])
        self.assertEqual(self.calls()[4][1], "/dav/PEA-Exchange/from-local/covers/")
        temps = set()
        for i, name in zip((2, 5, 7), names):
            put, move = self.request.call_args_list[i:i + 2]
            self.assertRegex(put.args[1], r"/from-local/(covers/)?\.tmp-[0-9a-f]{32}$")
            temps.add(put.args[1])
            self.assertEqual(put.args[1], move.args[1])
            self.assertEqual(put.args[2], b"fixture")
            self.assertEqual(put.kwargs["headers"]["If-None-Match"], "*")
            self.assertEqual(move.kwargs["headers"]["Overwrite"], "F")
            self.assertEqual(move.kwargs["headers"]["Destination"],
                             "https://dav.jianguoyun.com/dav/PEA-Exchange/from-local/" + quote(name))
        self.assertEqual(len(temps), 3)

    def test_move_unsupported_falls_back_only_to_conditional_put(self):
        self.replies(405, 405, 201, 501, 201, 204)
        name = "mirror_snapshot_20261223_201122_001122.json"
        self.client.upload(name, b"fixture")
        self.assertEqual([method for method, _ in self.calls()], ["MKCOL", "MKCOL", "PUT", "MOVE", "PUT", "DELETE"])
        self.assertEqual(self.calls()[4][1], "/dav/PEA-Exchange/from-local/" + name)
        self.assertEqual(self.request.call_args_list[4].kwargs["headers"]["If-None-Match"], "*")
        self.assertEqual(self.calls()[2][1], self.calls()[5][1])

    def test_conflict_does_not_replace_existing_object(self):
        digest = base64.b64encode(hashlib.sha256(b"fixture").digest()).decode()
        self.replies(405, 405, 201, 412, 200, 204, 201, 405, 412, 200, 204,
                     201, 412, Response(200, **{"Content-Digest": f"sha-256=:{digest}:"}), 204)
        for _ in range(2):
            with self.assertRaises(FileExistsError):
                self.client.upload(self.output, b"fixture")
        self.client.upload(self.output, b"fixture")
        for method, path in self.calls():
            if method == "DELETE":
                self.assertIn("/.tmp-", path)
            self.assertNotEqual(method, "GET")

    def test_failed_put_never_moves_and_auth_errors_never_trigger_fallback(self):
        self.replies(405, 405, 507, 201, 403, 204)
        with self.assertRaisesRegex(ValueError, "空间不足"):
            self.client.upload(self.output, b"fixture")
        self.assertEqual(self.calls()[-1][0], "PUT")
        with self.assertRaisesRegex(ValueError, "应用密码"):
            self.client.upload(self.output, b"fixture")
        self.assertEqual([method for method, _ in self.calls()], ["MKCOL", "MKCOL", "PUT", "PUT", "MOVE", "DELETE"])

    def test_errors_are_sanitized_and_redirects_not_followed(self):
        self.replies(OSError(self.password), TimeoutError(self.password), Response(401, self.password.encode()),
                     Response(302, Location="https://other.invalid/"), 429)
        for text in ("网络", "超时", "应用密码", "重定向", "频率"):
            with self.assertRaisesRegex(ValueError, text) as caught:
                self.client.list_bundles()
            self.assertNotIn(self.password, str(caught.exception))
        self.assertEqual(self.https.call_count, 5)
        self.assertTrue(all(call.args[0] == "dav.jianguoyun.com" for call in self.https.call_args_list))


if __name__ == "__main__":
    unittest.main()
