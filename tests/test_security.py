"""HTTP 来源校验、请求大小和远程图片边界回归测试。"""
import json
from pathlib import Path
import socket
import urllib.error
import urllib.request
from unittest import mock

import test_core as core


def raw_request(method, path, body=None, headers=None):
    req = urllib.request.Request(core.BASE_URL + path, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as response:
            return response.status, response.read(), response.headers
    except urllib.error.HTTPError as error:
        return error.code, error.read(), error.headers


class TestSecurityBoundaries(core.ServerCase):
    def assert_internal_error(self, endpoint, function, body):
        fake = 'synthetic-credential'
        message = 'upstream detail ' + r'C:\Users\fixture\library.json' + '\nAuthorization: Bearer ' + fake
        with mock.patch.object(core.server, function, side_effect=OSError(message)):
            status, result = core.http_json('POST', '/api/' + endpoint, body)
        self.assertEqual(status, 500)
        self.assertEqual(result, dict(ok=False, code='INTERNAL_ERROR', error='本地服务暂时失败，请查看日志'))
        log = (Path(core.server.LOG_DIR) / 'app.log').read_text('utf8')
        for value in [endpoint, 'OSError', 'server.py:', '***']:
            self.assertIn(value, log)
        for value in [fake, 'library.json', core.ROOT, core.TMP]:
            self.assertNotIn(value, log)

    def test_tmdb_preview_internal_error(self):
        self.assert_internal_error('tmdb/preview', 'tmdb_request', {})

    def test_tmdb_import_internal_error(self):
        self.assert_internal_error('tmdb/import', 'tmdb_request', {})

    def test_youshu_preview_internal_error(self):
        self.assert_internal_error('youshu/preview', 'validate_youshu_payload', {})

    def test_web_import_internal_error(self):
        self.assert_internal_error('web-import', 'resolve_source_link', {'input': 'https://example.invalid/book'})

    def test_mutations_require_origin_and_json(self):
        body = json.dumps({}).encode()
        status, _, _ = raw_request("POST", "/api/settings", body,
                                   {"Content-Type": "application/json"})
        self.assertEqual(status, 403)
        status, _, _ = raw_request("POST", "/api/settings", body,
                                   {"Content-Type": "application/json", "Origin": "http://evil.example"})
        self.assertEqual(status, 403)
        status, _, _ = raw_request("POST", "/api/settings", body,
                                   {"Content-Type": "application/json", "Origin": core.BASE_URL})
        self.assertEqual(status, 200)
        status, _, _ = raw_request("POST", "/api/clear-data", json.dumps({"confirm": "错误"}).encode(),
                                   {"Content-Type": "application/json"})
        self.assertEqual(status, 403)

    def test_sensitive_routes_reject_missing_and_foreign_origins(self):
        cases = [
            ("POST", "/api/clear-data", {"confirm": "清空全部"}, 200),
            ("POST", "/api/backups/restore", {"confirm": "恢复", "name": "missing.json"}, 404),
            ("POST", "/api/import", {"data": {}, "mode": "merge"}, 400),
            ("POST", "/api/settings", {}, 200),
            ("PATCH", "/api/works/missing", {"title": "x"}, 404),
            ("DELETE", "/api/works/missing", None, 404),
        ]
        for method, path, value, accepted_status in cases:
            body = json.dumps(value).encode() if value is not None else None
            with self.subTest(method=method, path=path):
                status, _, _ = raw_request(method, path, body,
                                           {"Content-Type": "application/json"})
                self.assertEqual(status, 403)
                status, _, _ = raw_request(method, path, body,
                                           {"Content-Type": "application/json", "Origin": "http://evil.example"})
                self.assertEqual(status, 403)
                status, _, _ = raw_request(method, path, body,
                                           {"Content-Type": "application/json", "Origin": core.BASE_URL})
                self.assertEqual(status, accepted_status)

    def test_one_time_token_allows_originless_automation_once(self):
        status, raw, _ = raw_request("GET", "/api/bootstrap")
        self.assertEqual(status, 200)
        token = json.loads(raw)["csrfToken"]
        headers = {"Content-Type": "application/json", "X-PEA-CSRF": token}
        status, _, response_headers = raw_request("POST", "/api/settings", b"{}", headers)
        self.assertEqual(status, 200)
        next_token = response_headers.get("X-PEA-CSRF")
        self.assertTrue(next_token and next_token != token)
        status, _, _ = raw_request("POST", "/api/settings", b"{}", headers)
        self.assertEqual(status, 403)
        status, _, _ = raw_request("POST", "/api/settings", b"{}",
                                   {"Content-Type": "application/json", "X-PEA-CSRF": next_token})
        self.assertEqual(status, 200)

    def test_json_request_limit_returns_413(self):
        from archive_core.http_api import MAX_JSON_BODY
        raw = b"{" + b'"padding":"' + b"x" * (MAX_JSON_BODY + 64) + b'"}'
        status, _, _ = raw_request("POST", "/api/settings", raw,
                                   {"Content-Type": "application/json", "Origin": core.BASE_URL})
        self.assertEqual(status, 413)

    def test_background_download_rejects_private_and_loopback_targets(self):
        for url in ("http://127.0.0.1/a.png", "http://10.0.0.1/a.png", "http://localhost/a.png"):
            with self.assertRaises(ValueError):
                core.server.download_background_image(url)

    def test_background_redirect_rechecks_private_target(self):
        class Response:
            status = 302

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def getheader(self, name):
                return "http://127.0.0.1/private.png" if name == "Location" else None

        class Connection:
            def request(self, *args, **kwargs):
                pass

            def getresponse(self):
                return Response()

            def close(self):
                pass

        with mock.patch.object(core.server, "_public_connection", return_value=Connection()) as connect:
            with self.assertRaises(core.server.ImageFailure):
                core.server._public_background_image("https://example.com/a.png", 2, 1024)
        connect.assert_called_once()

    def test_background_dns_rebinding_is_rejected_on_redirect(self):
        class Response:
            status = 302

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def getheader(self, name):
                return "http://internal.example/private.png" if name == "Location" else None

        connection = mock.Mock()
        connection.getresponse.return_value = Response()
        sock = mock.Mock()
        public = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]
        public[0] = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 80))
        private = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.4", 80))]
        with mock.patch.object(core.server.socket, "getaddrinfo", side_effect=[public, private]) as resolve, \
             mock.patch.object(core.server.socket, "socket", return_value=sock), \
             mock.patch.object(core.server.http.client, "HTTPConnection", return_value=connection):
            with self.assertRaises(core.server.ImageFailure):
                core.server._public_background_image("http://example.com/a.png", 2, 1024)
        self.assertEqual(resolve.call_count, 2)
        sock.connect.assert_called_once_with(public[0][4])

    def test_background_dns_mixed_addresses_are_rejected(self):
        addresses = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.2", 443)),
        ]
        with mock.patch.object(core.server.socket, "getaddrinfo", return_value=addresses):
            with self.assertRaises(core.server.ImageFailure):
                core.server._public_background_image("https://example.com/a.png", 2, 1024)

    def test_external_http_response_limit(self):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.read.return_value = b"x" * (core.server.EXTERNAL_RESPONSE_LIMIT + 1)
        opener = mock.Mock()
        opener.open.return_value = response
        with mock.patch.object(core.server, "build_opener", return_value=opener):
            with self.assertRaises(ValueError):
                core.server.http_get("https://example.com/data")

