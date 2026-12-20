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
    return dict(id=view['id'], category=view.get('category', ''), title=_text(view.get('title')),
                originalTitle=_text(view.get('originalTitle')), aliases=[_text(a) for a in view.get('aliases', [])],
                year=str(view.get('year') or ''), summary=_text(view.get('summary')), tags=[_text(t) for t in view.get('tags', [])],
                creators=[dict(name=_text(c.get('name')), role=_text(c.get('role'))) for c in view.get('creators', [])],
                seriesLinks=[dict(id=l['id'], role=_text(l.get('role')) or 'main', required=bool(l.get('required', True)))
                             for l in view['seriesLinks']], status=view['status'], rating=view.get('rating'),
                currentExperienceId=view['currentExperienceId'], lastExperienceAt=view['lastExperienceAt'],
                refs=[dict(provider=p, kind=k, id=i) for p, k, i in sorted(provenance._identities(item))],
                experiences=_index(view))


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
            _require(isinstance(row, dict) and set(row) == fields)
            for key, value in row.items():
                if key == 'rating':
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
