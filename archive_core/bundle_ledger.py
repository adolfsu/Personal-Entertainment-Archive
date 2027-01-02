"""以操作包原始字节的 SHA-256 为键保存首次回执。读写由调用方持锁。"""
import hashlib
import json
import logging
import re
from pathlib import Path

from . import storage


def _log_cleanup(module, operation, result, detail, level):
    logging.getLogger(__name__).log(level, '操作包台账临时文件清理失败')


class Ledger:
    def __init__(self, directory, on_record=None):
        self.on_record = on_record
        self.directory = Path(directory)
        self.journal = self.directory / 'commit.json'

    def stage(self, digest, receipt, destination, library):
        # 先持久化预期主库内容的指纹。主库原子替换后若中断，可补记原回执。
        self.directory.mkdir(parents=True, exist_ok=True)
        expected = hashlib.sha256(storage.library_bytes(library)).hexdigest()
        entry = dict(digest=digest, receipt=receipt, destination=destination, expected=expected)
        with storage.atomic_output(self.journal, log_event=_log_cleanup) as stream:
            stream.write(json.dumps(entry, ensure_ascii=False, allow_nan=False).encode('utf-8'))

    def recover(self, library_path):
        try:
            entry = self._read(self.journal)
        except FileNotFoundError:
            return
        if not isinstance(entry.get('digest'), str) or not isinstance(entry.get('expected'), str):
            raise ValueError('操作包提交记录损坏，请检查本机回执')
        if hashlib.sha256(Path(library_path).read_bytes()).hexdigest() == entry['expected']:
            entry['receipt']['revision'] = storage.file_revision(library_path)
            self.record(entry['digest'], entry['receipt'], entry['destination'])
        self.journal.unlink(missing_ok=True)

    def _path(self, digest, *, pending=False):
        if not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest):
            raise ValueError('操作包 SHA-256 无效')
        suffix = '.pending.json' if pending else '.json'
        return self.directory / (digest + suffix)

    @staticmethod
    def _read(path):
        try:
            data = json.loads(path.read_bytes())
            if isinstance(data, dict) and isinstance(data.get('receipt'), dict) and 'destination' in data:
                return data
        except (ValueError, RecursionError):
            pass
        raise ValueError('操作包台账损坏，请检查本机回执')

    def get(self, digest):
        for pending in (False, True):
            try:
                return self._read(self._path(digest, pending=pending))['receipt']
            except FileNotFoundError:
                continue
        return None

    def contains(self, digest):
        return self._path(digest).is_file() or self._path(digest, pending=True).is_file()

    def record(self, digest, receipt, destination=None):
        if self.get(digest) is not None:
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self._path(digest, pending=destination is not None)
        data = dict(receipt=receipt, destination=destination)
        with storage.atomic_output(path, log_event=_log_cleanup) as stream:
            stream.write(json.dumps(data, ensure_ascii=False, allow_nan=False).encode('utf-8'))
        if self.on_record:
            self.on_record(digest, receipt)

    def pending(self, destination):
        results = []
        for path in sorted(self.directory.glob('*.pending.json')):
            data = self._read(path)
            if data['destination'] == destination:
                results.append((path.name.split('.')[0], data['receipt']))
        return results

    def mark_sent(self, digest, destination):
        # 发送成功只改本地文件名。网络失败、重启或切换账户均保留原回执。
        path = self._path(digest, pending=True)
        if path.exists() and self._read(path)['destination'] == destination:
            path.replace(self._path(digest))
