"""只读 TMDB 客户端。只返回公开字段，不访问档案；认证头只用于固定 HTTPS 主机。"""
import copy
import http.client
import json
import math
import re
import socket
import ssl
import threading
import time
import uuid
from collections import OrderedDict, deque
from concurrent.futures import Future, TimeoutError as FutureTimeout
from datetime import date
from email.utils import parsedate_to_datetime
from itertools import zip_longest
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import getproxies, proxy_bypass

from . import provenance
from .provider_config import ProviderConfig
from .source_health import note


_MESSAGES = {
    "network": "连接 TMDB 失败，请检查网络设置", "timeout": "TMDB 连接或读取超时，请检查网络和已保存的代理设置",
    "proxy": "代理配置无效或隧道建立失败，请检查已保存的 HTTP 代理和端口",
    "proxy_timeout": "建立代理隧道超时，请检查代理设置和可用性",
    "dns": "无法解析 TMDB 主机名，请检查域名解析与网络设置",
    "tls": "TMDB 安全连接或证书验证失败，请检查系统时间和网络证书",
    "upstream": "TMDB 服务暂不可用", "rate_limited": "TMDB 请求受限，请稍后重试",
    "auth": "TMDB 认证失败，请替换只读令牌后重试",
    "access_denied": "TMDB 拒绝访问，请确认访问许可并更换令牌后重试", "parse_changed": "TMDB 响应格式无效",
    "not_found": "未找到对应的 TMDB 条目", "skipped": "TMDB 当前不可用，请检查来源设置或使用书签",
}
_KIND = {"movie": "电影", "tv": "剧集"}
_MANUAL_BUDGET = 15.0
_AGGREGATE_BUDGET = 9.5


class TMDBError(ValueError):
    def __init__(self, code, retry_after=0, route="none"):
        self.route = route
        self.code = code
        self.retry_after = retry_after
        super().__init__(_MESSAGES[code])


class SearchResults(list):
    def __init__(self):
        super().__init__()
        self.errors = {}
        self.cached = True

    @property
    def partial(self):
        return bool(self.errors)


class Draft(dict):
    cached = False


def _retry_after(header):
    try:
        seconds = int(header)
    except (ValueError, TypeError):
        try:
            seconds = math.ceil(parsedate_to_datetime(header).timestamp() - time.time())
        except (ValueError, TypeError, AttributeError, OverflowError, OSError):
            return 900
    return max(1, min(seconds, 365 * 86400))


def _connection_route(host, proxy_provider):
    """只采用标准库支持的现有代理规则或明确保存的应用设置，不探测、不回退。"""
    route = "system"
    try:
        settings = getproxies()
        value = settings.get("https") or settings.get("all")
        if value:
            if proxy_bypass(host):
                return "direct", None
        else:
            route = "manual"
            value = proxy_provider() if proxy_provider else None
            if value is None:
                return "direct", None
        if not isinstance(value, str) or not value or re.search(r"[\s\\@?#\x00-\x1f]", value):
            raise ValueError
        proxy = urlsplit(value if "://" in value else "http://" + value)
        if (proxy.scheme != "http" or not proxy.hostname or proxy.path not in ("", "/")
                or proxy.netloc.endswith(":") or proxy.port == 0 or "%" in proxy.hostname):
            raise ValueError
        if route == "manual" and (proxy.hostname not in ("127.0.0.1", "localhost", "::1") or not proxy.port):
            raise ValueError
        return route, (proxy.hostname, proxy.port or 80)
    except Exception:
        raise TMDBError("proxy", route=route) from None


def _health_code(code):
    return {"proxy": "network", "proxy_timeout": "timeout", "dns": "network", "tls": "network"}.get(code, code)


