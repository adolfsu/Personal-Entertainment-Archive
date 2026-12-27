"""Muse v2 单包操作、临时引用和回执台账。只使用测试夹具的临时档案。"""
import hashlib
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import test_core as core
from archive_core import assistant_exchange, bundle_ledger
from test_background_media import png

server = core.server
KEY = 'cw_film-1'
REF = dict(provider='tmdb', kind='movie', id='12345')
CREATE = dict(op='create_work', clientWorkKey=KEY, work=dict(category='movie', title='新片', refs=[REF]))
ENTRY = dict(op='append_experience', targetClientWorkKey=KEY, date='2026-01-02', status='active', content='开始')
RATING = dict(op='set_rating', targetClientWorkKey=KEY, score=8.5)
URL = 'https://images.example.org/movie.png'


def bundle(*operations, version=2, revision='source'):
    return dict(protocolVersion=version, type='operation_bundle', baseRevision=revision, operations=list(operations))


class TestBundlePlan(unittest.TestCase):
    def test_forward_reference_and_original_order(self):
        lib = server.default_library()
        package = bundle(ENTRY, RATING, CREATE, dict(ENTRY, content='结束', status='completed'))
        original = deepcopy(package)
        result = server.plan_assistant(lib, package)
        self.assertEqual(package, original)
        self.assertEqual([r['index'] for r in result['items']], [1, 2, 3, 4])
        self.assertEqual([r['state'] for r in result['items']], ['updated', 'updated', 'created', 'updated'])
        work = lib['works'][0]
        self.assertEqual({r['targetWorkId'] for r in result['items']}, {work['id']})
        self.assertEqual([e['content'] for e in work['experiences']], ['开始', '结束'])
        self.assertEqual(server.work_view(work)['status'], 'completed')

    def test_invalid_keys_duplicate_keys_and_ambiguous_targets(self):
        for key in (None, [], 'a.b', '', 'x' * 65, '临时', 'cw\n'):
            with self.subTest(key=key):
                result = server.plan_assistant(server.default_library(), bundle(
                    dict(CREATE, clientWorkKey=key), dict(ENTRY, targetClientWorkKey=key)))
                self.assertEqual(result['failed'], 2)
                self.assertFalse(result['changed'])
        result = server.plan_assistant(server.default_library(), bundle(
            CREATE, ENTRY, dict(CREATE, work=dict(category='book', title='另一本')), RATING))
        self.assertEqual(result['failed'], 4)
        self.assertFalse(result['changed'])
        self.assertIn('依赖建档未成功', result['items'][1]['reason'])
        lib = server.default_library()
        valid = 'A_' * 32
        result = server.plan_assistant(lib, bundle(
            dict(CREATE, clientWorkKey=valid), dict(ENTRY, targetClientWorkKey=valid, targetWorkId=None),
            dict(RATING, targetClientWorkKey=valid, targetWorkId='a'), dict(op='set_rating', score=3),
            dict(ENTRY, targetClientWorkKey=valid, coverUrl=URL), ENTRY, dict(ENTRY, targetClientWorkKey=valid)))
        self.assertEqual((result['created'], result['updated'], result['failed']), (1, 1, 5))
        self.assertIsNone(lib['works'][0]['rating'])

    def test_envelope_and_v1_boundaries(self):
        for package in (dict(bundle(CREATE), extra=True), bundle(CREATE, version=True),
                        bundle(CREATE, version=3), bundle(), bundle(*([CREATE] * 501))):
            with self.assertRaises(ValueError):
                assistant_exchange.validate_bundle(package)
        result = server.plan_assistant(server.default_library(), bundle(CREATE, ENTRY, RATING, version=1))
        self.assertEqual(result['failed'], 3)
        plain = dict(op='create_work', work=CREATE['work'])
        for version in (1, 2):
            lib = server.default_library()
            self.assertEqual(server.plan_assistant(lib, bundle(plain, version=version))['created'], 1)
            snapshot = assistant_exchange.mirror_snapshot(lib, 'rev')
            self.assertEqual(snapshot['protocolVersion'], 1)
            self.assertNotIn('clientWorkKey', snapshot['works'][0])

    def test_only_client_keys_reference_work_created_in_same_package(self):
        lib = server.default_library()
        with patch.object(server, 'new_id', return_value='w_predicted'):
            result = server.plan_assistant(lib, bundle(CREATE, dict(op='set_rating', targetWorkId='w_predicted', score=9)))
        self.assertEqual([row['state'] for row in result['items']], ['created', 'failed'])
        self.assertIsNone(lib['works'][0]['rating'])


