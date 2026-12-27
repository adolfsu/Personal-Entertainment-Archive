"""从本机 HTTP 入口检查同步、预览和落盘。所有 DAV 请求均由内存服务处理。"""
import hashlib
import io
import json
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import zipfile

import test_core as core
from archive_core import exchange_sync, jianguoyun
from test_background_media import png

server = core.server


class TestExchange(core.ServerCase):
    def setUp(self):
        super().setUp()
        server.write_library(server.default_library())
        self.revision = server.library_revision()
        self.bundle = dict(protocolVersion=2, type='operation_bundle', baseRevision=self.revision, operations=[
            dict(op='create_work', clientWorkKey='film', work=dict(category='movie', title='本地测试')),
            dict(op='set_rating', targetClientWorkKey='film', score=9)])
        self.raw = ('\ufeff' + json.dumps(self.bundle, ensure_ascii=False, indent=2) + '\r\n').encode()
        self.digest = hashlib.sha256(self.raw).hexdigest()
        self.name = 'operation_bundle_20261223_151515_123456_' + self.digest[:12] + '.json'
        self.inbox = {self.name: self.raw}
        self.outbox = {}
        self.gets = []
        self.error = None
        self.settings = dict(account='fixture@example.invalid', password='fixture-only-password',
                             url='https://dav.invalid/dav/')
        instance = exchange_sync.Exchange(core.TMP, server.LIB_PATH, server._lock, server.exchange_snapshot)
        instance.config = jianguoyun.Config(Path(core.TMP) / self._testMethodName)
        exchange = patch.object(server, '_exchange', instance)
        exchange.start()
        self.addCleanup(exchange.stop)
        transport = patch.object(jianguoyun.Client, '_request', side_effect=self.dav)
        transport.start()
        self.addCleanup(transport.stop)

    def dav(self, method, path, body=None, *, headers=None, **kwargs):
        if self.error:
            return self.error, b'', {}
        if method == 'MKCOL':
            return 405, b'', {}
        if method == 'PROPFIND':
            self.assertEqual(path, 'from-assistant/')
            files = ''.join(f'<response><href>/dav/PEA-Exchange/from-assistant/{n}</href></response>'
                            for n in self.inbox)
            return 207, f'<multistatus xmlns="DAV:">{files}</multistatus>'.encode(), {}
        if method == 'GET':
            self.gets.append(path)
            return 200, self.inbox[path.removeprefix('from-assistant/')], {}
        self.assertTrue(path.startswith('from-local/'))
        if method == 'PUT':
            self.assertIn('/.tmp-', path)
            self.outbox[path] = body
        elif method == 'MOVE':
            target = headers['Destination'].split('/PEA-Exchange/')[1]
            self.assertNotIn(target, self.outbox)
            self.assertTrue(target.startswith('from-local/'))
            self.outbox[target] = self.outbox.pop(path)
        else:
            self.fail(method)
        return 201, b'', {}

    def post(self, path, data=None, expected=200):
        request = Request(core.BASE_URL + '/api/' + path, data=json.dumps(data or {}).encode(),
                          headers={'Origin': core.BASE_URL, 'Content-Type': 'application/json'})
        try:
            response = urlopen(request, timeout=10)
        except HTTPError as exc:
            response = exc
        with response:
            result = json.loads(response.read())
            self.assertEqual(response.status, expected, result)
            self.assertNotIn(self.settings['password'], str(result))
            return result

    def test_list_cancel_confirm_retry_and_local_edit(self):
        self.post('exchange/test', self.settings)
        self.assertFalse(core.http_json('GET', '/api/exchange/config')[1]['configured'])
        self.post('exchange/config', self.settings)
        server._exchange.start(server.log_event)
        background = server._exchange.startup[2].result(timeout=5)
        self.assertTrue(background['mirrorUploaded'])
        check = self.post('exchange/check', dict(startup=True))
        self.assertEqual(check, dict(background, ok=True))
        self.assertEqual(check['pending'], [self.name])
        self.assertTrue(check['mirrorUploaded'])
        self.assertEqual(self.gets, [])
        self.assertEqual(len(self.outbox), 1)
        self.assertFalse(self.post('exchange/check')['mirrorUploaded'])
        preview = self.post('exchange/preview', dict(name=self.name))
        self.assertEqual(preview['sha256'], self.digest)
        self.post('assistant/cancel', preview)
        self.assertEqual(self.post('exchange/check')['pending'], [self.name])
        self.assertEqual(server.library_revision(), self.revision)
        preview = self.post('exchange/preview', dict(name=self.name))
        self.assertEqual(server.load_library()['works'], [])
        result = self.post('assistant/apply', preview)
        delivery = result.pop('exchange')
        self.assertEqual(delivery, dict(receiptsSent=1, mirrorUploaded=True, errors=[]))
        _, receipt, mirror = self.outbox.keys()
        self.assertEqual(receipt, 'from-local/operation_result_' + self.digest[:12] + '.json')
        self.assertEqual(json.loads(self.outbox[receipt]), result)
        self.assertEqual(json.loads(self.outbox[mirror])['revision'], result['revision'])
        self.assertEqual(json.loads(self.outbox[mirror])['works'][0]['rating'], 9)
        self.assertEqual(self.post('exchange/check')['processed'], 1)
        self.assertEqual(len(self.outbox), 3)
        duplicate = self.post('assistant/preview', dict(fileText=self.raw.decode()))
        self.assertTrue(duplicate['alreadyProcessed'])
        self.assertNotIn('previewId', duplicate)
        self.assertEqual(duplicate['receipt'], result)
        other = self.name.replace('151515', '151516')
        self.inbox[other] = self.raw
        self.assertTrue(self.post('exchange/preview', dict(name=other))['alreadyProcessed'])
        self.post('works', dict(title='另一本书', category='book'))
        check = self.post('exchange/check')
        self.assertEqual(check['pending'], [])
        self.assertTrue(check['mirrorUploaded'])
        self.assertEqual(len(self.outbox), 4)
        self.assertEqual(len(server.load_library()['works']), 2)

    def test_failed_upload_retries_original_receipt_after_restart(self):
        self.post('exchange/config', self.settings)
        p = self.post('exchange/preview', dict(name=self.name))
        self.error = 401
        result = self.post('assistant/apply', p)
        self.assertIn('应用密码', result.pop('exchange')['errors'][0])
        self.assertEqual(server.library_revision(), result['revision'])
        self.assertFalse(self.outbox)
        self.error = None
        restarted = exchange_sync.Exchange(core.TMP, server.LIB_PATH, server._lock, server.exchange_snapshot)
        restarted.config = server._exchange.config
        with patch.object(server, '_exchange', restarted):
            check = self.post('exchange/check')
            self.assertEqual((check['pending'], check['receiptsSent']), ([], 1))
            self.assertEqual(json.loads(next(iter(self.outbox.values()))), result)
            self.assertEqual(self.post('exchange/check')['receiptsSent'], 0)
        self.assertEqual(len(server.load_library()['works']), 1)

    def test_invalid_download_and_connection_errors_leave_manual_entry_available(self):
        request = Request(core.BASE_URL + '/api/exchange/config', data=json.dumps(self.settings).encode(),
                          headers={'Content-Type': 'application/json'})
        try:
            with urlopen(request, timeout=10) as response:
                status = response.status
                response.read()
        except HTTPError as exc:
            status = exc.code
            exc.read()
        self.assertEqual(status, 403)
        self.assertIn('尚未配置', self.post('exchange/check', expected=400)['error'])
        self.post('exchange/config', self.settings)
        self.inbox[self.name] = self.raw[:-5]
        error = self.post('exchange/preview', dict(name=self.name), 400)
        self.assertIn('JSON', error['error'])
        self.assertNotIn('previewId', error)
        self.assertEqual(server.library_revision(), self.revision)
        with patch.object(jianguoyun.Client, '_request', side_effect=ValueError('请检查网络')):
            self.assertIn('网络', self.post('exchange/check', expected=400)['error'])
            old = dict(self.bundle, protocolVersion=1, operations=[dict(op='create_work', work=self.bundle['operations'][0]['work'])])
            preview = self.post('assistant/preview', dict(fileText=json.dumps(old)))
            receipt = self.post('assistant/apply', preview)
            self.assertEqual((receipt['created'], receipt['protocolVersion']), (1, 1))
            self.assertIn('网络', receipt['exchange']['errors'][0])
            self.assertEqual(core.http_json('GET', '/api/assistant/mirror')[1]['revision'], receipt['revision'])

    def test_post_commit_ledger_recovery_and_single_use(self):
        preview = self.post('assistant/preview', dict(fileText=self.raw.decode()))
        with patch.object(server._exchange.ledger, 'record', side_effect=OSError('disk')):
            result = self.post('assistant/apply', preview)
        self.assertTrue(result.pop('exchange')['errors'])
        self.assertEqual(self.post('assistant/preview', dict(fileText=self.raw.decode()))['receipt'], result)
        self.assertFalse(server._exchange.ledger.journal.exists())
        self.post('assistant/apply', preview, 409)
        self.assertEqual(len(server.load_library()['works']), 1)

    def test_failed_commit_does_not_consume_file_and_parallel_previews_cannot_reapply(self):
        source = dict(fileText=self.raw.decode())
        first = self.post('assistant/preview', source)
        with patch.object(server, 'write_library', side_effect=OSError('disk')):
            self.post('assistant/apply', first, 500)
        self.assertEqual(server.library_revision(), self.revision)
        second = self.post('assistant/preview', source)
        third = self.post('assistant/preview', source)
        self.post('assistant/apply', second)
        self.post('assistant/apply', third, 409)
        self.assertEqual(len(server.load_library()['works']), 1)

    def test_switching_folder_keeps_receipt_with_original_destination(self):
        self.post('exchange/config', self.settings)
        preview = self.post('exchange/preview', dict(name=self.name))
        self.post('exchange/config', dict(folder='Other'))
        result = self.post('assistant/apply', preview)
        self.assertIn('已更换', result['exchange']['errors'][0])
        self.assertFalse(self.outbox)
        self.post('exchange/config', dict(folder='PEA-Exchange'))
        self.assertEqual(self.post('exchange/check')['receiptsSent'], 1)

    def test_cover_export_and_sync_resolve_categorized_media(self):
        self.post('exchange/config', self.settings)
        folder = Path(server.COVER_DIR) / 'book'
        folder.mkdir(exist_ok=True)
        (folder / 'pic.png').write_bytes(png())
        lib = server.load_library()
        lib['works'] = [dict(core.sample_work('w1'), cover='covers/pic.png'), core.sample_work('w2')]
        server.write_library(lib)
        status, raw = core.http('GET', '/api/assistant/covers')
        self.assertEqual(status, 200)
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            data = archive.read('w1.jpg')
            manifest = json.loads(archive.read('covers-manifest.json'))
        result = self.post('exchange/covers')
        self.assertEqual((result['uploaded'], result['skipped']), (1, 1))
        prefix = 'from-local/covers/'
        self.assertEqual(self.outbox[prefix + 'w1.jpg'], data)
        self.assertEqual(json.loads(self.outbox[prefix + result['manifest']])['items'], manifest['items'])
        self.assertFalse(self.post('exchange/covers')['manifestUploaded'])
        self.assertEqual(len(self.outbox), 2)
