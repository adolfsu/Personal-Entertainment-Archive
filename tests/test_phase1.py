"""阶段 1 回归：沿用 test_core 的临时档案，不接触实际 data。"""
import json

import test_core as core


class TestPhase1Data(core.ServerCase):
    def create_members(self):
        _, s1 = core.http_json('POST', '/api/series', {'name': '系列一'})
        _, s2 = core.http_json('POST', '/api/series', {'name': '系列二'})
        _, work = core.http_json('POST', '/api/works', {'category': 'book', 'draft': {'title': '作品'}})
        wid = work['work']['id']
        for series in (s1, s2):
            status, data = core.http_json('POST', '/api/series/'+series['series']['id']+'/members', {'workIds': [wid]})
            self.assertEqual(status, 200, data)
        return wid, s1['series']['id']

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
