"""本机来源诊断：只收固定枚举与统计，不接收关键词、地址、档案或凭据。"""
import json
import socket
import ssl
import threading
from concurrent.futures import CancelledError
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError, URLError

from .storage import atomic_output


_PROVIDERS = ('bangumi', 'douban', 'anilist', 'steam', 'weread', 'web', 'cinemeta',
              'bilibili', 'hongguo', 'tmdb')
_ALLOWED = set(_PROVIDERS) | {'qidian', 'fanqie', 'ciweimao', 'bing', 'douban_game'}
_CHANNELS = {'anime', 'manga', 'game', 'novel', 'book', 'movie', 'tv', 'shortdrama',
             'series', 'default', 'all', 'web', 'image'}
_OPERATIONS = {'search', 'detail', 'link', 'image', 'check'}
_STATUSES = {'ok', 'empty', 'partial', 'failed', 'unknown', 'skipped'}
_ERRORS = ('', 'unknown', 'parse_changed', 'network', 'timeout', 'upstream',
           'auth', 'challenge', 'access_denied', 'rate_limited')
_SKIP = {'not_found', 'cancelled', 'skipped', 'cached', 'disabled'}
_TIMES = ('lastAttemptAt', 'lastSuccessAt', 'lastHitAt', 'cooldownUntil')
_current = ContextVar('source_observation', default=None)


def _utc():
    return datetime.now(timezone.utc)


def _stamp(instant):
    return instant.isoformat(timespec='seconds').replace('+00:00', 'Z')


def _seconds(value):
    try:
        delay = int(value)
    except (TypeError, ValueError, OverflowError):
        try:
            delay = int((parsedate_to_datetime(value) - _utc()).total_seconds())
        except (TypeError, ValueError, OverflowError, AttributeError):
            return 0
    return max(0, min(delay, 365 * 86400))


def _classify(error):
    """只根据状态码、异常类型和适配器公开的原因码判断，不解析异常原文。"""
    if isinstance(error, HTTPError):
        fixed = {401: 'auth', 403: 'access_denied', 404: 'not_found', 408: 'timeout',
                 429: 'rate_limited'}
        code = fixed.get(error.code, 'upstream' if 500 <= error.code < 600 else 'unknown')
        return code, _seconds((error.headers or {}).get('Retry-After'))
    if isinstance(error, CancelledError):
        return 'skipped', 0
    if isinstance(error, URLError):
        return ('timeout' if isinstance(error.reason, TimeoutError) else 'network'), 0
    if isinstance(error, TimeoutError):
        return 'timeout', 0
    if isinstance(error, (ConnectionError, socket.gaierror, ssl.SSLError)):
        return 'network', 0
    if isinstance(error, json.JSONDecodeError):
        return 'parse_changed', 0
    code = getattr(error, 'code', None)
    if isinstance(code, str) and (code in _ERRORS or code in _SKIP):
        return code, _seconds(getattr(error, 'retry_after', 0))
    return 'unknown', 0


def _outcome(status, code, retry_after):
    if isinstance(code, Exception):
        code, delay = _classify(code)
        retry_after = retry_after or delay
    if not isinstance(code, str):
        code = 'unknown'
    if code in _SKIP or status == 'skipped':
        return None
    if status in ('ok', 'empty'):
        return status, '', 0
    if code not in _ERRORS or not code:
        code = 'unknown'
    if status not in ('failed', 'partial') or (status == 'failed' and code == 'unknown'):
        return 'unknown', 'unknown', 0
    return status, code, (_seconds(retry_after) or 900) if code == 'rate_limited' else 0


def _combine(events):
    states = {state for state, _, _ in events}
    code = max((reason for _, reason, _ in events), key=_ERRORS.index)
    if 'partial' in states or (states & {'ok', 'empty'} and states & {'failed', 'unknown'}):
        status = 'partial'
    else:
        status = next(s for s in ('failed', 'ok', 'empty', 'unknown') if s in states)
    return status, code, max(delay for _, _, delay in events)


