"""只用模拟 HTTPS、独立本机配置及合成凭据。无需导入归档服务。"""
import json
import os
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch
from urllib.parse import parse_qs, urlsplit

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from archive_core import tmdb_api as api
from archive_core.source_health import SourceHealth


class TMDBTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory(prefix="pea-tmdb-test-")
        self.addCleanup(root.cleanup)
        self.app = Path(root.name) / "app"
        self.app.mkdir()
        self.config = Path(root.name) / "config"
        self.env = {"PEA_PROVIDER_CONFIG_DIR": str(self.config)}
        self.token = "fake.read.token.for.tests"
        self.options = {"enabled": True, "apiHost": "api.themoviedb.org", "token": self.token}
        self.get = Mock(return_value={"results": []})
        self.client = api.Client(self.app, env=self.env, transport=self.get)
        # 即使测试回归到默认传输也不能建立实际连接。
        block = patch.object(api.http.client, "HTTPSConnection", side_effect=AssertionError("禁止真实连接"))
        self.block = block.start()
        self.addCleanup(block.stop)
        self.addCleanup(self.block.assert_not_called)
        # 所有系统代理及证书设置均为合成替身，不读主机网络配置。
        for name, default in (("getproxies", {}), ("proxy_bypass", False)):
            mock = patch.object(api, name, return_value=default)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)
        context = patch.object(api.ssl, "create_default_context")
        self.context = context.start()
        self.addCleanup(context.stop)

    def test_disabled_missing_and_short_domain_are_offline(self):
        self.assertFalse(self.client.status()["configured"])
        for changes in ({}, {"enabled": True}, {"token": self.token}):
            state = self.client.configure(changes)
            self.assertFalse(state["available"])
            with self.assertRaises(api.TMDBError):
                self.client.search("示例")
            with self.assertRaises(api.TMDBError):
                self.client.test()
        self.assertEqual(state["apiHost"], "api.tmdb.org")
        self.assertIn("api.themoviedb.org", state["reason"])
        self.get.assert_not_called()

    def test_session_token_stays_off_disk_and_does_not_echo(self):
        state = self.client.configure({**self.options, "globalSearch": True})
        self.assertEqual(state["credentialSource"], "session")
        self.assertTrue(state["available"])
        self.assertNotIn(self.token, json.dumps(state))
        self.assertTrue(self.client.configure({"token": ""})["configured"])
        files = [p for p in self.config.rglob("*") if p.is_file()]
        self.assertEqual(len(files), 1)
        self.assertNotIn(self.token, files[0].read_text(encoding="utf8"))
        self.assertEqual(list(self.app.iterdir()), [])
        fresh = api.Client(self.app, env=self.env, transport=self.get).status()
        self.assertFalse(fresh["available"])
        self.assertTrue(fresh["globalSearch"])
        self.assertFalse(api.Client(self.app.parent / "other", env=self.env).status()["enabled"])
        self.assertFalse(self.client.configure({"clearToken": True})["configured"])

    def test_environment_wins_and_cannot_be_cleared_via_ui(self):
        client = api.Client(self.app, env=dict(self.env, PEA_TMDB_READ_TOKEN=self.token), transport=self.get)
        self.assertEqual(client.status()["credentialSource"], "environment")
        for changes in ({"clearToken": True}, {"token": "fake.replacement.token"}):
            with self.assertRaises(ValueError):
                client.configure(changes)
        self.assertTrue(client.status()["configured"])
        self.get.assert_not_called()

    def test_strict_config_and_typed_ref(self):
        for bad in ({"token": "a" * 32}, {"token": "Bearer " + self.token}, {"globalSearch": "yes"},
                    {"apiHost": "api.tmdb.org:443"}, {"imageHost": "evil.invalid"}, {"token": None},
                    {"apiHost": "api.themoviedb.org/"}, {"url": "example"}, {"clearToken": 1}):
            with self.assertRaises(ValueError):
                self.client.configure(bad)
        self.client.configure(self.options)
        for kind, tid in (("person", 1), ("tv", "1/credits"), ("movie", 0), ("tv", False)):
            with self.assertRaises(api.TMDBError):
                self.client.draft({"source": "tmdb", "kind": kind, "id": tid})
        self.get.assert_not_called()

    def test_search_types_posters_and_cached_results(self):
        self.client.configure(self.options)
        movie = {"id": 101, "title": "沙丘", "release_date": "1984-12-14", "poster_path": "/post.jpg"}
        tv = {"id": 101, "name": "沙丘", "first_air_date": "2021-10-01", "poster_path": "//other.invalid/a.jpg"}
        self.get.side_effect = [{"results": [movie, movie, dict(movie, id=102)]}, {"results": [tv]}]
        rows = self.client.search("沙丘")
        self.assertEqual([(r["ref"]["kind"], r["ref"]["id"]) for r in rows],
                         [("movie", "101"), ("tv", "101"), ("movie", "102")])
        self.assertEqual([r["year"] for r in rows[:2]], ["1984", "2021"])
        self.assertEqual(rows[1]["cover"], "")
        self.assertIn("image.tmdb.org", rows[0]["cover"])
        for call in self.get.call_args_list:
            url, headers, timeout = call.args
            self.assertNotIn(self.token, url)
            self.assertEqual(parse_qs(urlsplit(url).query)["query"], ["沙丘"])
            self.assertEqual(headers["Authorization"], "Bearer " + self.token)
            self.assertLessEqual(timeout, 7.5 if urlsplit(url).path.endswith("movie") else 15)
        rows[0]["ref"]["id"] = "changed"
        more = self.client.search("沙丘")
        self.assertTrue(more.cached)
        self.assertEqual(more[0]["ref"]["id"], "101")
        self.assertEqual(self.get.call_count, 2)
        self.assertNotIn(self.token, repr(self.client._cache))
        self.client.configure({"clearToken": True})
        self.assertFalse(self.client._cache)

    def test_detail_matches_bookmark_contract_not_personal_score(self):
        self.client.configure(self.options)
        self.get.side_effect = [{"id": 101, "name": "三体", "number_of_episodes": 30, "vote_count": 100,
                                 "vote_average": 8.2, "genres": [{"name": "科幻"}], "poster_path": "/p.jpg"},
                                {"id": 101, "original_title": "旧片", "release_date": "1896-01-25",
                                 "vote_count": 0, "vote_average": 0.0, "poster_path": "/../p.jpg"}]
        ref = {"source": "tmdb", "kind": "tv", "id": "101"}
        draft = self.client.draft(ref)
        self.assertEqual(draft["ratingRef"], 8.2)
        self.assertEqual(draft["ratingMeta"], {"source": "TMDB", "total": 100})
        self.assertNotIn("rating", draft)
        self.assertEqual(draft["tags"], ["科幻"])
        self.assertEqual(draft["source"]["type"], "tv")
        self.assertEqual(draft["coverUrl"], "https://image.tmdb.org/t/p/original/p.jpg")
        self.assertTrue(self.client.draft(ref).cached)
        old = self.client.draft(dict(ref, kind="movie"))
        self.assertEqual((old["year"], old["coverUrl"], old["ratingRef"]), ("", "", None))
        self.assertEqual(old["title"], "旧片")
        self.assertEqual(self.get.call_count, 2)

    def test_partial_and_health_by_branch(self):
        self.client.configure(self.options)
        self.get.side_effect = [{"results": [{"id": 4, "title": "合成"}]}, TimeoutError(self.token)]
        health = SourceHealth(self.app)
        batch = health.begin()
        with batch.observe("tmdb", "movie", "search") as event:
            rows = event.result(self.client.search("合成"))
        batch.finish()
        self.assertTrue(rows.partial)
        self.assertEqual(rows.errors["tv"].code, "timeout")
        report = health.snapshot()
        self.assertNotIn(self.token, str(report))
        provider = next(p for p in report["providers"] if p["source"] == "tmdb")
        self.assertEqual(provider["status"], "partial")
        self.assertEqual({b["channel"]: b["status"] for b in provider["buckets"]}, {"movie": "ok", "tv": "failed"})

    def test_redirect_auth_forbidden_and_rate_limit_stop_both_branches(self):
        for status, code in ((302, "access_denied"), (401, "auth"), (403, "access_denied"), (429, "rate_limited")):
            client = api.Client(self.app, env=self.env)
            client.configure(self.options)
            with patch.object(api.http.client, "HTTPSConnection") as ctor:
                response = MagicMock(status=status)
                response.getheader.return_value = "120"
                ctor.return_value.getresponse.return_value.__enter__.return_value = response
                with self.assertRaises(api.TMDBError) as error:
                    client.search("模拟")
                self.assertEqual(error.exception.code, code)
                with self.assertRaises(api.TMDBError):
                    client.test()
                ctor.assert_called_once()
                response.read.assert_not_called()
                if status == 429:
                    self.assertEqual(error.exception.retry_after, 120)

    def test_bad_data_and_network_exceptions_do_not_escape(self):
        self.client.configure(self.options)
        self.get.side_effect = [OSError(self.token), {"id": 2, "title": self.token}]
        for expected in ("network", "parse_changed"):
            with self.assertRaises(api.TMDBError) as error:
                self.client.draft({"source": "tmdb", "kind": "movie", "id": 2})
            self.assertEqual(error.exception.code, expected)
            self.assertNotIn(self.token, str(error.exception))
        self.assertFalse(self.client._cache)

    def test_concurrent_lookup_shares_request_and_copy(self):
        self.client.configure(self.options)
        ref = {"source": "tmdb", "kind": "movie", "id": "5"}
        entered, release = threading.Event(), threading.Event()

        def receive(*args):
            entered.set()
            release.wait(3)
            return {"id": 5, "title": "同一作品"}

        self.get.side_effect = receive
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.client.draft, ref)
            self.assertTrue(entered.wait(2))
            second = pool.submit(self.client.draft, ref)
            release.set()
            a, b = first.result(3), second.result(3)
        self.get.assert_called_once()
        self.assertEqual(a, b)
        self.assertIsNot(a["source"], b["source"])

    def test_slow_manual_check_search_and_detail_share_expected_budgets(self):
        now = [10.0]
        movie = {"id": 101, "title": "霸王别姬", "release_date": "1993-01-01"}
        replies = {"/3/configuration": {"images": {}}, "/3/search/movie": {"results": [movie]},
                   "/3/search/tv": {"results": []}, "/3/movie/101": movie}

        def delayed(url, headers, timeout):
            now[0] += 6
            if timeout < 6:
                raise TimeoutError()
            return replies[urlsplit(url).path]

        self.get.side_effect = delayed
        self.client.configure(self.options)
        with patch.object(api.time, "monotonic", side_effect=lambda: now[0]):
            self.assertTrue(self.client.test()["ok"])
            rows = self.client.search("霸王别姬")
            self.assertFalse(rows.partial)
            self.assertEqual(self.client.draft(rows[0]["ref"])["title"], "霸王别姬")
        self.assertEqual([call.args[2] for call in self.get.call_args_list], [15, 7.5, 9, 15])
        self.assertEqual(self.get.call_args_list[0].args[0], "https://api.themoviedb.org/3/configuration")
        self.getproxies.assert_not_called()
        self.assertTrue(self.client.status()["available"])

    def test_aggregate_slow_movie_and_late_start_keep_time_for_tv(self):
        for remaining, fail_movie, expected in ((10, False, [6.5, 3.5]), (10, True, [6.5, 3]),
                                                (5, True, [3.5, 1.5])):
            now = [10.0]
            def delayed(url, headers, timeout):
                if urlsplit(url).path == "/3/search/movie":
                    now[0] += timeout if fail_movie else 6
                    if fail_movie:
                        raise TimeoutError()
                    return {"results": [{"id": 101, "title": "合成电影"}]}
                now[0] += 1
                return {"results": [{"id": 101, "name": "合成剧集"}]}

            callback = Mock(side_effect=delayed)
            client = api.Client(self.app, env=self.env, transport=callback)
            client.configure(self.options)
            with self.subTest(remaining=remaining, fail=fail_movie), \
                    patch.object(api.time, "monotonic", side_effect=lambda: now[0]):
                rows = client.search("合成", deadline=now[0]+remaining)
                self.assertEqual([c.args[2] for c in callback.call_args_list], expected)
                self.assertEqual(rows.partial, fail_movie)
                self.assertEqual([r["ref"]["kind"] for r in rows], ["tv"] if fail_movie else ["movie", "tv"])
                with self.assertRaises(api.TMDBError) as failure:
                    client.search("超期", deadline=now[0])
                self.assertEqual(failure.exception.code, "skipped")
                self.assertEqual(callback.call_count, 2)

    def test_system_and_explicit_connect_routes_keep_auth_out_of_proxy(self):
        target = "api.themoviedb.org"
        for route, settings, manual, expected in (
                ("system", {"https": "http://proxy.invalid:8080"}, "http://127.0.0.1:9999", ("proxy.invalid", 8080)),
                ("system", {"all": "http://proxy.invalid:8080"}, None, ("proxy.invalid", 8080)),
                ("manual", {}, "http://127.0.0.1:9999", ("127.0.0.1", 9999)),
                ("direct", {}, None, (target, 443))):
            with self.subTest(route=route, settings=settings), patch.object(api.http.client, "HTTPSConnection") as ctor:
                self.getproxies.return_value = settings
                provider = Mock(return_value=manual)
                client = api.Client(self.app, env=self.env, proxy_provider=provider)
                client.configure(self.options)
                connection = ctor.return_value
                response = connection.getresponse.return_value.__enter__.return_value
                response.status = 200
                response.read.return_value = b'{"images":{}}'
                self.assertEqual(client.test(), {"ok": True, "route": route})
                self.assertEqual(ctor.call_args.args, expected)
                self.assertTrue(6 < ctor.call_args.kwargs["timeout"] <= 15)
                self.assertIs(ctor.call_args.kwargs["context"], self.context.return_value)
                if route == "system":
                    provider.assert_not_called()
                if route == "direct":
                    connection.set_tunnel.assert_not_called()
                else:
                    connection.set_tunnel.assert_called_once_with(target, 443)
                names = [c[0] for c in connection.method_calls]
                self.assertLess(names.index("connect"), names.index("request"))
                self.assertEqual(connection.request.call_args.args, ("GET", "/3/configuration"))
                self.assertEqual(connection.request.call_args.kwargs["headers"]["Authorization"], "Bearer " + self.token)
                self.assertNotIn(self.token, repr(connection.set_tunnel.call_args))
                connection.close.assert_called_once()

    def test_search_uses_same_authorized_tunnel_with_batch_deadline(self):
        self.getproxies.return_value = {"https": "http://proxy.invalid:7777"}
        with patch.object(api.http.client, "HTTPSConnection") as ctor:
            client = api.Client(self.app, env=self.env)
            client.configure(self.options)
            response = ctor.return_value.getresponse.return_value.__enter__.return_value
            response.status = 200
            response.read.side_effect = [b'{"results":[{"id":1,"title":"Film"}]}', b'{"results":[{"id":1,"name":"Series"}]}']
            rows = client.search("A", deadline=api.time.monotonic() + 10)
            self.assertEqual([r["ref"]["kind"] for r in rows], ["movie", "tv"])
            self.assertEqual(ctor.call_count, 2)
            for call, limit in zip(ctor.call_args_list, (6.5, 9.5)):
                self.assertEqual(call.args, ("proxy.invalid", 7777))
                self.assertTrue(4 < call.kwargs["timeout"] <= limit)
            self.assertEqual(ctor.return_value.set_tunnel.call_count, 2)

    def test_bad_proxy_never_falls_back_to_direct(self):
        for bad in ("socks5://proxy.invalid:123", "http://user@proxy.invalid", "https://proxy.invalid",
                    "http://invalid:65536", "http://proxy.invalid/path", "http://proxy.invalid:0", "http://proxy.invalid?#"):
            self.getproxies.return_value = {"https": bad}
            client = api.Client(self.app, env=self.env, proxy_provider=lambda: "http://127.0.0.1:7777")
            client.configure(self.options)
            with self.assertRaises(api.TMDBError) as error:
                client.test()
            self.assertEqual((error.exception.route, error.exception.code), ("system", "proxy"))
            self.assertNotIn(bad, str(error.exception))
        self.getproxies.return_value = {}
        client = api.Client(self.app, env=self.env, proxy_provider=lambda: "http://proxy.invalid:8888")
        client.configure(self.options)
        with self.assertRaises(api.TMDBError) as error:
            client.test()
        self.assertEqual((error.exception.route, error.exception.code), ("manual", "proxy"))
        self.block.assert_not_called()

    def test_connection_failure_diagnostics_stop_before_authorization(self):
        for settings, fault, code in (({}, api.socket.gaierror, "dns"), ({}, TimeoutError, "timeout"),
                ({"https":"http://proxy.invalid:3128"}, api.ssl.SSLCertVerificationError, "tls"),
                ({"https":"http://proxy.invalid:3128"}, OSError, "proxy"),
                ({"https":"http://proxy.invalid:3128"}, TimeoutError, "proxy_timeout")):
            with self.subTest(code=code), patch.object(api.http.client, "HTTPSConnection") as ctor:
                self.getproxies.return_value = settings
                client = api.Client(self.app, env=self.env)
                client.configure(self.options)
                ctor.return_value.connect.side_effect = fault(self.token)
                with self.assertRaises(api.TMDBError) as error:
                    client.test()
                self.assertEqual(error.exception.code, code)
                self.assertEqual(error.exception.route, "system" if settings else "direct")
                self.assertTrue(client.status()["available"])
                self.assertNotIn(self.token, str(error.exception))
                ctor.return_value.request.assert_not_called()
                ctor.assert_called_once()
                ctor.return_value.close.assert_called_once()

    def test_token_replacement_unlocks_auth_failure(self):
        for code in ("auth", "access_denied"):
            client = api.Client(self.app, env=self.env, transport=self.get)
            client.configure(self.options)
            self.get.side_effect = [api.TMDBError(code), {"images": {}}]
            with self.assertRaises(api.TMDBError):
                client.test()
            self.assertFalse(client.status()["available"])
            self.assertIn("令牌", client.status()["reason"])
            self.assertTrue(client.configure({"token": "another.synthetic.fixture"})["available"])
            self.assertTrue(client.test()["ok"])

    def test_limit_two_per_second_and_no_automatic_connection_test(self):
        self.client.configure(self.options)
        self.get.assert_not_called()
        self.get.return_value = {"images": {}}
        with patch.object(api.time, "monotonic", side_effect=lambda: now[0]), \
                patch.object(api.time, "sleep", side_effect=lambda delay: now.__setitem__(0, now[0] + delay)):
            now = [1.0]
            for _ in range(3):
                self.assertEqual(self.client.test(), {"ok": True, "route": "simulated"})
        self.assertEqual(now[0], 2.0)
        self.assertEqual(self.get.call_count, 3)


