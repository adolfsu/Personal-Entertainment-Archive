"""Muse v1：显式投影与操作适配。无文件、配置、媒体或网络访问。"""
import json
import re
from datetime import datetime, timezone

from . import catalog, provenance


_WORK = set('id category title originalTitle aliases year summary tags creators seriesLinks status rating '
            'currentExperienceId lastExperienceAt refs experiences'.split())
_SERIES = set('id name kind memberOrder status rating experiences'.split())
_ROOT = set('protocolVersion type complete revision createdAt works series'.split())
_PRIVATE = re.compile(r'(?i)(?:[a-z]:[\\/]|\\\\|file:|data:(?:image|audio)/|(?:^|[\s：:])/(?!/)|'
                      r'(?:api[_-]?key|token|authorization)\s*[:=]|bearer\s+|eyJ[\w-]+\.[\w-]+\.)')


def _text(value):
    if not isinstance(value, str):
        return ''
    return '[已隐藏]' if _PRIVATE.search(value) else value


def _index(view):
    return [dict(id=e['id'], date=e.get('date') or '', status=e.get('status') or '',
                 content=_text(e.get('content'))[:120]) for e in view['experiences']]


def _work(item):
    view = catalog.work_view(item, experience_records=catalog.experience_records)
    result = dict(id=view['id'], category=view.get('category', ''), title=_text(view.get('title')),
                originalTitle=_text(view.get('originalTitle')), aliases=[_text(a) for a in view.get('aliases', [])],
                year=str(view.get('year') or ''), summary=_text(view.get('summary')), tags=[_text(t) for t in view.get('tags', [])],
                creators=[dict(name=_text(c.get('name')), role=_text(c.get('role'))) for c in view.get('creators', [])],
                seriesLinks=[dict(id=l['id'], role=_text(l.get('role')) or 'main', required=bool(l.get('required', True)))
                             for l in view['seriesLinks']], status=view['status'], rating=view.get('rating'),
                currentExperienceId=view['currentExperienceId'], lastExperienceAt=view['lastExperienceAt'],
                refs=[dict(provider=p, kind=k, id=i) for p, k, i in sorted(provenance._identities(item))],
                experiences=_index(view))
    if url := provenance.cover_origin(item):
        result['coverUrl'] = url
    return result


def mirror_snapshot(lib, revision):
    def series_view(item, library, members):
        return catalog.series_view(item, library, members, experience_records=catalog.experience_records)
    series = catalog.series_views(lib, lib.get('series', []), series_view=series_view)
    snapshot = dict(protocolVersion=1, type='mirror_snapshot', complete=True, revision=revision,
                    createdAt=datetime.now(timezone.utc).isoformat(), works=[_work(w) for w in lib['works']],
                    series=[dict(id=s['id'], name=_text(s.get('name')), kind=s.get('kind', 'mixed'),
                                 memberOrder=[m['id'] for m in s['members']], status=s['baseStatus'],
                                 rating=s.get('rating'), experiences=_index(s)) for s in series])
    return validate_mirror(snapshot)


def _require(ok, message='镜像结构不正确，保留旧镜像'):
    if not ok:
        raise ValueError(message)


def validate_mirror(snapshot):
    """先完整解析、校验再交给调用方替换；坏 JSON 或非完整快照抛 ValueError。"""
    if isinstance(snapshot, (str, bytes)):
        snapshot = json.loads(snapshot)
    _require(isinstance(snapshot, dict) and set(snapshot) == _ROOT and snapshot['type'] == 'mirror_snapshot'
             and type(snapshot['protocolVersion']) is int and snapshot['protocolVersion'] == 1
             and snapshot['complete'] is True)
    for key in ('revision', 'createdAt'):
        _require(isinstance(snapshot[key], str) and snapshot[key].strip())
    datetime.fromisoformat(snapshot['createdAt'])
    nested = {'experiences': {'id', 'date', 'status', 'content'}, 'refs': {'provider', 'kind', 'id'},
              'creators': {'name', 'role'}, 'seriesLinks': {'id', 'role', 'required'}}
    for collection, fields in [('works', _WORK), ('series', _SERIES)]:
        _require(isinstance(snapshot[collection], list))
        seen = set()
        for row in snapshot[collection]:
            allowed = fields | {'coverUrl'} if collection == 'works' else fields
            _require(isinstance(row, dict) and fields <= set(row) <= allowed)
            for key, value in row.items():
                if key == 'coverUrl':
                    provenance.cover_link(value)
                elif key == 'rating':
                    _require(value is None or (type(value) in (float, int) and 0 <= value <= 10))
                elif key in nested:
                    _require(isinstance(value, list))
                    for obj in value:
                        _require(isinstance(obj, dict) and set(obj) == nested[key])
                        for field, text in obj.items():
                            _require(type(text) is bool if field == 'required' else isinstance(text, str) and text == _text(text))
                        if key == 'refs':
                            _require(provenance._ident(obj['provider'], obj['kind'], obj['id']))
                        if key == 'experiences':
                            _require(len(obj['content']) <= 120)
                elif key in ('tags', 'aliases', 'memberOrder'):
                    _require(isinstance(value, list) and all(isinstance(v, str) and v == _text(v) for v in value))
                elif key != 'currentExperienceId' or value is not None:
                    _require(isinstance(value, str) and value == _text(value))
            _require(row['id'] and row['id'] not in seen)
            seen.add(row['id'])
    return snapshot


