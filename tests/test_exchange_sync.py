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
        instance = exchange_sync.Exchange(core.TMP, server.LIB_PATH, server._lock, server.exchange_snapshot, server.VERSION)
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

    def reports(self):
        status, result = core.http_json('GET', '/api/exchange/reports')
        self.assertEqual(status, 200, result)
        self.assertTrue(result['saved'])
        return result['items']

    def test_reports_group_failures_and_keep_only_unresolved_after_restart(self):
        lib = server.default_library()
        lib['works'] = [core.sample_work('known', '冬日来信')]
        server.write_library(lib)
        bundle = dict(self.bundle, baseRevision=server.library_revision(), operations=[
            dict(op='append_experience', targetWorkId='missing', date='2026-12-01', status='active', content='私密原文'),
            dict(op='create_work', clientWorkKey='other', work=dict(title='冬日来信', category='book')),
            dict(op='create_work', clientWorkKey='new', work=dict(title='山海之间', category='book',
                                                                coverUrl='https://images.example.org/cover.jpg')),
            dict(op='append_experience', targetClientWorkKey='new', date='2026-12-02', status='active', content='开卷'),
            dict(op='set_rating', targetClientWorkKey='new', score=9)])
        preview = self.post('assistant/preview', dict(bundle=bundle))
        with patch.object(server, '_download_image', side_effect=server.ImageFailure('测试下载失败')):
            result = self.post('assistant/apply', preview)
        self.assertEqual(result['coverSummary']['failed'], 1)
        work = server.load_library()['works'][-1]
        self.assertEqual((work['rating'], work['experiences'][0]['content']), (9, '开卷'))
        items = self.reports()
        self.assertEqual([item['category'] for item in items], ['未匹配', '疑似重复', '封面下载失败'])
        self.assertEqual([item['owner'] for item in items], ['Muse 助手侧记录', '欧阳手动操作', 'Muse 助手侧记录'])
        self.assertEqual([item['cover'] for item in items], [False, False, True])
        self.assertIn('missing', items[0]['record'])
        self.assertIn('2026-12-01', items[0]['record'])
        self.assertEqual(items[1]['title'], '冬日来信')
        self.assertEqual(items[2]['title'], '山海之间')
        self.assertNotIn('私密原文', str(items))
        for i, item in enumerate(items, 1):
            self.assertTrue(item['time'] and item['reason'] and item['suggestion'] and item['operation'])
            self.assertEqual(item['version'], server.VERSION)
            self.assertIn(f'第 {i} 项', item['record'])
            self.assertEqual(item['batch'], preview['sha256'][:12])
            self.assertEqual(item['receipt'], 'operation_result_' + item['batch'] + '.json')
        self.post('exchange/resolve', dict(id=items[1]['id']))
        restarted = exchange_sync.Exchange(core.TMP, server.LIB_PATH, server._lock, server.exchange_snapshot, server.VERSION)
        with patch.object(server, '_exchange', restarted):
            self.assertTrue(self.post('assistant/preview', dict(bundle=bundle))['alreadyProcessed'])
            self.assertEqual(self.reports(), [items[0], items[2]])

    def test_stale_preview_and_source_revision_are_replaced_only_by_same_batch(self):
        preview = self.post('assistant/preview', dict(bundle=self.bundle))
        self.post('works', dict(title='其他作品', category='book'))
        self.post('assistant/apply', preview, 409)
        items = self.reports()
        self.assertEqual([i['category'] for i in items], ['版本变化'] * 2)
        other = dict(self.bundle, operations=[dict(op='set_rating', targetWorkId='absent', score=5)])
        self.post('assistant/preview', dict(bundle=other), 409)
        self.assertEqual(len(self.reports()), 3)
        conflict = self.post('assistant/preview', dict(bundle=self.bundle), 409)
        self.assertEqual(self.reports()[0]['receipt'], '未生成')
        self.assertEqual(self.reports()[1]['title'], '本地测试')
        fresh = self.post('assistant/preview', dict(bundle=self.bundle, repreviewRevision=conflict['currentRevision']))
        self.post('assistant/apply', fresh)
        pending, = self.reports()
        self.assertIn('absent', pending['record'])
        self.assertNotEqual(pending['batch'], preview['sha256'][:12])

    def test_report_redacts_labels_ids_links_and_internal_details_before_storage(self):
        marker = 'synthetic-credential'
        operations = [dict(op='create_work', work=dict(category='book', title=r'D:\Private\hidden.json',
                                                       coverUrl='https://example.invalid/test.jpg?key=' + marker)),
                      dict(op='replace_cover', targetWorkId='Authorization: Bearer ' + marker, coverUrl='bad'),
                      dict(op='set_rating', targetWorkId='/home/fixture/private.json', score=1)]
        preview = self.post('assistant/preview', dict(bundle=dict(self.bundle, operations=operations)))
        with patch.object(server, '_download_image', side_effect=server.ImageFailure('upstream ' + marker)):
            self.post('assistant/apply', preview)
        items = self.reports()
        self.assertEqual(len(items), 3)
        text = str(items) + server._exchange.reports.path.read_text('utf8')
        self.assertIn('已脱敏', text)
        for word in [marker, 'hidden.json', 'private.json', 'Authorization', 'upstream', 'example.invalid']:
            self.assertNotIn(word, text)

    def test_duplicate_conflict_and_local_error_are_actionable(self):
        lib = server.default_library()
        lib['works'] = [core.sample_work('known')]
        server.write_library(lib)
        bundle = dict(self.bundle, baseRevision=server.library_revision(), operations=[
            dict(op='set_rating', targetWorkId='known', score=score) for score in [8, 9]])
        preview = self.post('assistant/preview', dict(bundle=bundle))
        self.post('assistant/apply', preview)
        self.assertEqual([item['category'] for item in self.reports()], ['疑似重复', '冲突'])
        self.post('assistant/preview', dict(fileText='{'), 400)
        self.assertEqual(self.reports()[0]['category'], '本地数据问题')
        self.assertEqual(len(self.reports()), 3)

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

    def test_cover_series_and_skipped_operations_survive_round_trip(self):
        lib = server.default_library()
        lib['works'] = [dict(core.sample_work(wid, title), seriesLinks=[{'id': 's'}])
                        for wid, title in [('a', '冬日 第一季'), ('b', '冬日 第二季')]]
        lib['series'] = [dict(id='s', name='冬日', memberOrder=['a', 'b'])]
        old_cover = Path(server.DATA_DIR) / 'covers' / 'old.png'
        old_cover.parent.mkdir(exist_ok=True)
        old_cover.write_bytes(png())
        lib['works'][1]['cover'] = 'covers/old.png'
        server.write_library(lib)
        entry = dict(op='append_experience', targetWorkId='b', date='2027-01-01',
                     status='active', content='下雪了，等下一集。')
        rating = dict(op='set_rating', targetWorkId='b', score=9)
        bundle = dict(self.bundle, baseRevision=server.library_revision(), operations=[
            entry, entry, rating, dict(rating, score=7),
            dict(op='replace_cover', targetWorkId='b', coverUrl='https://images.example.org/new.png'),
            dict(op='update_series', seriesId='s', name='冬日来信', description='分季记录', memberOrder=['b', 'a'])])
        replacement = png((200, 140, 80))
        with patch.object(server, '_download_image', return_value=replacement) as download:
            preview = self.post('assistant/preview', dict(bundle=bundle))
            download.assert_not_called()
            receipt = self.post('assistant/apply', preview)
            download.assert_called_once()
        self.assertEqual([row['state'] for row in receipt['items']],
                         ['updated', 'duplicate', 'updated', 'conflict', 'updated', 'updated'])
        self.assertEqual(receipt['coverSummary']['replaced'], 1)
        saved = server.load_library()
        first, second = saved['works']
        self.assertEqual((first['rating'], first['experiences']), (8, []))
        self.assertEqual(second['rating'], 9)
        experience, = second['experiences']
        self.assertEqual((experience['date'], experience['content']), (entry['date'], entry['content']))
        self.assertEqual((Path(server.DATA_DIR) / second['cover']).read_bytes(), replacement)
        series, = saved['series']
        self.assertEqual((series['name'], series['summary'], series['memberOrder']),
                         ('冬日来信', '分季记录', ['b', 'a']))

    def test_undo_sync_publishes_current_mirror_without_reapplying_bundle(self):
        self.post('exchange/config', self.settings)
        preview = self.post('exchange/preview', dict(name=self.name))
        self.post('works', dict(title='预览后新增', category='book'))
        self.post('assistant/apply', preview, 409)
        conflict = self.post('exchange/preview', dict(name=self.name), 409)
        fresh = self.post('exchange/preview', dict(name=self.name, repreviewRevision=conflict['currentRevision']))
        result = self.post('assistant/apply', fresh)
        self.assertEqual(result.pop('exchange')['receiptsSent'], 1)
        self.assertEqual(len(server.load_library()['works']), 2)
        self.post('undo')
        check = self.post('exchange/check')
        self.assertEqual((check['pending'], check['receiptsSent'], check['mirrorUploaded']), ([], 0, True))
        mirror = json.loads(next(reversed(self.outbox.values())))
        self.assertEqual(mirror['revision'], server.library_revision())
        self.assertEqual([w['title'] for w in mirror['works']], ['预览后新增'])
        replay = self.post('assistant/preview', dict(fileText=self.raw.decode()))
        self.assertEqual(replay['receipt'], result)
        self.assertFalse(self.post('exchange/check')['mirrorUploaded'])

    def test_failed_upload_retries_original_receipt_after_restart(self):
        self.post('exchange/config', self.settings)
        p = self.post('exchange/preview', dict(name=self.name))
        self.error = 401
        result = self.post('assistant/apply', p)
        self.assertIn('应用密码', result.pop('exchange')['errors'][0])
        self.assertEqual(server.library_revision(), result['revision'])
        self.assertFalse(self.outbox)
        issue, = self.reports()
        self.assertEqual(issue['category'], '网络或坚果云问题')
        self.assertIn(self.digest[:12], issue['receipt'])
        self.post('works', dict(title='离线追加', category='book'))
        self.error = None
        restarted = exchange_sync.Exchange(core.TMP, server.LIB_PATH, server._lock, server.exchange_snapshot, server.VERSION)
        restarted.config = server._exchange.config
        with patch.object(server, '_exchange', restarted):
            restarted.start(server.log_event)
            check = self.post('exchange/check', dict(startup=True))
            self.assertEqual((check['pending'], check['receiptsSent']), ([], 1))
            receipt, mirror = map(json.loads, self.outbox.values())
            self.assertEqual(receipt, result)
            self.assertEqual(mirror['revision'], server.library_revision())
            self.assertNotEqual(mirror['revision'], receipt['revision'])
            self.assertEqual({w['title'] for w in mirror['works']}, {'本地测试', '离线追加'})
            self.assertEqual(self.post('exchange/check')['receiptsSent'], 0)
            self.assertEqual(self.reports(), [])
        self.assertEqual(len(server.load_library()['works']), 2)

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
        self.assertEqual(self.reports(), [])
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
