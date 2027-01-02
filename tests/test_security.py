"""HTTP 来源校验、请求大小和远程图片边界回归测试。"""
import io
import json
from pathlib import Path
import socket
import sys
import zlib
import urllib.error
import urllib.request
from unittest import mock

import test_core as core
from test_background_media import png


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



class TestImageSecurity(core.ServerCase):
    url = 'https://posters.example.org/art.png'

    def setUp(self):
        super().setUp()
        core.server.write_library(core.server.default_library())
        self.cache = Path(core.server.IMAGE_CACHE_DIR)
        self.covers = Path(core.server.COVER_DIR)

    def connection(self, body=b'', mime='image/png', *, redirect=None, length=None):
        conn = mock.Mock()
        response = mock.MagicMock(status=302 if redirect else 200)
        response.__enter__.return_value = response
        response.getheader.side_effect = {'Content-Type': mime, 'Location': redirect, 'Content-Length': length}.get
        response.read1.side_effect = io.BytesIO(body).read1
        conn.getresponse.return_value = response
        return conn

    def preview_failure(self, expected, url=None):
        status, result = core.http_json('GET', core.server.image_proxy_url(url or self.url))
        self.assertEqual(status, 502, result)
        self.assertIn(expected, result['error'])
        report = result['report']
        self.assertEqual(report['category'], '封面下载失败')
        self.assertTrue(report['reason'] and report['suggestion'] and report['owner'])
        self.assertNotIn('example.org', str(result))
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_preview_rejects_loopback_private_reserved_and_mapped_redirects(self):
        for target in ('127.0.0.1', '[::1]', '10.0.0.5', '192.168.0.8', '169.254.1.2', '192.0.2.7',
                       '240.0.0.8', '[::ffff:192.168.0.1]', '[2001:db8::1]'):
            redirect = self.connection(redirect='http://' + target + '/private.png')
            with self.subTest(target=target), mock.patch.object(core.server, '_public_connection',
                                                               return_value=redirect) as connect:
                self.preview_failure('非公网')
                connect.assert_called_once()
                redirect.close.assert_called_once()

    def test_preview_rechecks_and_pins_dns_even_for_relative_redirect(self):
        first = self.connection(redirect='/next.png')
        public = (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', 80))
        private = (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('10.0.0.2', 80))
        with mock.patch.object(socket, 'getaddrinfo', side_effect=[[public], [public, private]]) as dns, \
                mock.patch.object(socket, 'socket') as sock, \
                mock.patch.object(core.server.http.client, 'HTTPConnection', return_value=first):
            with self.assertRaisesRegex(core.server.ImageFailure, '非公网'):
                core.server.cache_remote_image('http://posters.example.org/art.png')
            self.assertEqual(dns.call_count, 2)
            sock.return_value.connect.assert_called_once_with(public[4])
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_preview_limits_hops_and_uses_one_deadline(self):
        with mock.patch.object(core.server, '_public_connection', return_value=self.connection(redirect='/p')) as conn:
            self.preview_failure('超过 3 次')
            self.assertEqual(conn.call_count, 4)
            self.assertEqual(len({call.args[1] for call in conn.call_args_list}), 1)
        with mock.patch.object(core.server, '_public_connection', side_effect=TimeoutError):
            self.preview_failure('超时')

    def test_preview_enforces_declared_and_streamed_size_and_truncation(self):
        for connection, error in [(self.connection(length='101'), '大小限制'),
                                  (self.connection(b'x' * 101), '大小限制'),
                                  (self.connection(b'x', length='88'), '不完整')]:
            with mock.patch.object(core.server, 'EXTERNAL_RESPONSE_LIMIT', 100), \
                    mock.patch.object(core.server, '_public_connection', return_value=connection):
                self.preview_failure(error)

    def test_public_sources_cache_reuse_and_local_cover_save(self):
        for url in ('https://image.tmdb.org/t/p/original/poster.png', 'https://img3.doubanio.com/p.png',
                    'https://any-cdn.example.org/image?id=1', 'https://93.184.216.34/a.PNG'):
            with self.subTest(url=url), mock.patch.object(core.server, '_public_connection', side_effect=[
                    self.connection(redirect='https://new-cdn.example.org/poster.png'),
                    self.connection(png(), 'IMAGE/PNG; charset=binary'), self.connection(png())]) as connect:
                endpoint = core.server.image_proxy_url(url)
                for _ in range(2):
                    self.assertEqual(core.http('GET', endpoint), (200, png()))
                saved = core.server.save_cover(url)
                self.assertEqual((Path(core.server.DATA_DIR) / saved).read_bytes(), png())
                self.assertEqual(connect.call_count, 3)
        self.assertEqual(len(list(self.cache.iterdir())), 4)
        self.assertEqual(len(list(self.covers.iterdir())), 1)

    def test_invalid_legacy_cache_is_never_served(self):
        with mock.patch.object(core.server, '_public_connection', return_value=self.connection(png())):
            cached = Path(core.server.cache_remote_image(self.url))
        cached.write_bytes(b'<html>bad cache</html>')
        with mock.patch.object(core.server, '_public_connection', return_value=self.connection(png())) as connect:
            self.assertEqual(core.http('GET', core.server.image_proxy_url(self.url)), (200, png()))
            connect.assert_called_once()
        self.assertEqual(cached.read_bytes(), png())

    def test_bad_content_rejected_in_preview_cover_and_local_uploads(self):
        for raw, mime, ext, reason in [(b'<html>error</html>' * 100, 'image/png', '.png', '无效'),
                                        (b'', 'image/png', '.png', '为空'),
                                        (png(), 'image/jpeg', '.png', 'MIME'),
                                        (png(), 'image/png', '.jpg', '扩展名'),
                                        (png()[:24], 'image/png', '.png', '不完整'),
                                        (png(), 'text/html', '.png', '类型')]:
            url = 'https://images.example.org/poster' + ext
            with self.subTest(reason=reason), mock.patch.object(core.server, '_public_connection',
                                                               side_effect=[self.connection(raw, mime) for _ in range(3)]):
                self.preview_failure(reason, url)
                self.assertIsNone(core.server.save_cover(url))
                with self.assertRaisesRegex(core.server.ImageFailure, reason):
                    core.server._download_image(url, public_limit=4096)
                for path in ('/api/covers/local', '/api/backgrounds/local'):
                    status, response, _ = raw_request('POST', path, raw, {'Origin': core.BASE_URL,
                        'Content-Type': mime, 'X-Image-Extension': ext})
                    self.assertEqual(status, 415 if mime == 'text/html' else 400)
                    report = json.loads(response)['report']
                    self.assertEqual(report['category'], '本地数据问题')
                    self.assertIn(reason, report['reason'])
                self.assertEqual(list(self.covers.iterdir()), [])

    def test_remote_failure_reports_reason_and_keeps_work(self):
        with mock.patch.object(core.server, '_public_connection', return_value=self.connection(png(), 'image/jpeg')):
            status, saved = core.http_json('POST', '/api/works', dict(title='新作品', category='book', coverUrl=self.url))
        self.assertEqual(status, 200, saved)
        self.assertIn('MIME', saved['coverReport']['reason'])
        self.assertEqual(saved['coverReport']['title'], '新作品')
        work, = core.server.load_library()['works']
        self.assertFalse(work['cover'])
        self.assertNotIn('coverReport', work)
        self.assertEqual(list(self.covers.iterdir()), [])

    def test_assistant_failure_includes_specific_sanitized_reason_in_pending_report(self):
        work = dict(category='movie', title='封面测试', coverUrl=self.url)
        bundle = dict(protocolVersion=2, type='operation_bundle', baseRevision=core.server.library_revision(),
                      operations=[dict(op='create_work', clientWorkKey='movie', work=work)])
        status, preview = core.http_json('POST', '/api/assistant/preview', dict(bundle=bundle))
        self.assertEqual(status, 200, preview)
        with mock.patch.object(core.server, '_public_connection', return_value=self.connection(png(), 'image/jpeg')):
            status, receipt = core.http_json('POST', '/api/assistant/apply', preview)
        self.assertEqual(status, 200, receipt)
        self.assertEqual(receipt['coverSummary']['failed'], 1)
        report, = core.http_json('GET', '/api/exchange/reports')[1]['items']
        self.assertEqual((report['title'], report['category'], report['owner']), ('封面测试', '封面下载失败', 'Muse 助手侧记录'))
        self.assertIn('MIME', report['reason'])
        self.assertNotIn('example.org', str(report))
        self.assertEqual(list(self.covers.iterdir()), [])

    def test_oversized_upload_returns_report_without_saving(self):
        with mock.patch.object(core.server, 'BACKGROUND_IMAGE_LIMIT', 1024):
            for path in ('/api/covers/local', '/api/backgrounds/local'):
                status, raw, _ = raw_request('POST', path, b'x' * (2 * 1024 * 1024),
                                             {'Origin': core.BASE_URL, 'Content-Type': 'image/png'})
                self.assertEqual(status, 413)
                self.assertIn('大小限制', json.loads(raw)['report']['reason'])
        self.assertEqual(list(self.covers.iterdir()), [])

    def test_portable_runtime_checks_png_pixels_against_declared_size(self):
        changed = bytearray(png())
        changed[16:20] = (64).to_bytes(4, 'big')
        changed[29:33] = zlib.crc32(changed[12:29]).to_bytes(4, 'big')
        with mock.patch.dict(sys.modules, {'PIL': None}):
            self.assertEqual(core.server.validate_image(png()), ('.png', (32, 24)))
            with self.assertRaisesRegex(core.server.ImageFailure, '尺寸无效'):
                core.server.validate_image(bytes(changed))

    def test_valid_uploads_preserve_bytes_and_dimensions_for_all_formats(self):
        from PIL import Image
        for fmt in ('JPEG', 'PNG', 'GIF', 'WEBP'):
            stream = io.BytesIO()
            Image.new('RGB', (47, 29), (12, 42, 100)).save(stream, fmt)
            body = stream.getvalue()
            with self.subTest(fmt=fmt):
                status, response, _ = raw_request('POST', '/api/covers/local', body, {'Origin': core.BASE_URL,
                    'Content-Type': 'image/' + fmt.lower(), 'X-Image-Extension': '.' + fmt})
                self.assertEqual(status, 200, response)
                result = json.loads(response)['image']
                with mock.patch.dict(sys.modules, {'PIL': None}):
                    self.assertEqual(core.server.validate_image(body)[1], (47, 29))
                self.assertEqual((result['width'], result['height']), (47, 29))
                self.assertEqual(core.http('GET', result['url']), (200, body))
