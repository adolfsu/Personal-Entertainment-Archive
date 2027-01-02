"""助手交换通道。网络等待在档案锁外，按目标串行发布回执和镜像。"""
import hashlib
import json
import time
from concurrent.futures import Future
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock, Thread

from . import assistant_exchange, bundle_ledger, exchange_reports, jianguoyun, storage


def parse_file(raw):
    if len(raw) > 2_000_000:
        raise ValueError('操作包不能超过 2 MB')
    try:
        bundle = json.loads(raw.decode('utf-8-sig'))
    except (ValueError, RecursionError):
        raise ValueError('操作包不是完整的 UTF-8 JSON，请检查文件或稍后重试') from None
    assistant_exchange.validate_bundle(bundle)
    return bundle, hashlib.sha256(raw).hexdigest()


def encode(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2).encode('utf-8')


def timestamp():
    return datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')


class Exchange:
    def __init__(self, base_dir, lib_path, archive_lock, snapshot, version='未标注'):
        self.config = jianguoyun.Config(base_dir)
        self.library = Path(lib_path)
        self.directory = self.library.parent / '.muse'
        self.cache = self.directory / 'covers'
        self.reports = exchange_reports.Reports(self.directory, version)
        self.ledger = bundle_ledger.Ledger(self.directory / 'receipts', self.reports.committed)
        self.archive_lock = archive_lock
        self.snapshot = snapshot
        self.network_lock = Lock()
        self.startup = None

    def start(self, log_event):
        if not self.config.status()['configured']:
            return
        client = self.config.client()
        future = Future()
        self.startup = (client.destination, time.monotonic(), future)

        def check():
            try:
                result = self.run(client, check=True)
                future.set_result(result)
                if result['errors']:
                    log_event('exchange', 'startup', 'partial', '回执或镜像待补传')
            except Exception as exc:
                message = str(exc) if isinstance(exc, ValueError) else '坚果云启动检查失败，请检查网络和本机交换记录'
                future.set_exception(ValueError(message))
                log_event('exchange', 'startup', 'fail', message)

        Thread(target=check, name='pea-exchange', daemon=True).start()

    def check(self, client, startup):
        # 网页首屏复用刚启动的后台检查，手动同步始终重新列目录。
        initial = self.startup
        self.startup = None
        if startup and initial:
            destination, started, future = initial
            if client.destination == destination and time.monotonic() - started < 30:
                return future.result()
        return self.run(client, check=True)

    def _state(self, client):
        path = self.directory / (client.destination + '.json')
        try:
            state = json.loads(path.read_bytes())
        except FileNotFoundError:
            state = {'files': {}}
        if not isinstance(state, dict) or not isinstance(state.get('files'), dict):
            raise ValueError('坚果云同步记录损坏，请检查本机交换目录')
        return path, state

    @staticmethod
    def _save(path, state):
        path.parent.mkdir(parents=True, exist_ok=True)
        with storage.atomic_output(path, log_event=lambda *args: None) as stream:
            stream.write(encode(state))

    def download(self, client, name):
        with self.network_lock:
            scope = client.destination + ':' + hashlib.sha256(str(name).encode('utf-8')).hexdigest()
            try:
                raw = client.download(name)
                bundle, digest = parse_file(raw)
                # 仅缓存已完整下载的不可变文件。文件名中的短哈希不作为幂等依据。
                path, state = self._state(client)
                state['files'][name] = digest
                self._save(path, state)
            except (ValueError, OSError) as exc:
                code = exchange_reports.sync_failure(exc)
                self.reports.event('下载操作包', 'file' if code == 'local' and isinstance(exc, ValueError) else code,
                                   destination=scope)
                raise
            self.reports.event('下载操作包', destination=scope)
            return bundle, digest

    def _publish(self, client, path, state):
        with self.archive_lock:
            self.ledger.recover(self.library)
            pending = self.ledger.pending(client.destination)
        errors = []
        sent = 0
        for digest, receipt in pending:
            try:
                client.upload(f'operation_result_{digest[:12]}.json', encode(receipt))
                with self.archive_lock:
                    self.ledger.mark_sent(digest, client.destination)
                self.reports.event('上传回执', destination=client.destination, digest=digest)
                sent += 1
            except (OSError, ValueError) as exc:
                self.reports.event('上传回执', exchange_reports.sync_failure(exc), destination=client.destination,
                                   digest=digest, receipt=True)
                if isinstance(exc, FileExistsError):
                    errors.append(f'回执 {digest[:12]} 已有同名文件，无法核验，已保留原件')
                    continue
                errors.append(f'回执待重试：{exc}' if isinstance(exc, ValueError) else '回执状态保存失败，请重试')
                break
        uploaded = False
        try:
            lib, revision = self.snapshot()
            if state.get('revision') != revision:
                data = encode(assistant_exchange.mirror_snapshot(lib, revision))
                client.upload(f'mirror_snapshot_{timestamp()}.json', data)
                state['revision'] = revision
                self._save(path, state)
                uploaded = True
            self.reports.event('上传镜像', destination=client.destination)
        except (ValueError, KeyError, TypeError, OSError) as exc:
            self.reports.event('上传镜像', exchange_reports.sync_failure(exc), destination=client.destination)
            errors.append(f'镜像待重试：{exc}' if isinstance(exc, ValueError) else '镜像生成或保存失败，请检查档案')
        return dict(receiptsSent=sent, mirrorUploaded=uploaded, errors=errors)

    def run(self, client, *, check):
        with self.network_lock:
            try:
                path, state = self._state(client)
                client.ensure()
                names = client.list_bundles() if check else []
                result = self._publish(client, path, state)
            except Exception as exc:
                if check:
                    self.reports.event('检查操作包', exchange_reports.sync_failure(exc), destination=client.destination)
                raise
            if check:
                self.reports.event('检查操作包', destination=client.destination)
                with self.archive_lock:
                    # 仅列目录和检查本地台账，下载与预览由用户发起。
                    files = state['files']
                    pending = [name for name in names if name not in files or not self.ledger.contains(files[name])]
                result.update(pending=pending, processed=len(names) - len(pending))
            return result