class SeasonIdentityTests(unittest.TestCase):
    def work(self, kind, tid):
        return {"id": "w_" + tid, "category": "movie", "title": "Doctor Y",
                "source": {"name": "tmdb", "type": kind, "id": tid}}

    def test_T01_different_seasons_and_tv(self):
        from archive_core import provenance as p
        lib = {"works": [self.work("tv", "82765"), self.work("season", "82765:6")]}
        p.ensure_unique(lib, self.work("season", "82765:7"))
        self.assertEqual(api.season_path("82765:7"), "tv/82765/season/7")
        for bad in ("0:2", "82765:07", "82765:-1", "82765:7/credits"):
            with self.assertRaises(api.TMDBError):
                api.season_path(bad)

    def test_T02_same_season_rejected(self):
        from archive_core import provenance as p
        work = self.work("season", "82765:7")
        with self.assertRaises(p.Conflict):
            p.ensure_unique({"works": [work]}, dict(work, id="w_other"))

    def test_T03_legacy_refs_preview(self):
        from archive_core import provenance as p
        work = self.work("tv", "82765")
        work["provenance"] = {"v": 1, "fields": {}, "refs": {
            "r1": {"provider": "tmdb", "kind": "tv", "id": "82765"}}}
        before = json.dumps(work)
        self.assertEqual(p.active_identity(work, "tmdb"), ("tv", "82765"))
        self.assertTrue(p.preview(work, {"title": "新标题"}, "rev")["ok"])
        self.assertEqual(json.dumps(work), before)