def note(status, code='', retry_after=0, *, channel=None, source=None, operation=None):
    """适配器可主动标注降级、缓存或分支结果，未被观察的请求不触发任何操作。"""
    observation = _current.get()
    if observation is not None:
        observation.noted = True
        provider, kind, action = observation.key
        observation.batch.record(source or provider, channel or kind, operation or action,
                                 status, code, retry_after)


class _Observation:
    def __init__(self, batch, key):
        self.batch = batch
        self.key = key
        self.noted = False
        self.status = 'unknown'

    def result(self, value):
        if getattr(value, 'cached', False):
            self.status = 'skipped'
        elif getattr(value, 'partial', False):
            self.status = 'partial'
        elif isinstance(value, list):
            self.status = 'ok' if value else 'empty'
        elif isinstance(value, dict) and value:
            self.status = 'ok'
        return value


class _Batch:
    """一次用户操作。同一分桶可以有多个消费者，仅在 finish 时结算一次。"""
    def __init__(self, owner, number):
        self.owner = owner
        self.number = number
        self.events = {}
        self.lock = threading.Lock()

    def record(self, source, channel, operation, status, code='', retry_after=0):
        if not all(isinstance(item, str) for item in (source, channel, operation, status)):
            return
        if source not in _ALLOWED or channel not in _CHANNELS or operation not in _OPERATIONS:
            return
        if source == 'douban':
            channel = {'manga': 'book', 'novel': 'book', 'anime': 'movie'}.get(channel, channel)
        outcome = _outcome(status, code, retry_after)
        if outcome is not None:
            with self.lock:
                if self.events is not None:
                    self.events.setdefault((source, channel, operation), set()).add(outcome)

    def error(self, source, channel, operation, exception):
        self.record(source, channel, operation, 'failed', exception)

    @contextmanager
    def observe(self, source, channel, operation):
        observer = _Observation(self, (source, channel, operation))
        token = _current.set(observer)
        try:
            yield observer
        except Exception as error:
            if not observer.noted:
                self.error(*observer.key, error)
            raise
        else:
            if not observer.noted:
                self.record(*observer.key, observer.status)
        finally:
            _current.reset(token)

    def finish(self):
        with self.lock:
            events, self.events = self.events, None
        if events:
            self.owner._commit(self.number, events)


def _blank():
    return dict.fromkeys(_TIMES, '') | {'status': 'unknown', 'lastErrorCode': '',
                                        'consecutiveFailures': 0, 'alert': False}


def _advance(row, outcome, now):
    status, code, delay = outcome
    row.update(status=status, lastAttemptAt=_stamp(now), lastErrorCode=code)
    if status in ('ok', 'empty'):
        row.update(lastSuccessAt=_stamp(now), consecutiveFailures=0, cooldownUntil='')
        if status == 'ok':
            row['lastHitAt'] = _stamp(now)
    elif status == 'failed' and code not in ('auth', 'access_denied', 'challenge', 'rate_limited'):
        row['consecutiveFailures'] = min(999999, row['consecutiveFailures'] + 1)
    if delay:
        row['cooldownUntil'] = max(row['cooldownUntil'], _stamp(now + timedelta(seconds=delay)))
    row['alert'] = row['consecutiveFailures'] >= 3


def _restore(row):
    # 读取时也重建固定字段，文件里多余的内容永远不会回送浏览器。
    result = _blank()
    for key in _TIMES:
        text = row[key]
        if text:
            text = _stamp(datetime.strptime(text, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc))
        result[key] = text or ''
    count = row['consecutiveFailures']
    if (row['status'] not in _STATUSES or row['lastErrorCode'] not in _ERRORS or
            type(count) is not int or not 0 <= count <= 999999):
        raise ValueError('无效的诊断记录')
    result.update(status=row['status'], lastErrorCode=row['lastErrorCode'],
                  consecutiveFailures=count, alert=count >= 3)
    return result