def _transport(url, headers, timeout, proxy=None):
    # HTTPSConnection.set_tunnel 先发无认证头的 CONNECT，再用目标主机名执行 TLS 验证。
    # 不自动跟随重定向，也不在建隧道失败后改道直连。
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc != "api.themoviedb.org":
        raise TMDBError("skipped")
    end = time.monotonic() + timeout
    target = proxy or (parsed.hostname, 443)
    conn = http.client.HTTPSConnection(*target, timeout=timeout, context=ssl.create_default_context())
    try:
        if proxy:
            conn.set_tunnel(parsed.hostname, 443)
        try:
            conn.connect()
        except ssl.SSLError:
            raise TMDBError("tls") from None
        except (socket.timeout, TimeoutError):
            raise TMDBError("proxy_timeout" if proxy else "timeout") from None
        except socket.gaierror:
            raise TMDBError("proxy" if proxy else "dns") from None
        except (OSError, http.client.HTTPException):
            raise TMDBError("proxy" if proxy else "network") from None
        remaining = end - time.monotonic()
        if remaining <= 0:
            raise TMDBError("timeout")
        conn.sock.settimeout(remaining)
        conn.request("GET", parsed.path + ("?" + parsed.query if parsed.query else ""), headers=headers)
        with conn.getresponse() as response:
            if response.status == 429:
                raise TMDBError("rate_limited", _retry_after(response.getheader("Retry-After")))
            if response.status != 200:
                code = {401: "auth", 403: "access_denied", 404: "not_found", 408: "timeout"}
                raise TMDBError(code.get(response.status, "upstream" if response.status >= 500 else "access_denied"))
            data = response.read(1024 * 1024 + 1)
            if len(data) > 1024 * 1024:
                raise TMDBError("parse_changed")
            return json.loads(data)
    finally:
        conn.close()


def _text(value, limit=200):
    return value.strip()[:limit] if isinstance(value, str) else ""


def _id(value):
    text = str(value) if type(value) in (str, int) else ""
    return text if re.fullmatch(r"[1-9][0-9]{0,11}", text) else ""


def season_path(identity):
    if not isinstance(identity, str) or not provenance._ident("tmdb", "season", identity):
        raise TMDBError("skipped")
    show, number = identity.split(":")
    return f"tv/{show}/season/{number}"


def _poster(path, size):
    if isinstance(path, str) and re.fullmatch(r"/[a-zA-Z0-9_-]{1,128}\.(?:jpg|jpeg|png|webp)", path):
        return f"https://image.tmdb.org/t/p/{size}{path}"
    return ""


def _proxy(url):
    return "/api/img?url=" + quote(url, safe="") if url else ""