class TestBundleImport(core.ServerCase):
    def post(self, path, body):
        status, result = core.http_json('POST', '/api/' + path, body)
        self.assertEqual(status, 200, result)
        return result

    def confirm(self, *operations):
        before = server.library_revision()
        package = bundle(*operations, revision=before)
        with patch.object(server, '_download_image') as remote:
            preview = self.post('assistant/preview', dict(bundle=package))
            remote.assert_not_called()
        self.assertEqual(before, server.library_revision())
        self.assertEqual(preview['protocolVersion'], 2)
        token = dict(baseRevision=preview['baseRevision'], previewId=preview['previewId'])
        receipt = self.post('assistant/apply', token)
        self.assertEqual(receipt['protocolVersion'], 2)
        self.assertEqual(receipt['type'], 'operation_result')
        self.assertEqual((receipt['sourceRevision'], receipt['baseRevision']), (before, before))
        self.assertEqual(receipt['revision'], server.library_revision())
        self.assertEqual([r.get('targetWorkId') for r in preview['items']],
                         [r.get('targetWorkId') for r in receipt['items']])
        return receipt

    def test_create_three_experiences_rating_cover_and_single_undo(self):
        server.write_library(server.default_library())
        cover = png()
        with patch.object(server, '_download_image', return_value=cover) as remote:
            receipt = self.confirm(dict(CREATE, work=dict(CREATE['work'], coverUrl=URL)), ENTRY,
                                   dict(ENTRY, date='2026-01-03', content='阶段'),
                                   dict(ENTRY, date='2026-01-04', status='completed', content='结束'), RATING)
            remote.assert_called_once()
        self.assertEqual((receipt['created'], receipt['updated'], receipt['coverSummary']['created']), (1, 4, 1))
        work, = server.load_library()['works']
        self.assertEqual(work['rating'], 8.5)
        self.assertEqual(server.work_view(work)['status'], 'completed')
        self.assertEqual([e['content'] for e in work['experiences']], ['开始', '阶段', '结束'])
        self.assertEqual((Path(server.DATA_DIR) / work['cover']).read_bytes(), cover)
        self.assertEqual(work['source']['coverUrl'], URL)
        self.assertEqual({r['targetWorkId'] for r in receipt['items']}, {work['id']})
        self.assertEqual(receipt['items'][0]['clientWorkKey'], KEY)
        self.assertEqual([r['targetClientWorkKey'] for r in receipt['items'][1:]], [KEY] * 4)
        self.post('undo', {})
        self.assertEqual(server.load_library()['works'], [])

    def test_match_deduplicates_and_cover_failure_is_independent(self):
        lib = server.default_library()
        server.plan_assistant(lib, bundle(CREATE, ENTRY))
        server.write_library(lib)
        wid = lib['works'][0]['id']
        matched = dict(CREATE, work=dict(CREATE['work'], title='别名', coverUrl=URL))
        with patch.object(server, '_download_image', side_effect=server.ImageFailure('连接失败')):
            receipt = self.confirm(matched, dict(ENTRY, content='  开始  '), dict(ENTRY, content='阶段'),
                                   dict(op='set_rating', targetWorkId=wid, score=7), RATING)
        self.assertEqual([r['state'] for r in receipt['items']],
                         ['matched', 'duplicate', 'updated', 'updated', 'conflict'])
        self.assertEqual(receipt['coverSummary']['failed'], 1)
        work, = server.load_library()['works']
        self.assertEqual((work['id'], work['title'], work['rating']), (wid, '新片', 7))
        self.assertEqual([e['content'] for e in work['experiences']], ['开始', '阶段'])

    def test_bad_create_and_title_conflict_never_redirect_children(self):
        lib = server.default_library()
        lib['works'] = [core.sample_work('known')]
        server.write_library(lib)
        receipt = self.confirm(dict(CREATE, work=dict(title='缺分类')), ENTRY,
                               dict(CREATE, clientWorkKey='same', work=dict(title='测试作品', category='book')),
                               dict(RATING, targetClientWorkKey='same'), dict(ENTRY, targetClientWorkKey='other'),
                               dict(CREATE, clientWorkKey='other'))
        rows = receipt['items']
        self.assertEqual([r['state'] for r in rows], ['failed', 'failed', 'conflict', 'failed', 'updated', 'created'])
        self.assertNotIn('targetWorkId', rows[2])
        for row in (rows[1], rows[3]):
            self.assertIn('依赖建档未成功', row['reason'])
            self.assertNotIn('targetWorkId', row)
        old, new = server.load_library()['works']
        self.assertEqual((old['rating'], old['experiences']), (8, []))
        self.assertEqual(len(new['experiences']), 1)


class TestBundleLedger(unittest.TestCase):
    def test_first_receipt_survives_restart_and_delivery_is_scoped(self):
        first = hashlib.sha256(b'{}').hexdigest()
        second = hashlib.sha256(b'{}\n').hexdigest()
        receipt = dict(type='operation_result', revision='v2')
        with tempfile.TemporaryDirectory() as directory:
            ledger = bundle_ledger.Ledger(directory)
            self.assertIsNone(ledger.get(first))
            ledger.record(first, receipt, 'account-a')
            ledger.record(second, receipt)
            ledger = bundle_ledger.Ledger(directory)
            ledger.record(first, dict(receipt, revision='v3'), 'account-b')
            self.assertEqual(ledger.get(first), receipt)
            self.assertEqual(ledger.get(second), receipt)
            self.assertEqual(ledger.pending('account-b'), [])
            ledger.mark_sent(first, 'account-b')
            self.assertEqual(ledger.pending('account-a'), [(first, receipt)])
            ledger.mark_sent(first, 'account-a')
            ledger.mark_sent(first, 'account-a')
            self.assertEqual(ledger.pending('account-a'), [])
            self.assertEqual(ledger.get(first), receipt)
            with self.assertRaises(ValueError):
                ledger.record('../invalid', receipt)

    def test_failed_ledger_write_does_not_mark_processed(self):
        digest = hashlib.sha256(b'partial').hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            ledger = bundle_ledger.Ledger(directory)
            with patch('archive_core.storage.os.replace', side_effect=OSError('disk full')):
                with self.assertRaises(OSError):
                    ledger.record(digest, dict(revision='r'), 'dest')
            self.assertIsNone(ledger.get(digest))
            self.assertEqual(list(Path(directory).iterdir()), [])