_CREATE = {'category', 'title', 'originalTitle', 'year', 'summary', 'tags', 'aliases', 'creators', 'seriesLinks', 'refs', 'coverUrl'}


def validate_bundle(bundle):
    _require(isinstance(bundle, dict) and set(bundle) == {'protocolVersion', 'type', 'baseRevision', 'operations'}
             and type(bundle['protocolVersion']) is int and bundle['protocolVersion'] == 1
             and bundle['type'] == 'operation_bundle' and isinstance(bundle['baseRevision'], str)
             and bundle['baseRevision'].strip() and isinstance(bundle['operations'], list)
             and 0 < len(bundle['operations']) <= 500, '需要 v1 操作包、来源版本和 1–500 项操作')
    _require(len(json.dumps(bundle, ensure_ascii=False, allow_nan=False).encode('utf8')) <= 2_000_000, '操作包过大')


def _new_work(lib, raw, normalize_work):
    _require(isinstance(raw, dict) and set(raw) <= _CREATE, '仅支持基本资料、系列关联与来源身份')
    _require(isinstance(raw.get('category'), str) and raw['category'] in catalog.CATEGORIES, '分类无效')
    _require(isinstance(raw.get('title'), str) and raw['title'].strip(), '缺少标题')
    payload = dict(raw)
    # 不能把远程链接交给 normalize_work，否则预览时就会下载。
    if 'coverUrl' in payload:
        url = payload.pop('coverUrl')
        _require(isinstance(url, str) and re.match(r'(?i)^https?://', url),
                 'coverUrl 须为非空 HTTP(S) 直链；无封面时请省略字段')
    for key in ('originalTitle', 'summary', 'year'):
        _require(isinstance(raw.get(key, ''), str) or (key == 'year' and type(raw[key]) is int), '作品文本格式不正确')
    for key in ('aliases', 'tags', 'creators'):
        payload[key] = provenance._clean_group(key, raw.get(key, []))
    links = raw.get('seriesLinks', [])
    _require(isinstance(links, list), '系列关联格式错误')
    for link in links:
        _require(isinstance(link, dict) and set(link) <= {'id', 'role', 'required'}
                 and isinstance(link.get('role', 'main'), str) and link.get('role', 'main') in catalog.SERIES_ROLES
                 and type(link.get('required', True)) is bool, '系列关联格式错误')
        _require(any(s['id'] == link.get('id') for s in lib['series']), '关联系列不存在')
    refs = payload.pop('refs', [])
    _require(isinstance(refs, list) and all(isinstance(r, dict) and set(r) == {'provider', 'kind', 'id'} for r in refs),
             '来源身份格式错误')
    if refs:
        provenance.validate({'v': 1, 'fields': {}, 'refs': {f'r{i}': r for i, r in enumerate(refs, 1)}})
        first = refs[0]
        payload['source'] = dict(name=first['provider'], type=first['kind'], id=first['id'], via='import',
                                 label=catalog.SOURCE_LABELS[first['provider']])
    work = normalize_work(payload)
    for ref in refs[1:]:
        provenance._bind(work['provenance'], ref['provider'], (ref['kind'], ref['id']))
    return work