def doctor_y(path):
    """离线合成公开字段，故意保留两个错误季名。"""
    years = [2016, 2017, 2018, 2019, 2020, 2021, 2024]
    if path == 'tv/82765':
        return dict(id=82765, name='Doctor Y', first_air_date='2016-01-01', overview='外科医生的故事（模拟）',
                    seasons=[{'season_number': i} for i in reversed(range(8))])
    n = int(path.rsplit('/', 1)[-1])
    return dict(season_number=n, name={3: 'Season 2', 4: 'Special 2'}.get(n, 'Season'),
                air_date=f'{years[n-1]}-01-01', episodes=[{'episode_number': i+1} for i in range(0 if not n else 6 if n < 4 else 1)])


def season_fixture(get=doctor_y):
    client = api.Client.__new__(api.Client)
    client._generation = 0
    client._request = lambda generation, path, params, parse, deadline, ttl: (parse(get(path)), False)
    return client.draft({'source': 'tmdb', 'kind': 'tv', 'id': '82765'}).expansion


class SeasonDraftTests(unittest.TestCase):
    def test_T04_doctor_y(self):
        batch = season_fixture()
        works = batch['works']
        self.assertEqual(batch['series']['source']['type'], 'tv')
        self.assertEqual(batch['series']['memberOrder'], [w['id'] for w in works])
        self.assertTrue(all(w['seriesLinks'][0]['id'] == batch['series']['id'] for w in works))
        self.assertEqual([w['title'] for w in works], [f'Doctor Y 第{i}季' for i in range(1,8)])
        self.assertEqual([w['infobox'][2]['value'] for w in works], list('6661111'))
        self.assertEqual(works[-1]['year'], '2024')
        self.assertEqual(works[-1]['source']['id'], '82765:7')

    def test_T05_specials_and_partial_failure(self):
        def get(path):
            if path.endswith('/2'):
                raise api.TMDBError('timeout')
            if path.endswith('/0'):
                return {'episodes': [None, {}, {'episode_number': 1}]}
            return doctor_y(path)
        batch = season_fixture(get)
        self.assertEqual(batch['failedSeasons'], [2])
        self.assertEqual(len(batch['works']), 7)
        self.assertEqual(batch['works'][0]['title'], 'Doctor Y 特别篇')
        self.assertEqual(batch['works'][-1]['year'], '2024')

    def test_T06_existing_season_preview(self):
        from test_core import server
        batch = season_fixture()
        existing = server.normalize_work(dict(batch['works'][-1], seriesLinks=[]))
        lib = {'works': [existing], 'series': []}
        preview = server.tmdb_seasons(lib, batch)
        self.assertEqual(preview['rows'][-1]['match']['id'], existing['id'])
        self.assertEqual(len(lib['works']), 1)
        server.tmdb_seasons(lib, batch, apply=True)
        self.assertFalse(server.tmdb_seasons(lib, season_fixture(), apply=True)['changed'])
        self.assertEqual((len(lib['series']), len(lib['works'])), (1, 7))
        self.assertEqual(lib['series'][0]['memberOrder'][-1], existing['id'])


