"""本地待处理报告。只从允许的定位字段和固定文案生成，不复制回执、异常或配置。"""
import json
import re
import threading
import uuid
from datetime import datetime

from . import storage


OPERATIONS = {'create_work': '新建作品', 'append_experience': '追加经历', 'set_rating': '改评分',
              'replace_cover': '换封面', 'update_series': '更新系列'}
MANUAL = '欧阳手动操作'
MUSE = 'Muse 助手侧记录'
LOCAL = '本地 PEA'
NETWORK = '网络或坚果云问题'
DATA = '本地数据问题'
COVER = '封面下载失败'
# 不能把异常、自由文本、图片链接或经历原文直接作为处理建议。
MESSAGES = {
    'missing': ('未匹配', '当前档案找不到对应的作品或系列。', '按最新镜像核对目标 ID，同包新作请核对临时键。', MUSE),
    'parent': ('未匹配', '这条记录依赖的新作未能建档。', '先核对同包建档项和临时键，再重新生成操作包。', MUSE),
    'same_title': ('疑似重复', '已有同名或同别名作品，未自动合并。', '核对年份、季数和来源，确认是否为同一部作品。', MANUAL),
    'duplicate': ('疑似重复', '已有相同记录，本次已跳过。', '核对原记录，内容一致即可标记已处理。', MANUAL),
    'rating': ('冲突', '同一包里给这部作品填了不同评分。', '确认最终评分，只保留一条评分操作。', MUSE),
    'conflict': ('冲突', '作品身份或来源信息不一致，无法唯一确定目标。', '核对作品、来源和目标 ID 后再导入。', MANUAL),
    'invalid': (DATA, '记录的字段或格式未通过校验。', '核对该项的操作类型、必填字段和值，再生成操作包。', MUSE),
    'file': (DATA, '操作包无法读取或格式不完整。', '核对文件大小和 UTF-8 JSON 格式，重新导出后再导入。', MUSE),
    'version': ('版本变化', '操作包或预览与当前档案版本不一致。', '按当前版本重新预览，核对变更后再确认。', MANUAL),
    'cover': (COVER, '未能取得可用的封面图片。', '检查图片直链，换用可访问的图片后单独补封面。', MUSE),
    'cover_save': (COVER, '封面文件未能保存到本地。', '检查磁盘空间和写入权限后单独补封面。', LOCAL),
    'local': (DATA, '本地档案或交换记录读写失败。', '检查磁盘空间和读写权限，刷新档案确认结果后重试。', LOCAL),
    'network': (NETWORK, '与坚果云的通信未完成。', '检查网络和同步设置，再从顶栏同步重试。', MANUAL),
    'auth': (NETWORK, '坚果云未通过身份或权限验证。', '在同步设置中核对账号、应用密码和目录权限，再测试连接。', MANUAL),
    'exists': ('冲突', '云端已有同名回执，无法核对内容。', '检查交换目录中的同名文件，保留原件后再同步。', MANUAL),
    'destination': (NETWORK, '交换目录已更换，原回执仍待上传。', '切回原账号和交换目录，再同步补传。', MANUAL),
}
_SENSITIVE = re.compile(r'(?i)[/\\@\x00-\x1f\x7f\ud800-\udfff]|authorization|bearer|basic\s|password|passwd|token|'
                        r'api[_ -]?key|secret|cookie|sk-|密码|令牌|密钥|凭据|[a-z0-9_-]{40,}|eyJ[\w-]+\.')


def report_label(value):
    if not isinstance(value, str) or not value.strip():
        return ''
    return '已脱敏' if _SENSITIVE.search(value) else value.strip()[:100]


def _issue(code, operation, title='整批', record='整批', *, cover=False):
    category, reason, suggestion, owner = MESSAGES[code]
    return dict(category=category, reason=reason, suggestion=suggestion, owner=owner, operation=operation,
                title=title, record=record, cover=cover)


