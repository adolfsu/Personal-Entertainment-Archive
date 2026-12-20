"""用临时档案和可控数据源验证搜索并发、代理配置和分批响应。"""
import json
import os
import threading
import urllib.request
from unittest import mock

import test_core as core
import server


class TestSearch(core.ServerCase):
    def test_bootstrap_skips_detection_and_proxy_cache_follows_configuration(self):
        with mock.patch.dict(os.environ, GRDAG_SKIP_PROXY_DETECT=''), \
             mock.patch.object(server, 'detect_proxy', return_value=(None, 'auto:none')) as detect:
            _, data = core.http_json('GET', '/api/bootstrap')
            self.assertEqual(data['proxySource'], 'auto:pending')
            detect.assert_not_called()
            with mock.patch.object(server, 'load_library', wraps=server.load_library) as load:
                for _ in range(5):
                    self.assertIsNone(server.resolve_proxy())
                load.assert_called_once()
            core.http_json('POST', '/api/settings', {'immersive_background_interval': 9})
            self.assertIsNone(server.resolve_proxy())
            detect.assert_called_once_with('7897')
            detect.return_value = ('http://localhost:5555', 'auto:5555')
            core.http_json('POST', '/api/settings', {'proxy_port': '5555'})
            self.assertEqual(server.resolve_proxy(), 'http://localhost:5555')
            detect.assert_called_with('5555')
            self.assertEqual(core.http_json('GET', '/api/bootstrap')[1]['proxyActive'], 'http://localhost:5555')
            core.http_json('POST', '/api/settings', {'proxy': 'direct'})
            self.assertIsNone(server.resolve_proxy())
            self.assertEqual(core.http_json('GET', '/api/bootstrap')[1]['proxySource'], 'direct')
            self.assertEqual(detect.call_count, 2)

    def test_search_shares_upstream_requests_only_within_one_batch(self):
        def upstream(url, **kwargs):
            if 'bgm.tv' in url:
                return {'list': [{'name': '测试', 'id': 1}]}
            if 'douban' in url:
                return [{'title': '测试'}]
            if 'weread' in url:
                return {'books': [{'bookInfo': {'title': '测试'}}]}
            raise AssertionError(url)

        body = {'keyword': '测试', 'categories': ['anime', 'manga', 'manga', 'novel', 'book', 'movie']}
        with mock.patch.object(server, 'http_json', side_effect=upstream) as get, \
             mock.patch.object(server, 'anilist_search', return_value=[]), \
             mock.patch.object(server, 'cinemeta_search', return_value=[]), \
             mock.patch.object(server, 'bilibili_search', return_value=[]), \
             mock.patch.object(server, 'web_search', return_value=[]):
            for attempt in (1, 2):
                status, data = core.http_json('POST', '/api/search/all', body)
                self.assertEqual(status, 200)
                self.assertEqual(data['errors'], [])
                self.assertEqual(get.call_count, 6 * attempt)
                self.assertEqual(len(data['items']), 10)
                self.assertEqual({it['category'] for it in data['items']}, set(body['categories']))

    def test_direct_results_arrive_before_proxy_and_slow_source_times_out(self):
        started, release, returned = threading.Event(), threading.Event(), threading.Event()

        def detect(port):
            started.set()
            release.wait(5)
            returned.set()
            return None, 'auto:none'

        server.load_library()
        req = urllib.request.Request(core.BASE_URL + '/api/search/all', headers={'Accept': 'application/x-ndjson'},
                                     data=json.dumps({'keyword': 'search', 'categories': ['manga']}).encode())
        with mock.patch.dict(os.environ, GRDAG_SKIP_PROXY_DETECT=''), \
             mock.patch.object(server, 'detect_proxy', side_effect=detect), \
             mock.patch.object(server, 'SEARCH_TIMEOUT', 0.6), \
             mock.patch.object(server, 'douban_search', return_value=[{'title': 'fast'}]):
            try:
                with urllib.request.urlopen(req, timeout=3) as response:
                    first = json.loads(response.readline())
                    self.assertTrue(started.is_set())
                    self.assertEqual(first['stats']['pending'], 1)
                    self.assertEqual(first['items'][0]['title'], 'fast')
                    self.assertEqual(first['errors'], [])
                    final = json.loads(response.readline())
                    self.assertEqual(final['stats']['pending'], 0)
                    self.assertEqual(final['stats']['timedOut'], 1)
                    self.assertEqual(final['errors'][0]['source'], 'bangumi')
                    self.assertEqual(final['items'], first['items'])
                    self.assertFalse(returned.is_set())
            finally:
                release.set()
                self.assertTrue(returned.wait(2))