class DoctorYClient(api.Client):
    """仅供测试进程使用。复用搜索、详情与季解析器，不连接外部来源。"""
    def status(self):
        return dict(super().status(), enabled=True, available=True, globalSearch=True, reason='Doctor Y 离线演示')

    def _request(self, generation, path, params, parse, deadline, ttl):
        if path.startswith('search/'):
            query = params['query'].lower().replace(' ', '')
            matches = path == 'search/tv' and query in ('doctory', '82765')
            data = {'results': [doctor_y('tv/82765')] if matches else []}
        elif path == 'tv/82765' or path.startswith('tv/82765/season/'):
            data = doctor_y(path)
        else:
            raise api.TMDBError('skipped')
        return parse(data), False

    def configure(self, body):
        raise ValueError('离线模式')


def seed_demo(server, samples):
    lib = server.default_library()
    lib['settings']['proxy'] = 'direct'
    server.tmdb_seasons(lib, season_fixture(), apply=True)
    seventh = lib['works'][-1]
    seventh['experiences'] = [server.make_experience('2024-12-05', 'active', '初看'),
                              server.make_experience('2024-12-06', 'completed', '第一次看完')]
    for category, title in [('book', '岛上的书店'), ('game', '雾港邮局'), ('anime', '星际列车')]:
        lib['works'].append(server.normalize_work(dict(category=category, title=title, tags=['演示'])))
    server.write_library(lib)
    mirror = server.assistant_exchange.mirror_snapshot(lib, server.library_revision())
    entry = dict(op='append_experience', targetWorkId=seventh['id'], date='2026-12-20',
                 status='completed', content='重温：这次注意到了结尾的细节。')
    bundle = dict(protocolVersion=1, type='operation_bundle', baseRevision=mirror['revision'], operations=[
        dict(op='create_work', work=dict(category='book', title='夜航手记', year='2026', tags=['Muse 样例'],
             refs=[dict(provider='douban', kind='book', id='987654321')])),
        entry, dict(op='set_rating', targetWorkId=seventh['id'], score=9),
        dict(entry, date='2024-12-06', content='第一次看完'), dict(entry, targetWorkId='w_missing')])
    # 用另一个临时文件实际写入结果样例，绝不提前消费初始档案。
    with tempfile.TemporaryDirectory(dir=samples) as tmp:
        path = str(Path(tmp) / 'library.json')
        trial = server.load_library()
        result = server.plan_assistant(trial, bundle)
        server.check_library(trial)
        server.storage.write_library(trial, path=path, atomic_write_bytes=server.atomic_write_bytes,
                                     ensure_dirs=lambda: None, organize_saved_media=lambda *_: None)
        result.update(ok=True, protocolVersion=1, type='operation_result', baseRevision=mirror['revision'],
                      sourceRevision=mirror['revision'], revision=server.storage.file_revision(path))
    for obj in (mirror, bundle, result):
        target = samples / (obj['type'] + '.json')
        server.atomic_write_bytes(str(target), json.dumps(obj, ensure_ascii=False, indent=2).encode('utf8'))