class SourceHealth:
    """每个本机服务一个实例。无网络访问；不持有档案锁，也不触碰档案及快照。"""
    def __init__(self, base_dir):
        self.path = Path(base_dir) / 'data' / 'source-health.json'
        self._lock = threading.Lock()
        self._writer = threading.Lock()
        self._sequence = self._reset_at = 0
        self._version = self._saved = 0
        self._latest = {}
        self._latest_bucket = {}
        self._providers = {}
        self._buckets = {}
        self._persistent = True
        self._corrupt = False
        self._load()

    def _load(self):
        try:
            if self.path.is_symlink() or self.path.parent.is_symlink():
                raise ValueError('不读取链接')
            with self.path.open('rb') as f:
                raw = f.read(1024 * 1024 + 1)
                if len(raw) > 1024 * 1024:
                    raise ValueError('诊断记录过大')
                data = json.loads(raw)
            if data['version'] != 1:
                raise ValueError('不兼容的版本')
            for item in data['providers']:
                name = item['source']
                if name not in _ALLOWED:
                    continue
                self._providers[name] = _restore(item)
                for row in item['buckets']:
                    channel, operation = row['channel'], row['operation']
                    if channel in _CHANNELS and operation in _OPERATIONS:
                        self._buckets[name, channel, operation] = _restore(row)
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, RecursionError, OverflowError):
            self._providers.clear()
            self._buckets.clear()
            self._persistent = False
            self._corrupt = True  # 保留损坏文件，明确重置后才允许覆盖。

    def begin(self):
        with self._lock:
            self._sequence += 1
            return _Batch(self, self._sequence)

    def cooling(self, source):
        with self._lock:
            return self._providers.get(source, {}).get('cooldownUntil', '') > _stamp(_utc())

    def _commit(self, number, events):
        with self._lock:
            now = _utc()
            by_source = {}
            for key, results in events.items():
                source = key[0]
                if number <= self._latest_bucket.get(key, self._reset_at):
                    continue
                self._latest_bucket[key] = number
                outcome = _combine(results)
                _advance(self._buckets.setdefault(key, _blank()), outcome, now)
                by_source.setdefault(source, []).append(outcome)
            if not by_source:
                return
            for source, outcomes in by_source.items():
                row = self._providers.setdefault(source, _blank())
                if number > self._latest.get(source, self._reset_at):
                    self._latest[source] = number
                    _advance(row, _combine(outcomes), now)
                    if any(status == 'ok' for status, _, _ in outcomes):
                        row['lastHitAt'] = _stamp(now)
                # 总览不相加；仅同频道、同操作的连续失败触发告警。
                buckets = [b for k, b in self._buckets.items() if k[0] == source]
                row['consecutiveFailures'] = max(b['consecutiveFailures'] for b in buckets)
                row['alert'] = any(b['alert'] for b in buckets)
                row['cooldownUntil'] = max(b['cooldownUntil'] for b in buckets)
            self._version += 1
        self.flush()

    def _rows(self):
        result = []
        for source in (*_PROVIDERS, *sorted(self._providers.keys() - set(_PROVIDERS))):
            buckets = [dict(row, channel=k[1], operation=k[2])
                       for k, row in sorted(self._buckets.items()) if k[0] == source]
            result.append(dict(self._providers.get(source, _blank()), source=source, buckets=buckets))
        return result

    def snapshot(self):
        with self._lock:
            return {'ok': True, 'persistent': self._persistent, 'providers': self._rows()}

    def reset(self):
        with self._lock:
            self._reset_at = self._sequence
            self._latest.clear()
            self._latest_bucket.clear()
            self._providers.clear()
            self._buckets.clear()
            self._corrupt = False
            self._version += 1
        self.flush()
        return self.snapshot()

    def flush(self):
        # 串行写者取最新快照；状态锁只用于复制内存，磁盘异常不影响作品操作。
        with self._writer:
            with self._lock:
                if self._saved == self._version or self._corrupt:
                    return self._persistent
                version = self._version
                data = {'version': 1, 'providers': self._rows()}
            try:
                if self.path.is_symlink() or self.path.parent.is_symlink():
                    raise OSError('不写入链接')
                self.path.parent.mkdir(exist_ok=True)
                with atomic_output(str(self.path), log_event=lambda *_: None) as output:
                    output.write(json.dumps(data, separators=(',', ':')).encode('utf-8'))
            except OSError:
                with self._lock:
                    self._persistent = False
                return False
            with self._lock:
                self._saved = version
                self._persistent = True
            return True
