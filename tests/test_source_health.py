"""只在独立临时目录模拟事件。无外部请求，不导入服务。"""
import json
import tempfile
import unittest
from concurrent.futures import CancelledError, ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from archive_core import source_health as health


class TestSourceHealth(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / 'app'
        self.root.mkdir()
        self.tracker = health.SourceHealth(self.root)

    def provider(self, name='douban', tracker=None):
        rows = (tracker or self.tracker).snapshot()['providers']
        return next(row for row in rows if row['source'] == name)

    def record(self, status, code='', channel='book', operation='search'):
        batch = self.tracker.begin()
        batch.record('douban', channel, operation, status, code)
        batch.finish()
        return self.provider()

    def test_shared_request_failure_count_and_empty_recovery(self):
        self.assertEqual(self.provider()['lastAttemptAt'], '')
        self.assertFalse(self.tracker.path.exists())
        for n in range(1, 4):
            batch = self.tracker.begin()
            def fail(channel):
                with self.assertRaises(URLError):
                    with batch.observe('douban', channel, 'search'):
                        raise URLError('合成网络错误')
            with ThreadPoolExecutor(max_workers=3) as workers:
                list(workers.map(fail, ['book', 'manga', 'novel']))
            batch.finish()
            batch.finish()
            row = self.provider()
            self.assertEqual(len(row['buckets']), 1)
            self.assertEqual(row['consecutiveFailures'], n)
            self.assertEqual(row['alert'], n == 3)
        self.assertEqual(self.record('unknown')['consecutiveFailures'], 3)
        batch = self.tracker.begin()
        with batch.observe('douban', 'book', 'search') as event:
            self.assertEqual(event.result([]), [])
        batch.finish()
        row = self.provider()
        self.assertEqual((row['status'], row['consecutiveFailures'], row['lastHitAt']), ('empty', 0, ''))
        self.assertTrue(row['lastSuccessAt'])
        self.assertFalse(row['alert'])

    def test_distinct_channels_not_added_or_cleared_together(self):
        for channel in ('book', 'movie', 'book'):
            self.record('failed', 'timeout', channel)
        self.assertFalse(self.provider()['alert'])
        self.record('ok', channel='movie')
        self.record('failed', 'network', operation='image')
        row = self.record('failed', 'timeout', channel='manga')
        self.assertEqual(len(row['buckets']), 3)
        self.assertTrue(row['alert'])
        self.assertEqual(row['consecutiveFailures'], 3)
        self.assertFalse(self.record('ok')['alert'])

    def test_skips_ignored_and_unknown_does_not_mean_empty(self):
        self.record('failed', 'upstream')
        before = self.tracker.path.read_bytes()
        batch = self.tracker.begin()
        batch.error('douban', 'book', 'search', CancelledError())
        batch.error('douban', 'book', 'search', HTTPError('', 404, '', {}, None))
        with batch.observe('douban', 'book', 'search') as event:
            health.note('skipped')
            event.result([{}])
        batch.finish()
        self.assertEqual(before, self.tracker.path.read_bytes())
        batch = self.tracker.begin()
        with batch.observe('douban', 'book', 'search') as event:
            health.note('unknown')
            event.result([])
        batch.finish()
        row = self.provider()
        self.assertEqual((row['status'], row['consecutiveFailures'], row['lastSuccessAt']), ('unknown', 1, ''))

    def test_different_branches_partial_cache_and_summary(self):
        batch = self.tracker.begin()
        with batch.observe('tmdb', 'movie', 'search') as event:
            health.note('ok', channel='movie')
            health.note('failed', 'timeout', channel='tv')
            event.result([{'title': '合成'}])
        batch.finish()
        row = self.provider('tmdb')
        self.assertEqual(row['status'], 'partial')
        self.assertEqual([(r['channel'], r['status']) for r in row['buckets']], [('movie', 'ok'), ('tv', 'failed')])
        batch = self.tracker.begin()
        with batch.observe('steam', 'game', 'detail') as event:
            health.note('partial', TimeoutError())
            event.result({'title': '摘要'})
        batch.finish()
        self.assertEqual(self.provider('steam')['status'], 'partial')
        self.assertEqual(self.provider('steam')['lastErrorCode'], 'timeout')

    def test_late_results_reset_and_timeout_are_final(self):
        first = self.tracker.begin()
        success = self.record('ok')
        first.error('douban', 'book', 'search', TimeoutError())
        first.finish()
        self.assertEqual(self.provider(), success)
        late = self.tracker.begin()
        late.error('douban', 'book', 'search', TimeoutError())
        late.finish()
        late.record('douban', 'book', 'search', 'ok')
        late.finish()
        self.assertEqual(self.provider()['lastErrorCode'], 'timeout')
        stale = self.tracker.begin()
        stale.record('douban', 'book', 'search', 'failed', 'network')
        cleared = self.tracker.reset()
        stale.finish()
        self.assertEqual(health.SourceHealth(self.root).snapshot(), cleared)
        self.assertFalse(self.provider()['buckets'])

    def test_older_branch_cannot_replace_newer_result_or_erase_distinct_bucket(self):
        pending = self.tracker.begin()
        self.record('ok')
        pending.error('douban', 'movie', 'search', TimeoutError())
        pending.error('douban', 'book', 'search', TimeoutError())
        pending.finish()
        row = self.provider()
        self.assertEqual(row['status'], 'ok')
        self.assertEqual([(r['channel'], r['status']) for r in row['buckets']],
                         [('book', 'ok'), ('movie', 'failed')])

    def test_errors_redacted_restart_and_cooldown(self):
        stamp = datetime(2026, 12, 19, 10, tzinfo=timezone.utc)
        with patch.object(health, '_utc', return_value=stamp):
            batch = self.tracker.begin()
            batch.error('douban', 'movie', 'search', HTTPError('fake-query', 429, 'fake-password',
                                                               {'Retry-After': '65'}, None))
            batch.record('not-a-provider', 'fake-query', 'search', 'ok')
            batch.record('douban', 'fake-query', 'search', 'failed', 'fake-password')
            batch.finish()
        data = self.tracker.path.read_text(encoding='utf-8')
        self.assertNotIn('fake-', data)
        other = health.SourceHealth(self.root)
        self.assertEqual(other.snapshot(), self.tracker.snapshot())
        self.assertEqual(self.provider()['lastErrorCode'], 'rate_limited')
        with patch.object(health, '_utc', return_value=stamp + timedelta(seconds=64)):
            self.assertTrue(other.cooling('douban'))
        with patch.object(health, '_utc', return_value=stamp + timedelta(seconds=65)):
            self.assertFalse(other.cooling('douban'))

    def test_failure_classification(self):
        for error, code in [(HTTPError('', 401, '', {}, None), 'auth'),
                            (HTTPError('', 403, '', {}, None), 'access_denied'),
                            (HTTPError('', 502, '', {}, None), 'upstream'),
                            (URLError(TimeoutError()), 'timeout'),
                            (json.JSONDecodeError('x', '', 0), 'parse_changed'),
                            (ValueError('fake-private'), 'unknown')]:
            with self.subTest(code=code):
                batch = self.tracker.begin()
                batch.error('douban', 'book', 'search', error)
                batch.finish()
                self.assertEqual(self.provider()['lastErrorCode'], code)
        self.assertNotIn('fake-private', self.tracker.path.read_text(encoding='utf-8'))

    def test_no_archive_writes_on_error_or_reset(self):
        archive = self.root / 'data' / 'library.json'
        archive.parent.mkdir()
        archive.write_bytes(b'{"works":[]}')
        before = archive.stat().st_mtime_ns
        with patch.object(health, 'atomic_output', side_effect=PermissionError()):
            self.record('failed', 'upstream')
            self.assertFalse(self.tracker.snapshot()['persistent'])
            self.assertEqual(self.provider()['consecutiveFailures'], 1)
        self.assertTrue(self.tracker.flush())
        self.assertTrue(self.tracker.reset()['persistent'])
        self.assertEqual(archive.stat().st_mtime_ns, before)
        self.assertEqual(archive.read_bytes(), b'{"works":[]}')
        self.assertEqual(set(archive.parent.iterdir()), {archive, self.tracker.path})
        self.assertEqual(list(self.root.iterdir()), [archive.parent])
        self.assertEqual(list(self.root.parent.iterdir()), [self.root])

    def test_corruption_falls_back_to_memory_until_reset(self):
        self.tracker.path.parent.mkdir()
        self.tracker.path.write_bytes(b'{bad')
        self.tracker = health.SourceHealth(self.root)
        self.assertFalse(self.tracker.snapshot()['persistent'])
        self.assertEqual(self.record('ok')['status'], 'ok')
        self.assertEqual(self.tracker.path.read_bytes(), b'{bad')
        self.assertTrue(self.tracker.reset()['persistent'])
        self.assertEqual(self.tracker.snapshot(), health.SourceHealth(self.root).snapshot())