# 只有固定的图片失败原因可以进入可复制的报告，其他异常沿用通用文案。
IMAGE_ERRORS = {
    'empty': '图片内容为空',
    'mime': '声明类型不受支持，请使用 PNG、JPEG、WebP 或 GIF 图片',
    'format': '图片内容无效，无法识别 PNG、JPEG、WebP 或 GIF 文件头',
    'mismatch': '图片内容与声明类型（MIME）不符',
    'extension': '图片扩展名与实际格式不符',
    'damaged': '图片数据不完整或像素尺寸无效',
    'pixels': '图片超过 5000 万像素的大小限制',
    'limit': '图片超出大小限制',
    'transfer': '图片传输不完整',
    'redirect': '图片重定向无效或超过 3 次',
    'timeout': '图片下载超时',
    'storage': '封面文件保存失败',
}
_PUBLIC_ERRORS = {'禁止本机、内网及非公网封面地址', '域名解析到本机、内网或非公网地址',
                  '封面地址不是公开域名', 'TMDB 封面重定向超出受信图片域名',
                  '只接受公开 HTTP(S) 默认端口直链，禁止凭据、签名或片段', '封面链接格式无效或过长', '封面链接格式无效'}


def image_issue(reason, operation, title, record, *, local=False, cover=True):
    issue = _issue('cover', operation, title, record, cover=cover)
    if reason in _PUBLIC_ERRORS:
        issue.update(reason='图片链接或重定向目标不符合公网直链要求。', suggestion='换用可直接访问的公开图片地址。')
    elif reason in IMAGE_ERRORS.values():
        issue['reason'] = reason + '。'
        if reason == IMAGE_ERRORS['storage']:
            return _issue('cover_save', operation, title, record, cover=cover)
        if reason in (IMAGE_ERRORS['pixels'], IMAGE_ERRORS['limit']):
            issue['suggestion'] = '缩小图片尺寸或压缩文件后重试。'
        elif reason in (IMAGE_ERRORS['redirect'], IMAGE_ERRORS['timeout']):
            issue['suggestion'] = '检查网络，或换用可直接访问的公开图片地址。'
        else:
            issue['suggestion'] = '核对图片类型和扩展名，换用完整的 PNG、JPEG、WebP 或 GIF 图片。'
    if local:
        issue.update(category=DATA, owner=MANUAL)
    return issue


def image_report(reason, operation, version, *, local=False, cover=True, title='当前图片'):
    issue = image_issue(reason, operation, report_label(title), '本地文件' if local else '远程图片',
                        local=local, cover=cover)
    if issue['owner'] == MUSE:
        issue['owner'] = MANUAL
    return dict(issue, time=datetime.now().astimezone().isoformat(timespec='seconds'), version=version,
                batch='不适用', receipt='不适用')


def _failure(row):
    state = row.get('state')
    reason = row.get('reason', '')
    if state == 'duplicate':
        return 'duplicate'
    if state == 'conflict':
        if reason.startswith('疑似重复'):
            return 'same_title'
        if reason.startswith('同包内同一作品有不同评分'):
            return 'rating'
        return 'conflict'
    if state == 'failed':
        if reason.startswith('依赖建档未成功'):
            return 'parent'
        if '不存在' in reason or reason.startswith(('缺少目标', 'targetWorkId')):
            return 'missing'
        if reason.startswith(('封面', 'coverUrl')):
            return 'cover'
        return 'invalid'
    return None