def _operation(lib, op, row, rating_targets, *, normalize_work, related_series, merge_record_group, record_rating, now_iso):
    _require(isinstance(op, dict), '操作不是对象')
    action = op.get('op')
    _require(action in ('create_work', 'append_experience', 'set_rating'), '不支持此操作（禁止删除或覆盖）')
    row['op'] = action
    if action == 'create_work':
        _require(set(op) == {'op', 'work'}, '请在 work 中提供作品字段')
        work = _new_work(lib, op['work'], normalize_work)
        row.update(title=work['title'], category=work['category'], year=work['year'],
                   refs=op['work'].get('refs', []), seriesLinks=work['seriesLinks'])
        keys = provenance._identities(work)
        matches = [w for w in lib['works'] if keys and keys & provenance._identities(w)]
        if matches:
            if len(matches) != 1 or matches[0].get('category') != work['category'] or not keys <= provenance._identities(matches[0]):
                return 'conflict', '来源身份不一致或指向多个作品，请人工核对'
            row['targetWorkId'] = matches[0]['id']
            return 'matched', f"来源已绑定《{matches[0]['title']}》，不覆盖"
        names = {s.strip().casefold() for s in [work['title'], *work['aliases'], work['originalTitle']] if s.strip()}
        for other in lib['works']:
            if other.get('category') != work['category']:
                continue
            titles = [other['title'], other.get('originalTitle'), *(other.get('aliases') or [])]
            if any(isinstance(s, str) and s.strip().casefold() in names for s in titles):
                row['targetWorkId'] = other['id']
                return 'conflict', f"疑似重复《{other['title']}》，请人工核对；不自动合并或新建"
        provenance.ensure_unique(lib, work)
        lib['works'].append(work)
        related_series(lib, {}, work)
        row['targetWorkId'] = work['id']
        return 'created', '新建作品'

    wid = op.get('targetWorkId')
    _require(isinstance(wid, str) and wid, '缺少目标作品 ID')
    row['targetWorkId'] = wid
    targets = [w for w in lib['works'] if w['id'] == wid]
    _require(targets, '目标作品不存在，不创建替代作品')
    if len(targets) > 1:
        return 'conflict', '目标作品 ID 不唯一，请人工核对'
    work = targets[0]
    row['title'] = work['title']
    if action == 'set_rating':
        _require(set(op) == {'op', 'targetWorkId', 'score'} and type(op['score']) in (int, float), '评分字段无效')
        score = catalog.rating_score(op['score'], strict=True)
        row.update(previous=work['rating'], score=score)
        if wid in rating_targets and rating_targets[wid] != score:
            return 'conflict', '同包内同一作品有不同评分，请核对后单独提交'
        rating_targets[wid] = score
        if not record_rating(work, score, 'Muse 导入'):
            return 'duplicate', '评分相同，未追加历史'
        reason = '更新评分'
    else:
        _require(set(op) == {'op', 'targetWorkId', 'date', 'content', 'status'}
                 and isinstance(op['date'], str) and op['date'].strip() and isinstance(op['content'], str)
                 and op['status'] in catalog.STATUS_ORDER, '经历日期、状态或内容无效')
        entry = dict(date=catalog.record_date(op['date'], work['title']), status=op['status'], content=op['content'].strip())
        row.update(entry)
        group = dict(originalTitle='', year='', summary='', tags=[], rating=None, userFields={}, experiences=[entry])
        _, added = merge_record_group(work, group)
        if not added:
            return 'duplicate', '已有相同日期、状态和内容的经历'
        reason = '追加经历'
    work['updatedAt'] = now_iso()
    return 'updated', reason


def _plan_cover(lib, op, row, pending):
    if row['op'] != 'create_work' or row['state'] == 'failed' or 'coverUrl' not in op['work']:
        return
    url = op['work']['coverUrl']
    try:
        provenance.cover_link(url)
    except ValueError as exc:
        row.update(coverStatus='failed', coverReason=str(exc))
        return
    row['coverUrl'] = url
    wid = row.get('targetWorkId')
    if row['state'] not in ('created', 'matched'):
        row.update(coverStatus='skipped', coverReason='未确认唯一身份，不补封面')
        return
    targets = [w for w in lib['works'] if w['id'] == wid]
    if len(targets) != 1:
        row.update(coverStatus='skipped', coverReason='目标 ID 不唯一')
    elif targets[0].get('cover'):
        row.update(coverStatus='skipped', coverReason='已有封面，不覆盖')
    elif 'cover' in provenance.locked_fields(targets[0]):
        row.update(coverStatus='skipped', coverReason='封面字段已锁定')
    elif wid in pending:
        row.update(coverStatus='skipped', coverReason='同一作品已有封面请求，仅处理第一条')
    else:
        pending.add(wid)
        row.update(coverStatus='pending', coverReason='确认后下载并' + ('补齐已有作品的封面' if row['state'] == 'matched' else '绑定新作封面'))


def plan(lib, bundle, **catalog_functions):
    """只修改本次请求的私有档案副本。每项在目录变更前完成校验，调用方负责一次性提交。"""
    validate_bundle(bundle)
    rows = []
    rating_targets = {}
    pending = set()
    counts = dict(created=0, updated=0, skipped=0, failed=0)
    for i, op in enumerate(bundle['operations'], 1):
        row = dict(index=i, op='unknown')
        try:
            state, reason = _operation(lib, op, row, rating_targets, **catalog_functions)
        except provenance.Conflict as error:
            state, reason = 'conflict', str(error)
        except ValueError as error:
            state, reason = 'failed', str(error)
        row.update(state=state, reason=reason)
        _plan_cover(lib, op, row, pending)
        rows.append(row)
        counts[state if state in counts else 'skipped'] += 1
    return dict(items=rows, changed=bool(pending or counts['created'] or counts['updated']), **counts)