def run_demo(mode):
    root = Path(__file__).resolve().parents[1]
    isolated = root / '.muse-test'
    app = isolated / ('rehearsal' if mode in ('--rehearse', '--prepare-rehearsal') else 'app')
    samples = app / 'samples'
    if 'server' in sys.modules or any(p.resolve() != p for p in (isolated, app, samples, app / 'data',
            app / 'data/library.json', app / 'logs', app / 'backups', isolated / 'config')):
        raise RuntimeError('拒绝共享服务实例或链接目录')
    os.environ.pop('PEA_TMDB_READ_TOKEN', None)
    os.environ.update(GRDAG_BASE_DIR=str(app), GRDAG_PORT='8778', GRDAG_SKIP_PROXY_DETECT='1',
                      PEA_PROVIDER_CONFIG_DIR=str(isolated / 'config'))
    if mode == '--rehearse':
        os.environ['GRDAG_NO_BROWSER'] = '1'
    samples.mkdir(parents=True, exist_ok=True)
    (app / 'VERSION').write_bytes((root / 'VERSION').read_bytes())
    import server
    if Path(server.LIB_PATH) != app / 'data/library.json' or server.PORT != 8778:
        raise RuntimeError('测试目录或端口未隔离')
    server.Handler.web_dir = str(root / 'web')
    server._tmdb_client = DoctorYClient(app, env={'PEA_PROVIDER_CONFIG_DIR': str(isolated / 'config')})
    server.SOURCE_LABELS['tmdb'] = 'TMDB · 离线样例'
    server.search_functions = lambda: {'tmdb': server._tmdb_client.search}
    if not Path(server.LIB_PATH).exists():
        seed_demo(server, samples)
    print('Muse · 独立测试版，仅 Doctor Y 离线搜索；样例：', samples, flush=True)
    if not mode.startswith('--prepare'):
        return server.main()


if __name__ == '__main__':
    if sys.argv[1:] in (['--demo'], ['--prepare'], ['--rehearse'], ['--prepare-rehearsal']):
        raise SystemExit(run_demo(sys.argv[1]))
    unittest.main()
