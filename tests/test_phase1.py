"""阶段 1 回归：沿用 test_core 的临时档案，不接触实际 data。"""
import json

import test_core as core


class TestPhase1Data(core.ServerCase):
    def test_series_batch_scans_once_and_keeps_first_link_per_work(self):
        class CountedWorks(list):
            scans = 0

            def __iter__(self):
                self.scans += 1
                return super().__iter__()

        works = CountedWorks([
            {'id': 'a', 'rating': 0, 'year': '2000', 'category': 'book',
             'experiences': [{'date': '2025-01-01', 'status': 'completed'}],
             'seriesLinks': [{'id': 's', 'role': 'sequel', 'required': False},
                             {'id': 's', 'role': 'main'}, {'id': 'other'}]},
            {'id': 'b', 'rating': 9, 'category': 'movie', 'seriesLinks': [{'id': 's'}]},
            {'id': 'legacy'},
        ])
        series = [{'id': 's', 'memberOrder': ['b']}, {'id': 'empty'}, {'id': 'other'}]
        first, empty, other = core.server.series_views({'works': works}, series)
        self.assertEqual(works.scans, 1)
        self.assertEqual([m['id'] for m in first['members']], ['b', 'a'])
        self.assertEqual(first['members'][1]['role'], 'sequel')
        self.assertFalse(first['members'][1]['required'])
        self.assertEqual((first['progress'], first['avgRating'], first['ratedCount']), ('1/2', 4.5, 2))
        self.assertEqual((empty['members'], empty['progress'], empty['avgRating']), ([], '0/0', None))
        self.assertEqual((other['progress'], other['avgRating']), ('1/1', 0))
        self.assertEqual(other['members'][0]['role'], 'main')

    def test_edit_experience_preserves_time_images_and_current_record(self):
        wid, _ = self.create_members()
        lib = core.server.load_library()
        work = lib['works'][0]
        first = {'id':'old', 'date':'2026-01-02', 'createdAt':'2026-01-02T13:00:00',
                 'status':'active', 'content':'typo', 'imageUrls':['/covers/example.jpg']}
        latest = dict(first, id='current', content='finished', status='completed')
        work['experiences'] = [first, latest]
        core.server.write_library(lib)
        path = f'/api/works/{wid}/experience/'
        _, snapshot = core.http_json('GET', '/api/bootstrap')
        status, edited = core.http_json('PATCH', path+'old', {
            'content':'fixed', 'status':'paused', 'createdAt':'2030', 'date':'2030', 'imageUrls':[], 'id':'bad'})
        self.assertEqual(status, 200, edited)
        self.assertEqual(edited['baseRevision'], snapshot['revision'])
        self.assertEqual(edited['work']['experiences'], [dict(first, content='fixed', status='paused'), latest])
        self.assertEqual(edited['work']['currentExperienceId'], 'current')
        self.assertEqual(edited['work']['updatedAt'], work['updatedAt'])
        status, changed = core.http_json('PATCH', path+'current', {'status':'active'})
        self.assertEqual(status, 200, changed)
        self.assertEqual(changed['baseRevision'], edited['revision'])
        self.assertEqual(changed['work']['status'], 'active')
        self.assertEqual([s['activeCount'] for s in changed['relatedSeries']], [1, 1])
        self.assertEqual(core.http_json('PATCH', path+'current', {'status':'bad'})[0], 400)
        self.assertEqual(core.http_json('PATCH', path+'missing', {'content':'bad'})[0], 404)
        self.assertEqual(core.http_json('POST', '/api/undo', {})[0], 200)
        self.assertEqual(core.server.load_library()['works'][0]['experiences'], edited['work']['experiences'])

    def test_edit_old_records_and_tmdb_first_experience(self):
        wid, sid = self.create_members()
        lib = core.server.load_library()
        old = {'date':'2020-05-03', 'content':'old', 'status':'active'}
        lib['works'][0]['experiences'] = [old, old]
        lib['series'][0]['experiences'] = [old]
        core.server.write_library(lib)
        _, snapshot = core.http_json('GET', '/api/bootstrap')
        for collection, owner, status in [('works', wid, 'paused'), ('series', sid, '')]:
            record = snapshot[collection][0]['experiences'][-1]
            path = f"/api/{collection}/{owner}/experience/{record['id']}"
            code, changed = core.http_json('PATCH', path, {'status':status, 'content':'new'})
            self.assertEqual(code, 200, changed)
            saved = core.server.load_library()[collection][0]['experiences']
            self.assertEqual(saved[-1], dict(record, status=status, content='new'))
            if collection == 'works':
                self.assertEqual(saved[0]['content'], 'old')
        raw = {'title':'film', 'source':{'name':'tmdb', 'url':'https://www.themoviedb.org/movie/456'}}
        _, data = core.http_json('POST', '/api/tmdb/import', {'json':raw, 'firstExperience':old})
        first = data['work']['experiences'][0]
        self.assertTrue(first['id'] and first['createdAt'])

    def create_members(self):
        _, s1 = core.http_json('POST', '/api/series', {'name': '系列一'})
        _, s2 = core.http_json('POST', '/api/series', {'name': '系列二'})
        _, work = core.http_json('POST', '/api/works', {'category': 'book', 'draft': {'title': '作品'}})
        wid = work['work']['id']
        for series in (s1, s2):
            status, data = core.http_json('POST', '/api/series/'+series['series']['id']+'/members', {'workIds': [wid]})
            self.assertEqual(status, 200, data)
        return wid, s1['series']['id']

    def test_rating_rename_and_undo_match_the_authoritative_snapshot(self):
        wid, sid = self.create_members()
        _, before = core.http_json('GET', '/api/bootstrap')
        path = f'/api/works/{wid}/rating'
        status, rated = core.http_json('POST', path, {'score': 8.5})
        self.assertEqual(status, 200, rated)
        _, snapshot = core.http_json('GET', '/api/bootstrap')
        self.assertEqual(rated['baseRevision'], before['revision'])
        self.assertEqual(rated['revision'], snapshot['revision'])
        self.assertEqual(rated['work'], snapshot['works'][0])
        self.assertEqual(rated['relatedSeries'], snapshot['series'])
        self.assertEqual([s['avgRating'] for s in rated['relatedSeries']], [8.5, 8.5])
        history = core.server.write_snapshots()
        self.assertFalse(core.http_json('POST', path, {'score': 8.5})[1]['ok'])
        self.assertEqual(core.server.write_snapshots(), history)
        status, renamed = core.http_json('PATCH', f'/api/series/{sid}', {'name': '系列改名'})
        self.assertEqual(status, 200, renamed)
        self.assertEqual(renamed['baseRevision'], rated['revision'])
        _, latest = core.http_json('GET', '/api/bootstrap')
        self.assertEqual(renamed['revision'], latest['revision'])
        self.assertEqual(renamed['series'], next(s for s in latest['series'] if s['id'] == sid))
        self.assertEqual(renamed['series']['name'], '系列改名')
        self.assertEqual(core.http_json('POST', '/api/undo')[1]['remaining'], len(history))
        _, restored = core.http_json('GET', '/api/bootstrap')
        self.assertEqual(restored['works'], snapshot['works'])
        self.assertEqual(restored['series'], snapshot['series'])

    def test_bootstrap_aggregates_both_series_after_member_changes(self):
        wid, _ = self.create_members()
        core.http_json('POST', '/api/works/'+wid+'/rating', {'score': 8})
        core.http_json('POST', '/api/works/'+wid+'/experience', {'date': '2026-11-20', 'status': 'completed'})
        core.http_json('PATCH', '/api/works/'+wid, {'title': '新标题'})
        _, data = core.http_json('GET', '/api/bootstrap')
        for s in data['series']:
            self.assertEqual(s['avgRating'], 8)
            self.assertEqual(s['progress'], '1/1')
            self.assertEqual(s['members'][0]['title'], '新标题')
        core.http_json('DELETE', '/api/works/'+wid)
        _, data = core.http_json('GET', '/api/bootstrap')
        self.assertTrue(all(s['memberCount'] == 0 and s['avgRating'] is None for s in data['series']))

    def test_clear_series_fields_without_erasing_unsubmitted_fields(self):
        _, data = core.http_json('POST', '/api/series', {'name': '系列', 'originalTitle': 'Old', 'summary': '简介', 'note': '备注', 'tags': ['标签']})
        url = '/api/series/'+data['series']['id']
        status, data = core.http_json('PATCH', url, {'summary': '', 'tags': []})
        self.assertEqual(status, 200, data)
        self.assertEqual(data['series']['summary'], '')
        self.assertEqual(data['series']['tags'], [])
        self.assertEqual(data['series']['note'], '备注')
        _, data = core.http_json('PATCH', url, {'originalTitle': '', 'note': ''})
        self.assertEqual(data['series']['originalTitle'], '')
        self.assertEqual(data['series']['note'], '')
        core.http_json('POST', '/api/undo', {})
        _, data = core.http_json('GET', '/api/bootstrap')
        self.assertEqual(data['series'][0]['note'], '备注')

    def test_import_replace_and_restore_keep_series_snapshot_complete(self):
        self.create_members()
        _, raw = core.http('GET', '/api/export')
        exported = json.loads(raw)
        status, _ = core.http_json('POST', '/api/import', {'mode': 'replace', 'data': {'version': 2, 'works': [], 'series': []}})
        self.assertEqual(status, 200)
        _, data = core.http_json('GET', '/api/bootstrap')
        self.assertEqual(data['series'], [])
        core.http_json('POST', '/api/import', {'mode': 'replace', 'data': exported})
        _, data = core.http_json('GET', '/api/bootstrap')
        self.assertEqual(len(data['series']), 2)
        self.assertTrue(all(s['memberCount'] == 1 for s in data['series']))

    def test_series_member_role_update_and_custom_order(self):
        _, s = core.http_json('POST', '/api/series', {'name': '顺序测试系列'})
        sid = s['series']['id']
        wids = []
        for idx, (title, year) in enumerate([('作品C', '2025'), ('作品A', '2021'), ('作品B', '2023')]):
            _, w = core.http_json('POST', '/api/works', {'category': 'book', 'draft': {'title': title, 'year': year}})
            wids.append(w['work']['id'])
        status, data = core.http_json('POST', f'/api/series/{sid}/members', {'workIds': wids, 'role': 'main'})
        self.assertEqual(status, 200, data)
        # 默认按年份 + 标题排序: A(2021), B(2023), C(2025)
        self.assertEqual([m['title'] for m in data['series']['members']], ['作品A', '作品B', '作品C'])

        # 修改单部作品角色
        status, data = core.http_json('PATCH', f'/api/series/{sid}/members/{wids[0]}', {'role': 'sequel'})
        self.assertEqual(status, 200, data)
        member_c = next(m for m in data['series']['members'] if m['id'] == wids[0])
        self.assertEqual(member_c['role'], 'sequel')

        # 非法角色被拒绝
        status, _ = core.http_json('PATCH', f'/api/series/{sid}/members/{wids[0]}', {'role': 'invalid_role'})
        self.assertEqual(status, 400)

        # 自定义成员顺序
        custom_order = [wids[0], wids[2], wids[1]]  # C, B, A
        status, data = core.http_json('PATCH', f'/api/series/{sid}', {'memberOrder': custom_order})
        self.assertEqual(status, 200, data)
        self.assertEqual([m['id'] for m in data['series']['members']], custom_order)

        # 移除中间成员后，memberOrder 同步清理
        status, data = core.http_json('DELETE', f'/api/series/{sid}/members/{wids[2]}')
        self.assertEqual(status, 200, data)
        self.assertEqual([m['id'] for m in data['series']['members']], [wids[0], wids[1]])

    def test_search_all_aggregates_sources_and_isolates_errors(self):
        import urllib.error
        from unittest import mock
        import server

        status, _ = core.http_json('POST', '/api/search/all', {'keyword': '   '})
        self.assertEqual(status, 400)

        def fake_bangumi(kw, cat='anime'):
            if cat == 'anime':
                raise urllib.error.URLError('proxy required')
            return [{'title': f'{kw}-游戏', 'year': '2024', 'cover': '', 'ref': {'id': 1, 'source': 'bangumi'}}]

        def fake_steam(kw, cat='game'):
            return [{'title': kw, 'year': '2023', 'cover': 'https://example.com/g.jpg', 'ref': {'id': 2, 'source': 'steam'}}]

        def fake_douban(kw, cat='book'):
            return [{'title': kw, 'year': '2020', 'cover': 'https://example.com/b.jpg', 'ref': {'id': 3, 'source': 'douban'}}]

        with mock.patch.object(server, 'bangumi_search', side_effect=fake_bangumi), \
             mock.patch.object(server, 'steam_search', side_effect=fake_steam), \
             mock.patch.object(server, 'douban_search', side_effect=fake_douban), \
             mock.patch.object(server, 'weread_search', return_value=[]), \
             mock.patch.object(server, 'anilist_search', return_value=[]), \
             mock.patch.object(server, 'bilibili_search', return_value=[]), \
             mock.patch.object(server, 'cinemeta_search', return_value=[]), \
             mock.patch.object(server, 'web_search', return_value=[]), \
             mock.patch.object(server, 'hongguo_search', return_value=[]):
            status, data = core.http_json('POST', '/api/search/all', {'keyword': '诡秘之主'})

        self.assertEqual(status, 200, data)
        self.assertTrue(data['ok'])
        items = data['items']
        self.assertTrue(any(it['category'] == 'game' and it['source'] == 'steam' and it['categoryLabel'] == '游戏' for it in items))
        self.assertTrue(any(it['category'] == 'book' and it['source'] == 'douban' and it['categoryLabel'] == '出版书' for it in items))
        self.assertTrue(any(er['category'] == 'anime' and er['source'] == 'bangumi' for er in data['errors']))

    def test_proxy_skip_discovery_respects_saved_manual_setting(self):
        from unittest import mock
        server = core.server
        with mock.patch.object(server, 'detect_proxy') as detect, mock.patch.object(server, '_bgm_probe') as probe:
            status, _ = core.http_json('POST', '/api/settings', {'proxy': 'http://127.0.0.1:17897'})
            self.assertEqual(status, 200)
            self.assertEqual(server.resolve_proxy(force=True), 'http://127.0.0.1:17897')
            self.assertEqual(server.tmdb_proxy(), 'http://127.0.0.1:17897')
            for mode in ('auto', 'direct'):
                core.http_json('POST', '/api/settings', {'proxy': mode, 'proxy_port': '17897'})
                self.assertIsNone(server.tmdb_proxy())
                self.assertIsNone(server.resolve_proxy(force=True))
            detect.assert_not_called()
            probe.assert_not_called()

    def _tmdb_settings(self, path, body):
        request = core.urllib.request.Request(core.BASE_URL + '/api/sources/tmdb/' + path,
            data=json.dumps(body).encode(), headers={'Origin': core.BASE_URL, 'Content-Type': 'application/json'})
        try:
            response = core.urllib.request.urlopen(request, timeout=5)
        except core.urllib.error.HTTPError as error:
            response = error
        with response:
            return response.status, json.loads(response.read())

    def test_tmdb_safe_failure_and_test_route(self):
        from unittest import mock
        server = core.server
        with mock.patch.object(server._tmdb_client, 'test', side_effect=server.tmdb_api.TMDBError('timeout')):
            status, result = self._tmdb_settings('test', {})
            self.assertEqual(status, 400)
            self.assertEqual(result['code'], 'timeout')
            self.assertIn('超时', result['error'])
        with mock.patch.object(server._tmdb_client, 'test', return_value={'ok': True, 'route': 'system'}):
            status, result = self._tmdb_settings('test', {})
            self.assertEqual((status, result['route']), (200, 'system'))
        with mock.patch.object(server._tmdb_client, 'configure', side_effect=ValueError('private-test-marker')):
            status, result = self._tmdb_settings('config', {})
            self.assertEqual((status, result['code']), (400, 'config_invalid'))
            self.assertNotIn('private-test-marker', str(result))
        status, result = self._tmdb_settings('config', {'token': 'invalid value'})
        self.assertEqual((status, result['code']), (400, 'config_token'))
        self.assertNotIn('invalid value', str(result))

    def test_tmdb_connect_and_search_share_saved_proxy_without_probe(self):
        from unittest import mock
        server = core.server
        api = server.tmdb_api
        settings = server._tmdb_client._config
        options = dict(settings.options, enabled=True, apiHost='api.themoviedb.org')
        requests = []

        def transport(url, headers, timeout, proxy):
            requests.append((timeout, proxy))
            if '/configuration' in url:
                return {'images': {}}
            return {'results': []}

        with mock.patch.object(settings, 'options', options), \
             mock.patch.object(settings, 'token', 'synthetic-test-token'), \
             mock.patch.object(api, 'getproxies', return_value={}) as system, \
             mock.patch.object(api, 'proxy_bypass', return_value=False), \
             mock.patch.object(api, '_transport', side_effect=transport) as upstream, \
             mock.patch.object(server, 'detect_proxy') as detect, mock.patch.object(server, '_bgm_probe') as probe:
            self.assertEqual(core.http_json('POST', '/api/settings', {'proxy': 'http://127.0.0.1:17897'})[0], 200)
            revision = server.library_revision()
            status, result = self._tmdb_settings('test', {})
            self.assertEqual((status, result['route']), (200, 'manual'))
            self.assertGreater(requests[0][0], 4)
            self.assertLessEqual(requests[0][0], 15)
            status, result = core.http_json('POST', '/api/search', {
                'source': 'tmdb', 'category': 'movie', 'keyword': '测试代理'})
            self.assertEqual((status, result['items']), (200, []))
            self.assertEqual([p for _, p in requests], [('127.0.0.1', 17897)] * 3)
            self.assertTrue(6 < requests[1][0] <= 7.5)
            self.assertTrue(6 < requests[2][0] <= 15)
            self.assertEqual(revision, server.library_revision())
            system.return_value = {'https': 'http://proxy.invalid:8899'}
            upstream.side_effect = api.TMDBError('proxy_timeout')
            status, result = self._tmdb_settings('test', {})
            self.assertEqual((status, result['code'], result['route']), (400, 'proxy_timeout', 'system'))
            self.assertNotIn('proxy.invalid', str(result))
            self.assertNotIn('synthetic-test-token', str(result))
            self.assertEqual(upstream.call_count, 4)
            system.return_value = {}
            core.http_json('POST', '/api/settings', {'proxy': 'http://forbidden.invalid:7897'})
            status, result = self._tmdb_settings('test', {})
            self.assertEqual((status, result['code'], result['route']), (400, 'proxy', 'manual'))
            self.assertEqual(upstream.call_count, 4)
            detect.assert_not_called()
            probe.assert_not_called()

    def test_tmdb_slow_response_can_be_tested_found_and_resolved(self):
        from unittest import mock
        from urllib.parse import urlsplit
        server = core.server
        movie = {'id': 319, 'title': '霸王别姬', 'release_date': '1993-01-01'}
        budgets = []
        clock = mock.Mock()
        clock.monotonic.return_value = 1000.0

        def slow_response(url, headers, timeout):
            # 模拟响应至少需要 6 秒，测试不依赖实网或真实等待。
            path = urlsplit(url).path
            budgets.append((path, timeout))
            elapsed = 1 if path.endswith('/tv') else 6
            if timeout < elapsed:
                raise TimeoutError()
            clock.monotonic.return_value += elapsed
            return {'/3/configuration': {'images': {}}, '/3/search/movie': {'results': [movie]},
                    '/3/search/tv': {'results': []}, '/3/movie/319': movie}[path]

        client = server.tmdb_api.Client(core.TMP, transport=slow_response)
        with mock.patch.object(server, '_tmdb_client', client), \
             mock.patch.object(server, 'time', clock), mock.patch.object(server.tmdb_api, 'time', clock), \
             mock.patch.dict(client._config.options, enabled=True, globalSearch=True, apiHost='api.themoviedb.org'), \
             mock.patch.object(client._config, 'token', 'synthetic-slow-fixture'), \
             mock.patch.dict(server.CATEGORIES['movie'], sources=[]):
            self.assertEqual(self._tmdb_settings('test', {})[0], 200)
            _, single = core.http_json('POST', '/api/search', {
                'source': 'tmdb', 'category': 'movie', 'keyword': '霸王别姬'})
            self.assertEqual(single['items'][0]['title'], movie['title'])
            _, detail = core.http_json('POST', '/api/resolve', {
                'source': 'tmdb', 'category': 'movie', 'ref': single['items'][0]['ref']})
            self.assertEqual(detail['draft']['title'], movie['title'])
            with mock.patch.object(client, 'search', wraps=client.search) as search:
                start = server.time.monotonic()
                _, result = core.http_json('POST', '/api/search/all', {
                    'categories': ['movie'], 'keyword': '霸王别姬 1993'})
            self.assertEqual(result['items'][0]['title'], movie['title'])
            self.assertEqual(search.call_args.kwargs['deadline'] - start, 10)
            self.assertEqual([seconds for _, seconds in budgets], [15, 7.5, 9, 15, 6.5, 3.5])

    def test_steam_search_uses_proxy_fallback_and_reports_errors(self):
        import urllib.error
        from unittest import mock
        import server

        seen_proxies = []

        def fake_http_json(url, headers=None, proxy=None, timeout=12, data=None, method=None):
            seen_proxies.append(proxy)
            if proxy:
                raise urllib.error.URLError('proxy blocked')
            return {'items': [{'id': 1245620, 'name': '艾尔登法环', 'tiny_image': 'https://cdn.example/er.jpg'}]}

        with mock.patch.object(server, 'resolve_proxy', return_value='http://127.0.0.1:7897'), \
             mock.patch.object(server, 'http_json', side_effect=fake_http_json):
            res = server.steam_search('艾尔登法环', 'game')
        self.assertEqual(seen_proxies, ['http://127.0.0.1:7897', None])
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]['title'], '艾尔登法环')

        with mock.patch.object(server, 'resolve_proxy', return_value=None), \
             mock.patch.object(server, 'http_json', side_effect=urllib.error.URLError('network down')):
            with self.assertRaises(urllib.error.URLError):
                server.steam_search('艾尔登法环', 'game')