def _items(rows, forced=None, titles=None):
    # 提前建立临时键索引，兼容先经历后建档和未成功解析的临时引用。
    names = {}
    for row in rows:
        key = row.get('clientWorkKey')
        if isinstance(key, str):
            names[key] = row.get('title')
    for index, row in enumerate(rows, 1):
        op = row.get('op')
        operation = OPERATIONS.get(op, '导入记录') if isinstance(op, str) else '导入记录'
        wid = report_label(row.get('targetWorkId')) or report_label(row.get('seriesId'))
        key = report_label(row.get('targetClientWorkKey')) or report_label(row.get('clientWorkKey'))
        title = report_label(row.get('title')) or report_label(names.get(key)) or report_label((titles or {}).get(wid))
        title = title or ('系列待匹配' if op == 'update_series' else '作品待匹配')
        record = f'第 {index} 项'
        if wid or key:
            record += ' · ' + (('ID ' + wid) if wid else ('临时键 ' + key))
        date = row.get('date')
        if isinstance(date, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', date):
            record += ' · ' + date
        code = forced or _failure(row)
        if code:
            yield _issue(code, operation, title, record, cover=code == 'cover')
        if not forced and row.get('coverStatus') == 'failed' and code != 'cover':
            action = {'create_work': '补作品封面', 'update_series': '换系列封面'}.get(op, '换封面')
            yield image_issue(row.get('coverReason'), action, title, record)


def sync_failure(exc):
    if isinstance(exc, FileExistsError):
        return 'exists'
    if isinstance(exc, (ConnectionError, TimeoutError)):
        return 'network'
    if isinstance(exc, ValueError) and '应用密码' in str(exc):
        return 'auth'
    if isinstance(exc, ValueError) and ('坚果云' in str(exc) or '网络' in str(exc)) and '记录' not in str(exc):
        return 'network'
    return 'local'


class Reports:
    """按批次或同步目标替换，仅保留未处理项。报告写入失败不能改变主档案提交结果。"""
    def __init__(self, directory, version):
        self.path = directory / 'issues.json'
        self.version = version
        self.lock = threading.Lock()
        self.unsaved = None
        self.unreadable = False

    def _read(self):
        if self.unsaved is not None:
            return self.unsaved
        try:
            data = json.loads(self.path.read_bytes())
            if not isinstance(data, dict):
                raise ValueError('待处理报告格式无效')
            for rows in data.values():
                if not isinstance(rows, list) or any(not isinstance(row, dict) or 'id' not in row for row in rows):
                    raise ValueError('待处理报告格式无效')
        except FileNotFoundError:
            return {}
        except (ValueError, OSError, RecursionError):
            # 保留原文件供修复，当前会话的新增报告仍能复制。
            self.unreadable = True
            self.unsaved = {}
            return self.unsaved
        return data

    def _save(self, groups):
        self.unsaved = groups
        if self.unreadable:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with storage.atomic_output(self.path, log_event=lambda *args: None) as stream:
                stream.write(json.dumps(groups, ensure_ascii=False).encode('utf-8'))
            self.unsaved = None
        except OSError:
            # 磁盘空间不足时仍可在当前进程查看和复制，下次更新时重试。
            pass

    def current(self, resolve=None):
        with self.lock:
            groups = self._read()
            if resolve:
                for key, items in groups.items():
                    remaining = [item for item in items if item['id'] != resolve]
                    if len(remaining) != len(items):
                        groups[key] = remaining
                        self._save({k: v for k, v in groups.items() if v})
                        break
            items = [item for rows in reversed(groups.values()) for item in rows]
            return dict(items=items, saved=self.unsaved is None)

    def _replace(self, scope, items, digest='', receipt=False):
        with self.lock:
            groups = self._read()
            previous = groups.pop(scope, None)
            if items:
                stamp = datetime.now().astimezone().isoformat(timespec='seconds')
                for item in items:
                    item.update(id=uuid.uuid4().hex, time=stamp, version=self.version,
                                batch=digest[:12] or '不适用',
                                receipt=f'operation_result_{digest[:12]}.json' if receipt else '未生成')
                groups[scope] = items
            if items or previous or self.unsaved is not None:
                self._save(groups)

    def bundle(self, digest, rows, *, receipt=False, failure=None, titles=None):
        self._replace('bundle:' + digest, list(_items(rows, failure, titles)), digest, receipt)

    def committed(self, digest, result):
        self.bundle(digest, result['items'], receipt=True)
        self.event('保存回执', digest=digest)

    def stale(self, digest, operations, lib):
        titles = {work['id']: work['title'] for work in lib['works']}
        titles.update({s['id']: s['name'] for s in lib.get('series', [])})
        rows = []
        for op in operations:
            row = dict(op) if isinstance(op, dict) else {}
            if isinstance(row.get('work'), dict):
                row['title'] = row['work'].get('title')
            rows.append(row)
        self.bundle(digest, rows, failure='version', titles=titles)

    def event(self, operation, code=None, *, destination='', digest='', receipt=False, cover=False):
        scope = ':'.join((operation, destination, digest))
        items = [_issue(code, operation, cover=cover)] if code else []
        self._replace(scope, items, digest, receipt)