def _row(item, kind):
    if not isinstance(item, dict) or item.get("media_type", kind) != kind:
        return None
    tid = _id(item.get("id"))
    title_key = "title" if kind == "movie" else "name"
    original = _text(item.get("original_" + title_key))
    title = _text(item.get(title_key)) or original
    if not title or not tid:
        return None
    raw_date = item.get("release_date" if kind == "movie" else "first_air_date")
    try:
        day = (date.fromisoformat(raw_date).isoformat()
               if isinstance(raw_date, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", raw_date) else "")
    except ValueError:
        day = ""
    year = day[:4] if "1900" <= day[:4] <= "2099" else ""
    url = f"https://www.themoviedb.org/{kind}/{tid}?language=zh-CN"
    return {"title": title, "subtitle": original, "year": year, "meta": _KIND[kind],
            "cover": _proxy(_poster(item.get("poster_path"), "w342")),
            "ref": {"source": "tmdb", "kind": kind, "id": tid, "title": title, "year": year, "url": url}}


def _rows(data, kind):
    items = data.get("results")
    if not isinstance(items, list):
        raise TMDBError("parse_changed")
    rows = {}
    for item in items:
        row = _row(item, kind)
        if row:
            rows.setdefault(row["ref"]["id"], row)
    if items and not rows:
        raise TMDBError("parse_changed")
    return list(rows.values())[:20]


def _draft(item, kind, tid):
    row = _row(item, kind)
    if not row or row["ref"]["id"] != tid:
        raise TMDBError("parse_changed")
    url = row["ref"]["url"]
    cover = _poster(item.get("poster_path"), "original")
    info = [{"key": "条目类型", "value": _KIND[kind]}, {"key": "TMDB ID", "value": tid}]
    if row["year"]:
        day = item["release_date" if kind == "movie" else "first_air_date"]
        info.append({"key": "上映日期" if kind == "movie" else "首播日期", "value": day})
    length = item.get("runtime" if kind == "movie" else "number_of_episodes")
    if type(length) is int and 0 < length < 1000000:
        info.append({"key": "时长" if kind == "movie" else "集数",
                     "value": f"{length} 分钟" if kind == "movie" else str(length)})
    imdb = item.get("imdb_id")
    if isinstance(imdb, str) and re.fullmatch(r"tt[0-9]{7,12}", imdb):
        info.append({"key": "IMDb ID", "value": imdb})
    score, count = item.get("vote_average"), item.get("vote_count")
    meta = {}
    if type(count) is int and count > 0 and type(score) in (float, int) and 0 <= score <= 10:
        meta = {"source": "TMDB", "total": count}
        info.append({"key": "评分人数", "value": str(count)})
    else:
        score = None
    genres = item.get("genres")
    tags = [_text(g.get("name"), 40) for g in genres if isinstance(g, dict)] if isinstance(genres, list) else []
    draft = Draft(category="movie", title=row["title"], originalTitle=row["subtitle"], year=row["year"],
                 summary=_text(item.get("overview"), 20000), tags=list(dict.fromkeys(filter(None, tags)))[:40],
                 aliases=[], creators=[], infobox=info, coverUrl=cover, previewUrl=row["cover"],
                 coverReferer=url, coverProxy=True, ratingRef=score, ratingMeta=meta,
                 source={"name": "tmdb", "label": "TMDB", "type": kind, "id": tid, "url": url, "via": "api"})

    draft.seasons = {}
    if kind == "tv" and isinstance(item.get("seasons"), list):
        for row in item["seasons"]:
            number = row.get("season_number") if isinstance(row, dict) else None
            if type(number) is int and 0 <= number <= 999999:
                draft.seasons[number] = {k: row.get(k) for k in ("air_date", "episode_count", "overview", "poster_path")}
    return draft


def _season(show, n, data):
    if data.get("season_number", n) != n:
        raise TMDBError("parse_changed")
    row = show.seasons.get(n, {})
    episodes = data.get("episodes")
    valid = [e for e in episodes if isinstance(e, dict) and e.get("season_number", n) == n
             and (_id(e.get("episode_number")) or _id(e.get("id")))] if isinstance(episodes, list) else []
    if not n and not valid:
        return None
    count = len(valid) or data.get("episode_count") or row.get("episode_count")
    if type(count) is not int or not 0 < count < 1000000:
        count = next((i["value"] for i in show["infobox"] if i["key"] == "集数"), None)
    identity = f'{show["source"]["id"]}:{n}'
    label = f"第{n}季" if n else "特别篇"
    url = show["source"]["url"].split("?")[0] + f"/season/{n}"
    poster = _poster(data.get("poster_path"), "original") or _poster(row.get("poster_path"), "original") or show["coverUrl"]
    day = ""
    for raw in (data.get("air_date"), row.get("air_date")):
        try:
            day = date.fromisoformat(raw).isoformat()
            break
        except (ValueError, TypeError):
            continue
    info = [{"key": "条目类型", "value": label}, {"key": "TMDB ID", "value": identity}]
    if count:
        info.append({"key": "集数", "value": str(count)})
    if day:
        info.append({"key": "首播日期", "value": day})
    return Draft(show, title=show["title"] + " " + label, year=day[:4] or show["year"], infobox=info,
                 summary=_text(data.get("overview"), 20000) or _text(row.get("overview"), 20000) or show["summary"],
                 coverUrl=poster, previewUrl=_proxy(poster), coverReferer=url,
                 source=dict(show["source"], type="season", id=identity, url=url))


def expand(show, fetch):
    """仅生成候选，临时关联在确认时映射为库内 ID。"""
    sid = "s_" + uuid.uuid4().hex[:10]
    series = dict(show, id=sid, name=show["title"], kind="single", memberOrder=[])
    works, failures = [], []
    for number in sorted(show.seasons):
        try:
            draft = fetch(number)
        except TMDBError:
            failures.append(number)
            continue
        if draft:
            draft = dict(draft, id="w_" + uuid.uuid4().hex[:10], seriesLinks=[{"id": sid, "role": "main", "required": bool(number)}])
            series["memberOrder"].append(draft["id"])
            works.append(draft)
    return {"series": series, "works": works, "failedSeasons": failures}


class Client:
    def __init__(self, base_dir, *, env=None, transport=None, proxy_provider=None):
        self._config = ProviderConfig(base_dir, env)
        self._transport = transport
        self._proxy_provider = proxy_provider
        self._lock = threading.RLock()
        self._slots = threading.BoundedSemaphore(2)
        self._starts = deque()
        self._cooldown = 0
        self._blocked = ""
        self._cache = OrderedDict()
        self._pending = {}
        self._generation = 0

    def status(self):
        with self._lock:
            result = self._config.status()
            if self._blocked:
                reason = _MESSAGES[self._blocked]
                if self._config.from_env:
                    reason += "；请在启动环境中更换令牌并重启服务"
                result.update(available=False, reason=reason)
            return result

    def configure(self, body):
        with self._lock:
            old = self._config.token
            self._config.configure(body)
            if self._config.token != old:
                self._blocked = ""
            self._generation += 1
            self._cache.clear()
            return self.status()

    def _check(self, generation):
        if (generation != self._generation or not self.status()["available"]
                or time.monotonic() < self._cooldown):
            raise TMDBError("skipped")

    def _reserve(self, generation, deadline):
        while True:
            with self._lock:
                self._check(generation)
                now = time.monotonic()
                while self._starts and self._starts[0] <= now - 1:
                    self._starts.popleft()
                if now >= deadline:
                    raise TMDBError("skipped")
                if len(self._starts) < 2:
                    self._starts.append(now)
                    return self._config.token, deadline - now
                delay = self._starts[0] + 1 - now
            if now + delay >= deadline:
                raise TMDBError("skipped")
            time.sleep(delay)

    def _fetch(self, generation, url, parse, deadline, *, manual_test):
        if not self._slots.acquire(timeout=max(0, deadline - time.monotonic())):
            raise TMDBError("skipped")
        try:
            route, proxy = "simulated", None
            if self._transport is None:
                route, proxy = _connection_route(urlsplit(url).hostname, self._proxy_provider)
            token, timeout = self._reserve(generation, deadline)
            headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}
            try:
                if self._transport is None:
                    data = _transport(url, headers, timeout, proxy)
                else:
                    data = self._transport(url, headers, timeout)
                if time.monotonic() >= deadline:
                    raise TMDBError("timeout")
                if not isinstance(data, dict) or token in json.dumps(data, ensure_ascii=False):
                    raise TMDBError("parse_changed")
                result = parse(data)
                if manual_test:
                    result["route"] = route
                return result
            except TMDBError as error:
                raise TMDBError(error.code, error.retry_after, route) from None
            except ssl.SSLError:
                raise TMDBError("tls", route=route) from None
            except socket.gaierror:
                raise TMDBError("dns", route=route) from None
            except (socket.timeout, TimeoutError):
                raise TMDBError("timeout", route=route) from None
            except (ValueError, TypeError, RecursionError):
                raise TMDBError("parse_changed", route=route) from None
            except Exception:
                raise TMDBError("network", route=route) from None
        finally:
            self._slots.release()

    def _request(self, generation, path, params, parse, deadline, ttl):
        with self._lock:
            self._check(generation)
            url = "https://" + self._config.options["apiHost"] + "/3/" + path
            if params:
                url += "?" + urlencode(params)
            if self._config.token in url:
                raise TMDBError("skipped")
            key = generation, url
            if key in self._cache:
                expiry, result = self._cache.pop(key)
                if expiry > time.monotonic():
                    self._cache[key] = expiry, result
                    return copy.deepcopy(result), True
            future = self._pending.get(key)
            if future is None:
                self._pending[key] = leader = Future()
        if future is not None:
            try:
                result = future.result(timeout=max(0, deadline - time.monotonic()))
            except FutureTimeout:
                raise TMDBError("skipped") from None
            with self._lock:
                self._check(generation)
                return copy.deepcopy(result), True
        try:
            result = self._fetch(generation, url, parse, deadline, manual_test=path == "configuration")
            with self._lock:
                self._check(generation)
                if ttl:
                    self._cache[key] = time.monotonic() + (ttl if result else 120), copy.deepcopy(result)
                    if len(self._cache) > 256:
                        self._cache.popitem(last=False)
                leader.set_result(copy.deepcopy(result))
                return result, False
        except TMDBError as error:
            with self._lock:
                if generation == self._generation:
                    if error.code in ("auth", "access_denied"):
                        self._blocked = error.code
                    if error.code == "rate_limited":
                        self._cooldown = time.monotonic() + (error.retry_after or 900)
                leader.set_exception(TMDBError(error.code, error.retry_after, error.route))
            raise
        finally:
            with self._lock:
                self._pending.pop(key, None)

    def search(self, keyword, category="movie", *, deadline=None):
        if category != "movie" or not isinstance(keyword, str) or not keyword.strip():
            raise TMDBError("skipped")
        keyword = keyword.strip()[:200]
        params = {"query": keyword, "language": "zh-CN", "page": 1}
        generation = self._generation
        # 编辑器单源与顶栏共用适配器。电影、剧集各查一次，不能为第二支重置整批截止。
        start = time.monotonic()
        if deadline is None:
            deadline = start + _MANUAL_BUDGET
            movie_deadline = start + _MANUAL_BUDGET / 2
        else:
            deadline = min(deadline, start + _AGGREGATE_BUDGET)
            if deadline <= start:
                raise TMDBError("skipped")
            # 若已在搜索线程池排队，至少为剧集留出剩余预算的三成。
            movie_deadline = start + min(6.5, (deadline - start) * 0.7)
        result = SearchResults()
        groups = []
        for kind in _KIND:
            try:
                end = movie_deadline if kind == "movie" else deadline
                rows, hit = self._request(generation, "search/" + kind, params,
                                          lambda data: _rows(data, kind), end, 600)
                note("skipped" if hit else "ok" if rows else "empty", channel=kind)
                groups.append(rows)
                result.cached &= hit
            except TMDBError as error:
                note("failed", _health_code(error.code), error.retry_after, channel=kind)
                result.errors[kind] = TMDBError(error.code, error.retry_after, error.route)
                result.cached = False
        if len(result.errors) == len(_KIND):
            raise next(iter(result.errors.values()))
        if generation != self._generation:
            raise TMDBError("skipped")
        # 聚合只截前六项，按各自站内名次交错输出，避免剧集被整页电影挤掉。
        for group in zip_longest(*groups):
            result.extend(row for row in group if row is not None)
        return result

    def draft(self, ref, category="movie"):
        if not isinstance(ref, dict) or category != "movie" or ref.get("source") != "tmdb":
            raise TMDBError("skipped")
        generation = self._generation
        number = None
        if ref.get("kind") == "season":
            season_path(ref.get("id"))
            tid, raw = ref["id"].split(":")
            kind, number = "tv", int(raw)
        else:
            kind, tid = ref.get("kind"), _id(ref.get("id"))
        if kind not in ("movie", "tv") or not tid:
            raise TMDBError("skipped")
        try:
            result, hit = self._request(generation, f"{kind}/{tid}", {"language": "zh-CN"},
                                        lambda data: _draft(data, kind, tid), time.monotonic() + _MANUAL_BUDGET, 86400)
        except TMDBError as error:
            note("failed", _health_code(error.code), error.retry_after, channel=kind)
            raise
        def fetch(n):
            nonlocal hit
            season, cached = self._request(generation, season_path(f"{tid}:{n}"), {"language": "zh-CN"},
                                           lambda data: _season(result, n, data), time.monotonic() + _MANUAL_BUDGET, 86400)
            hit = hit and cached
            return season

        if number is not None:
            result = fetch(number)
            if not result:
                raise TMDBError("parse_changed")
        elif result.seasons:
            result.expansion = expand(result, fetch)
        result.cached = hit
        note("skipped" if hit else "ok", channel=kind)
        return result

    def test(self):
        def verify(data):
            if not isinstance(data.get("images"), dict):
                raise TMDBError("parse_changed")
            return {"ok": True}
        try:
            return self._request(self._generation, "configuration", {}, verify, time.monotonic() + _MANUAL_BUDGET, 0)[0]
        except TMDBError as error:
            note("failed", _health_code(error.code), error.retry_after)
            raise
