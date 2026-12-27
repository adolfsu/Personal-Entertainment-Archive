"""用临时档案和可控数据源验证搜索并发、代理配置和分批响应。"""
from collections import Counter
from contextlib import ExitStack
import json
import os
import threading
from urllib.parse import parse_qs, urlsplit
import urllib.request
from unittest import mock

import test_core as core
import server


class TestSearch(core.ServerCase):
    def search_fixture(self, upstream, categories, source=None):
        body = {'keyword': '加地秀树'}
        if source:
            body.update(category=categories[0], source=source)
        else:
            body.update(categories=categories)
        with mock.patch.object(server, 'http_json', side_effect=upstream) as get, \
             mock.patch.object(server, 'anilist_search', return_value=[]), \
             mock.patch.object(server, 'cinemeta_search', return_value=[]), \
             mock.patch.object(server, 'bilibili_search', return_value=[]), \
             mock.patch.object(server, 'weread_search', return_value=[]):
            status, data = core.http_json('POST', '/api/search' if source else '/api/search/all', body)
        self.assertEqual(status, 200, data)
        self.assertTrue(data['ok'], data)
        self.assertFalse(data.get('errors'), data)
        return data['items'], Counter(urlsplit(call.args[0]).hostname for call in get.call_args_list)

    def test_shared_film_suggestions_keep_both_seasons_without_false_labels(self):
        # 合成两季，ID 和类型只用来核对本地映射，不假定上游实际收录。
        def upstream(url, **kwargs):
            host = urlsplit(url).hostname
            if host == 'movie.douban.com':
                return [{'title': '加地秀树', 'year': str(y), 'id': 90000000 + y} for y in (2016, 2017)]
            if host == 'book.douban.com':
                return [{'title': '漫画研究：动画史', 'id': 80, 'type': 'book'}]
            if host == 'api.bgm.tv':
                return {'list': []}
            raise AssertionError(url)

        rows, calls = self.search_fixture(upstream, ['anime', 'manga', 'movie', 'book'])
        self.assertEqual(calls, {'movie.douban.com': 1, 'book.douban.com': 1, 'api.bgm.tv': 3})
        self.assertCountEqual([(r['ref']['id'], r['year'], r['category'], r['categoryLabel']) for r in rows], [
            ('90002016', '2016', 'movie', '影视剧'), ('90002017', '2017', 'movie', '影视剧'),
            ('80', '', 'book', '出版书')])
        for category, channel, count in [('anime', 'movie', 2), ('manga', 'book', 1)]:
            with self.subTest(category=category):
                candidates, calls = self.search_fixture(upstream, [category], 'douban')
                self.assertEqual(calls, {channel + '.douban.com': 1})
                self.assertEqual(len(candidates), count)
                for row in candidates:
                    self.assertEqual(row['ref']['kind'], channel)
                    self.assertIn('未确认', row['meta'])
                filtered, _ = self.search_fixture(upstream, [category])
                self.assertEqual(len(filtered), count)
                self.assertTrue(all('未确认' in row['meta'] for row in filtered))

    def test_two_seasons_stream_select_save_reload_and_undo(self):
        # 同名不同 ID；无动画、漫画证据。仅使用模拟响应，禁止回退到外部网络。
        seasons = [{'title': '加地秀树', 'year': str(year), 'id': 90000000 + year,
                    'url': f'https://movie.douban.com/subject/{90000000 + year}/'} for year in (2016, 2017)]
        query = {'keyword': '加地秀树'}
        filtered = dict(query, categories=['anime', 'manga', 'movie'])
        release = threading.Event()
        release.set()

        def upstream(url, **kwargs):
            host = urlsplit(url).hostname
            if host == 'movie.douban.com':
                return seasons
            if host == 'book.douban.com':
                return []
            raise AssertionError(url)

        def delayed(*args):
            if not release.wait(5):
                raise TimeoutError()
            return []

        def verify(frame):
            self.assertTrue(frame['ok'])
            self.assertEqual(frame['errors'], [])
            self.assertCountEqual([(row['ref']['id'], row['year'], row['category'], row['categoryLabel'], row['source'])
                                   for row in frame['items']],
                                  [(str(s['id']), s['year'], 'movie', '影视剧', 'douban') for s in seasons])

        server.load_library()
        before = core.read_bytes(server.LIB_PATH)
        self.assertEqual(server.write_snapshots(), [])
        with ExitStack() as stack:
            for source in ('bangumi', 'anilist', 'cinemeta', 'weread', 'steam', 'web', 'hongguo'):
                stack.enter_context(mock.patch.object(server, source + '_search', return_value=[]))
            stack.enter_context(mock.patch.object(server, 'bilibili_search', side_effect=delayed))
            get = stack.enter_context(mock.patch.object(server, 'http_json', side_effect=upstream))
            other = stack.enter_context(mock.patch.object(server, 'http_get', side_effect=AssertionError('禁止外部请求')))
            for body in (query, filtered):
                status, final = core.http_json('POST', '/api/search/all', body)
                self.assertEqual(status, 200)
                verify(final)
                self.assertEqual(final['stats']['pending'], 0)

            release.clear()
            req = urllib.request.Request(core.BASE_URL + '/api/search/all', data=json.dumps(filtered).encode(),
                                         headers={'Content-Type': 'application/json', 'Accept': 'application/x-ndjson', 'Origin': core.BASE_URL})
            frames = []
            try:
                with urllib.request.urlopen(req, timeout=8) as response:
                    self.assertEqual(response.headers.get_content_type(), 'application/x-ndjson')
                    for line in response:
                        if not line.strip():
                            continue
                        frame = json.loads(line)
                        frames.append(frame)
                        # 局部完成的帧可为空，不能出现按任务标签误贴的临时结果。
                        if frame['items']:
                            verify(frame)
                            release.set()
            finally:
                release.set()
            self.assertTrue(any(f['items'] and f['stats']['pending'] for f in frames))
            self.assertEqual(frames[-1]['stats']['pending'], 0)
            self.assertEqual(frames[-1]['items'], final['items'])
            self.assertEqual(Counter(urlsplit(c.args[0]).hostname for c in get.call_args_list),
                             {'movie.douban.com': 3, 'book.douban.com': 3})
            selected = next(r for r in frames[-1]['items'] if r['year'] == '2017')
            status, result = core.http_json('POST', '/api/resolve', {
                'ref': selected['ref'], 'source': selected['source'], 'category': selected['category']})
            self.assertEqual(status, 200, result)
            self.assertTrue(result['ok'], result)
            self.assertEqual(result['draft']['source']['id'], '90002017')
            self.assertEqual(core.read_bytes(server.LIB_PATH), before)
            self.assertEqual(server.write_snapshots(), [])
            status, saved = core.http_json('POST', '/api/works', {
                'category': selected['category'], 'draft': result['draft']})
            self.assertEqual(status, 200, saved)
            self.assertTrue(saved['ok'], saved)
            other.assert_not_called()

        stored, = server.load_library()['works']
        self.assertEqual((stored['category'], stored['title'], stored['year']), ('movie', '加地秀树', '2017'))
        self.assertEqual((stored['source']['name'], stored['source']['id']), ('douban', '90002017'))
        self.assertEqual(stored['source']['url'], seasons[1]['url'])
        snapshot, = server.write_snapshots()
        self.assertEqual(core.read_bytes(os.path.join(server.BACKUP_DIR, snapshot)), before)
        status, undone = core.http_json('POST', '/api/undo')
        self.assertEqual(status, 200, undone)
        self.assertEqual((undone['works'], undone['remaining']), (0, 0))
        self.assertEqual(server.load_library()['works'], [])
        self.assertEqual(server.write_snapshots(), [])

    def test_explicit_media_types_win_before_per_source_limit(self):
        def upstream(url, **kwargs):
            parsed = urlsplit(url)
            if parsed.hostname == 'movie.douban.com':
                return [{'title': '动画', 'type': 'anime', 'id': n} for n in range(1, 7)] + [
                    {'title': '日剧', 'type': 'movie', 'subtype': '真人剧', 'id': 7}]
            if parsed.hostname == 'book.douban.com':
                return [{'title': '合成书', 'type': 'book', 'genre': '漫画', 'id': 8}]
            if parsed.hostname == 'api.bgm.tv':
                kind = parse_qs(parsed.query)['type'][0]
                if kind == '1':
                    return {'list': [{'id': 11, 'name': '甲', 'type': 1, 'platform': '漫画'},
                                     {'id': 12, 'name': '乙', 'type': 1}]}
                return {'list': [{'id': 13, 'name': '丙', 'type': 6}, {'id': 14, 'name': '丁', 'type': '2'}]}
            raise AssertionError(url)

        items, _ = self.search_fixture(upstream, ['anime', 'manga', 'movie', 'book'])
        grouped = [(str(row['ref']['id']), row['category']) for row in items]
        self.assertCountEqual(grouped, [(str(n), 'anime') for n in range(1, 7)] + [
            ('7', 'movie'), ('8', 'manga'), ('11', 'manga'), ('12', 'book'), ('13', 'movie'), ('14', 'anime')])
        for category, ids in [('movie', [13, 14]), ('anime', [14]), ('manga', [11, 12])]:
            rows, calls = self.search_fixture(upstream, [category], 'bangumi')
            self.assertEqual(calls, {'api.bgm.tv': 2 if category == 'movie' else 1})
            self.assertCountEqual([row['ref']['id'] for row in rows], ids)
            if category == 'manga':
                self.assertIn('未确认', next(r for r in rows if r['ref']['id'] == 12)['meta'])

    def test_manual_suggestions_respect_subject_type_not_title(self):
        def upstream(url, **kwargs):
            host = urlsplit(url).hostname
            if host == 'movie.douban.com':
                return [{'title': '漫画', 'type': 'movie', 'id': 81},
                        {'title': '日剧', 'subtype': '真人剧', 'id': 82},
                        {'title': '样本', 'genres': ['动画'], 'id': 83}]
            if host == 'book.douban.com':
                return [{'title': '漫画', 'type': 'book', 'id': 90},
                        {'title': '真实故事', 'type': 'manga', 'id': 91}]
            return {'list': [{'name': '动画', 'id': 106, 'type': 6},
                             {'name': '真人', 'id': 102, 'type': 2},
                             {'name': '书', 'id': 101, 'type': 1}]}

        for source, category, expected in [('douban', 'anime', [('81', 'movie'), ('83', 'anime')]),
                                           ('douban', 'manga', [('90', 'book'), ('91', 'manga')]),
                                           ('bangumi', 'movie', [(106, 'movie'), (102, 'anime')]),
                                           ('bangumi', 'anime', [(102, 'anime')]),
                                           ('bangumi', 'manga', [(101, 'book')])]:
            with self.subTest(source=source, category=category):
                rows, _ = self.search_fixture(upstream, [category], source)
                self.assertCountEqual([(r['ref']['id'], r['aggregateCategory']) for r in rows], expected)

    def test_T07_candidate_limits_and_dedup(self):
        with mock.patch.object(server, 'http_json', return_value=[{'id': n, 'title': str(n)} for n in range(1, 60)]):
            self.assertEqual(len(server.douban_search('合成', 'movie')), 50)
        def upstream(url, **kwargs):
            self.assertIn('max_results=30', url)
            start = 1 if 'type=6' in url else 29
            return {'list': [{'id': n, 'name': str(n)} for n in range(start, start + 30)]}
        with mock.patch.object(server, 'http_json', side_effect=upstream):
            rows = server.bangumi_search('合成', 'movie')
            self.assertEqual(len(rows), 50)
            self.assertEqual(len({r['ref']['id'] for r in rows}), 50)

    def test_source_diagnostics_preserve_empty_degraded_and_restricted_results(self):
        from archive_core import sources
        from urllib.error import HTTPError

        with mock.patch.object(sources, 'note') as note:
            for value, status in [(None, 'unknown'), ([{}], 'unknown'), ([{'title': ' '}], 'unknown'),
                                  ({}, 'failed'), ([None, {'title': '甲'}], 'partial')]:
                with self.subTest(value=value), mock.patch.object(server, 'http_json', return_value=value):
                    results = server.douban_search('合成', 'movie')
                    self.assertEqual(bool(results), status == 'partial')
                    self.assertEqual(note.call_args.args[0], status)
            note.reset_mock()
            with mock.patch.object(server, 'http_json', return_value=[]):
                self.assertEqual(server.douban_search('合成', 'movie'), [])
            note.assert_not_called()  # [] 交给外层的合法空结果判定。
            with mock.patch.object(server, 'http_get', side_effect=TimeoutError()):
                draft = server.douban_draft({'title': '保留摘要', 'kind': 'book', 'url': 'https://book.douban.com/subject/1/'})
            self.assertEqual(draft['title'], '保留摘要')
            self.assertEqual(note.call_args.args[0], 'partial')
            for code in (401, 403, 429):
                error = HTTPError('https://example.invalid/', code, '模拟', {}, None)
                with self.subTest(code=code), mock.patch.object(server, 'resolve_proxy', return_value='模拟'), \
                     mock.patch.object(server, 'http_json', side_effect=error) as get:
                    with self.assertRaises(HTTPError):
                        server.cinemeta_search('合成', 'movie')
                    self.assertEqual(get.call_count, 1)

    def test_web_search_rate_limit_stops_second_lookup_and_marks_both_channels(self):
        from archive_core import source_health
        from urllib.error import HTTPError
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            health = source_health.SourceHealth(folder)
            batch = health.begin()
            limited = HTTPError('https://example.invalid/', 429, '模拟', {'Retry-After': '90'}, None)
            with mock.patch.object(server, 'http_get', side_effect=limited) as get:
                with self.assertRaises(HTTPError), batch.observe('web', 'novel', 'search'):
                    server.web_search('合成', 'novel')
                self.assertEqual(get.call_count, 1)
            batch.finish()
            self.assertTrue(health.cooling('bing'))
            self.assertTrue(health.cooling('web'))

    def bilibili_years(self, dates):
        items = [{'title': '测试', 'season_id': n, 'pubtime': date} for n, date in enumerate(dates, 1)]
        with mock.patch.object(server, 'http_json', return_value={'data': {'result': items}}):
            status, data = core.http_json('POST', '/api/search', {
                'keyword': '测试', 'category': 'movie', 'source': 'bilibili'})
        self.assertEqual(status, 200)
        self.assertTrue(data['ok'])
        return [item['year'] for item in data['items']]

    def test_bilibili_search_year_uses_beijing_time_and_ignores_bad_dates(self):
        # 1704038400 是北京时间 2024-01-01 零点，UTC 仍在 2023 年。
        dates = [1704038399, '1704038400', 1704038400000, '2022-05-06 08:00:00',
                 '2021', None, 0, '2023-02-30', '待定', 99999999999999999]
        self.assertEqual(self.bilibili_years(dates),
                         ['2023', '2024', '2024', '2022', '2021', '', '', '', '', ''])

    def test_bilibili_short_timestamps_and_compact_calendar_dates(self):
        # 北京时间 1969、1972 年元旦，分别检查前一秒和前一毫秒。
        for instant, year in ((-31564800, 1969), (63043200, 1972)):
            with self.subTest(year=year):
                dates = [instant - 1, instant, instant * 1000 - 1, instant * 1000]
                self.assertEqual(self.bilibili_years(dates), [str(year - 1), str(year)] * 2)
        dates = ['19690101', 19720101, '20000229', 20240229, '19000229', 20230229,
                 '1969', '0000', '9999', 9999999999]
        self.assertEqual(self.bilibili_years(dates),
                         ['1969', '1972', '2000', '2024', '', '', '1969', '', '', ''])

    def test_bilibili_resolve_year_accepts_timestamps_and_date_text(self):
        for value, year in [(1704038400, '2024'), ('2020-03-01 12:00:00', '2020'),
                            ('2024-01-01T00:00:00Z', '2024'), ('待定', '')]:
            result = {'title': '样片', 'publish': {'pub_time': value}}
            with self.subTest(value=value), mock.patch.object(server, 'http_json', return_value={'result': result}):
                status, data = core.http_json('POST', '/api/resolve', {
                    'source': 'bilibili', 'ref': {'id': 1}, 'category': 'movie'})
                self.assertEqual(status, 200)
                self.assertTrue(data['ok'])
                self.assertEqual(data['draft']['year'], year)
                self.assertEqual(data['draft']['title'], '样片')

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

    def test_weread_shared_json_stream_and_manual_category(self):
        books = [dict(title='同名作品', bookId='101', publisher='测试出版社', finished=1),
                 dict(title='同名作品', bookId='102', category='网络文学', finished=1),
                 dict(title='网文', bookId='103', finished=0),
                 dict(title='分类冲突', bookId='104', publisher='测试出版社', categoryName='网络小说')]
        raw = {'books': [{'bookInfo': row} for row in books]}
        before = json.dumps(raw, sort_keys=True)
        query = {'keyword': '同名作品', 'categories': ['book', 'novel']}
        with mock.patch.object(server, 'http_json', return_value=raw) as get, \
             mock.patch.object(server, 'web_search', return_value=[]), \
             mock.patch.object(server, 'douban_search', return_value=[]), \
             mock.patch.object(server, 'bangumi_search', return_value=[]):
            status, data = core.http_json('POST', '/api/search/all', query)
            self.assertEqual(status, 200)
            self.assertEqual(data['errors'], [])
            get.assert_called_once()
            self.assertEqual(urlsplit(get.call_args.args[0]).hostname, 'weread.qq.com')
            rows = data['items']
            self.assertCountEqual([(r['ref']['book']['bookId'], r['category'], r['categoryEvidence'],
                                    r['categoryNeedsChoice']) for r in rows], [
                ('101', 'book', 'publisher', False), ('102', 'novel', 'novel', False),
                ('103', 'book', 'unknown', True), ('104', 'book', 'conflict', True)])
            req = urllib.request.Request(core.BASE_URL + '/api/search/all', data=json.dumps(query).encode(),
                                         headers={'Accept': 'application/x-ndjson', 'Content-Type': 'application/json', 'Origin': core.BASE_URL})
            with urllib.request.urlopen(req, timeout=5) as response:
                self.assertEqual(response.headers.get_content_type(), 'application/x-ndjson')
                frames = [json.loads(line) for line in response if line.strip()]
            for frame in frames:
                ids = [row['ref']['book']['bookId'] for row in frame['items']]
                self.assertEqual(len(set(ids)), len(ids))
                for row in frame['items']:
                    self.assertIn(row, rows)
            self.assertEqual(frames[-1]['items'], rows)
            self.assertEqual(get.call_count, 2)
            for chosen in ('book', 'novel'):
                status, one = core.http_json('POST', '/api/search/all', dict(query, categories=[chosen]))
                self.assertEqual(status, 200)
                self.assertEqual([row['category'] for row in one['items']], [chosen] * len(books))
                status, one = core.http_json('POST', '/api/search', {
                    'keyword': '同名作品', 'category': chosen, 'source': 'weread'})
                self.assertEqual(status, 200)
                self.assertEqual([row['ref']['book'] for row in one['items']], books)
            self.assertEqual(json.dumps(raw, sort_keys=True), before)

    def test_weread_same_title_selection_save_reload_and_undo(self):
        books = [dict(title='同名作品', bookId='101', author='甲', publisher='测试出版社', finished=1),
                 dict(title='同名作品', bookId='102', author='乙', category='网络文学', finished=1)]
        raw = {'books': [{'bookInfo': info} for info in books]}
        server.load_library()
        with mock.patch.object(server, 'http_json', return_value=raw) as get, \
             mock.patch.object(server, 'http_get', side_effect=AssertionError('不应发起额外请求')) as other, \
             mock.patch.object(server, 'web_search', return_value=[]), \
             mock.patch.object(server, 'douban_search', return_value=[]), \
             mock.patch.object(server, 'bangumi_search', return_value=[]):
            status, result = core.http_json('POST', '/api/search/all', {
                'keyword': '同名作品', 'categories': ['book', 'novel']})
            self.assertEqual(status, 200, result)
            self.assertEqual(result['errors'], [])
            self.assertEqual(len(result['items']), 2)
            expected = []
            for category, info in zip(('book', 'novel'), books):
                row, = [item for item in result['items'] if item['category'] == category]
                self.assertEqual(row['ref']['book']['bookId'], info['bookId'])
                status, detail = core.http_json('POST', '/api/resolve', {
                    'source': row['source'], 'category': row['category'], 'ref': row['ref']})
                self.assertEqual(status, 200, detail)
                self.assertTrue(detail['ok'], detail)
                draft = detail['draft']
                self.assertEqual(draft['category'], category)
                self.assertFalse(draft['coverUrl'])
                self.assertEqual(len(server.write_snapshots()), len(expected))
                status, saved = core.http_json('POST', '/api/works', {'category': row['category'], 'draft': draft})
                self.assertEqual(status, 200, saved)
                self.assertTrue(saved['ok'], saved)
                expected.append((category, info['title'], 'weread', info['bookId'], info['author']))
                works = server.load_library()['works']
                self.assertCountEqual([(work['category'], work['title'], work['source']['name'],
                                        work['source']['id'], work['creators'][0]['name']) for work in works], expected)
                self.assertEqual(len(server.write_snapshots()), len(expected))
                if category == 'book':
                    published = works[0]
                    self.assertIn({'key': '出版社', 'value': '测试出版社'}, published['infobox'])
            get.assert_called_once()
            self.assertEqual(urlsplit(get.call_args.args[0]).hostname, 'weread.qq.com')
            other.assert_not_called()
        status, undo = core.http_json('POST', '/api/undo')
        self.assertEqual(status, 200, undo)
        self.assertEqual((undo['works'], undo['remaining']), (1, 1))
        self.assertEqual(server.load_library()['works'], [published])

    def test_weread_classifies_metadata_not_title_id_or_finished(self):
        def candidates(*books):
            data = {'books': [{'bookInfo': {'title': '网文·出版书', **row}} for row in books]}
            with mock.patch.object(server, 'http_json', return_value=data):
                return server.weread_search('测试', 'novel')

        for info in ({'publisher': '未知'}, {'publisher': '  '}, {'publisher': '无'}, {'publisher': '-'},
                     {'publisher': None, 'finished': 1}, {'bookId': '9780306406157', 'finished': 0},
                     {'isbn': '9780306406158'}, {'isbn': '0000000000'}, {'isbn': '1234567890128'},
                     {'category': '小说'}, {'category': '网络小说研究'}):
            with self.subTest(info=info):
                row, = candidates(info)
                self.assertEqual(row['categoryEvidence'], 'unknown')
                self.assertTrue(row['categoryNeedsChoice'])
        for isbn in ('0-306-40615-2', '0-8044-2957-X', '978-0-306-40615-7'):
            row, = candidates({'isbn': isbn, 'finished': 0})
            self.assertEqual((row['aggregateCategory'], row['categoryEvidence'], row['categoryNeedsChoice']),
                             ('book', 'isbn', False))
        row, = candidates({'bookId': '12', 'isbn': '9780306406157'},
                          {'bookId': 12, 'categories': [{'name': '网络文学'}]})
        self.assertEqual(row['categoryEvidence'], 'conflict')
        self.assertTrue(row['categoryNeedsChoice'])
        self.assertEqual(len(candidates({}, {})), 2)  # 无 ID 不能按同名误合并。

    def test_search_shares_upstream_requests_only_within_one_batch(self):
        def upstream(url, **kwargs):
            if 'bgm.tv' in url:
                kind = int(parse_qs(urlsplit(url).query)['type'][0])
                return {'list': [{'name': '测试', 'id': kind, 'type': kind}]}
            if 'movie.douban.com' in url:
                return [{'title': '测试', 'id': 10}, {'title': '测试动画', 'id': 11, 'type': 'anime'}]
            if 'book.douban.com' in url:
                return [{'title': '测试', 'id': 20}, {'title': '测试漫画', 'id': 21, 'type': 'manga'},
                        {'title': '测试二', 'id': 22}]
            if 'weread' in url:
                return {'books': [{'bookInfo': {'title': '测试', 'bookId': '101', 'publisher': '测试出版社'}},
                                  {'bookInfo': {'title': '测试', 'bookId': '102', 'category': '网络文学'}}]}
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
        req = urllib.request.Request(core.BASE_URL + '/api/search/all', headers={'Accept': 'application/x-ndjson', 'Content-Type': 'application/json', 'Origin': core.BASE_URL},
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
