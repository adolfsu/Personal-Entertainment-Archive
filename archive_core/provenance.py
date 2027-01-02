"""作品资料归属、强身份与限时差异预览。只处理候选和对象，不读写档案。"""
import hashlib
import json
import ipaddress
import re
import secrets
import threading
import time
from collections import Counter, OrderedDict
from copy import deepcopy
from datetime import datetime, timezone
from urllib.parse import unquote, urlsplit


FIELDS = ("title", "originalTitle", "year", "summary", "cover", "ratingRef",
          "tags", "aliases", "creators", "infobox")
KINDS = {"bangumi": ("subject",), "douban": ("book", "movie"), "douban_game": ("game",),
         "tmdb": ("movie", "tv", "season"), "cinemeta": ("title", "movie", "series"), "steam": ("game",),
         "weread": ("book",), "bilibili": ("season",), "anilist": ("anime",), "youshu": ("book",),
         "qidian": ("book",), "fanqie": ("book",), "ciweimao": ("book",), "hongguo": ("series",)}
PROVIDERS = set(KINDS) | {"manual", "link", "web"}
VIA = {"manual", "api", "page", "bookmark", "import"}
ORIGINS = {"IMDb", "TMDB", "豆瓣", "豆瓣游戏", "Bangumi", "优书网", "AniList", "微信读书", "B站"}
_PREVIEWS = OrderedDict()
_PREVIEW_LOCK = threading.Lock()


class Conflict(ValueError):
    """未确认的绑定、过期或其他窗口已更改的预览。"""


class StalePreview(Conflict):
    def __init__(self, candidate):
        super().__init__("预览已过期或档案已更新，请重新预览")
        self.candidate = candidate


def public_address(value):
    ip = ipaddress.ip_address(value)
    if ip.version == 6:
        if ip.ipv4_mapped:
            return public_address(ip.ipv4_mapped)
        if (ip.sixtofour or ip.teredo or ip.is_site_local or ip.scope_id or
                ip in ipaddress.ip_network('64:ff9b::/96') or ip in ipaddress.ip_network('64:ff9b:1::/48')):
            return False
    return ip.is_global and not (ip.is_reserved or ip.is_multicast or ip.is_unspecified or ip.is_loopback or ip.is_link_local)


def cover_link(url):
    """无网络的公开直链检查；实际请求还需逐跳解析并固定公网地址。"""
    if not isinstance(url, str) or not url or len(url) > 2048 or re.search(r'[\s\x00-\x1f\x7f\\]', url):
        raise ValueError('封面链接格式无效或过长')
    try:
        parts = urlsplit(url)
        host = parts.hostname or ''
        port = parts.port
    except ValueError:
        raise ValueError('封面链接格式无效') from None
    authority = f'[{host}]' if ':' in host else host
    if port is not None:
        authority += f':{port}'
    if (parts.scheme not in ('http', 'https') or not host or parts.username is not None or '#' in url
            or parts.netloc.lower() != authority or len(host) > 253
            or port not in (None, 443 if parts.scheme == 'https' else 80) or not url.isascii() or '%' in host
            or re.search(r'(?i)(?:token|signature|api[_-]?key|credential|authorization|password|[?&](?:key|sig|auth))=',
                         unquote(url))):
        raise ValueError('只接受公开 HTTP(S) 默认端口直链，禁止凭据、签名或片段')
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        labels = host.lower().split('.')
        if (len(labels) < 2 or labels[-1] in ('localhost', 'local', 'internal', 'lan', 'home', 'arpa')
                or not re.fullmatch(r'[a-z][a-z0-9-]*', labels[-1])
                or not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label) for label in labels)):
            raise ValueError('封面地址不是公开域名')
    else:
        if not public_address(address):
            raise ValueError('禁止本机、内网及非公网封面地址')
    return parts


def record_cover(item, url):
    """将 URL 与当前本地文件绑定；不扩展严格的 provenance v1 字段。"""
    source = dict(_source(item))
    source.pop('coverUrl', None)
    source.pop('coverFile', None)
    if url and item.get('cover'):
        try:
            cover_link(url)
        except ValueError:
            pass
        else:
            source.update(coverUrl=url, coverFile=item['cover'].lstrip('/'))
    item['source'] = source


def cover_origin(item):
    source = _source(item)
    cover = (item.get('cover') or '').lstrip('/')
    if source.get('coverFile', cover) != cover:
        return None
    url = source.get('coverUrl') or (cover if cover.startswith(('http://', 'https://')) else None)
    try:
        cover_link(url)
    except ValueError:
        return None
    return url


def _source(work):
    src = (work or {}).get("source")
    return src if isinstance(src, dict) else {}


def _ident(provider, kind, ident):
    if provider not in KINDS or kind not in KINDS[provider]:
        return None
    if provider == "tmdb" and kind == "season":
        valid = re.fullmatch(r"[1-9][0-9]{0,11}:(?:0|[1-9][0-9]{0,5})", ident)
    elif provider == "cinemeta":
        valid = re.fullmatch(r"tt[0-9]{5,12}", ident)
    elif provider == "weread":
        valid = re.fullmatch(r"[A-Za-z0-9_-]{1,64}", ident)
    else:
        valid = re.fullmatch(r"[1-9][0-9]{0,24}", ident)
    return (kind, ident) if valid else None


def _source_id(src, category):
    provider = src.get("name")
    if not isinstance(provider, str) or provider not in KINDS:
        return None
    kind = src.get("type") or src.get("kind")
    ident = str(src.get("id") or "").strip()
    if provider == "douban":
        try:
            host = urlsplit(str(src.get("url") or "")).hostname
        except ValueError:
            return None
        kind = {"book.douban.com": "book", "movie.douban.com": "movie"}.get(host, kind)
        if not kind:
            kind = "book" if category in ("book", "novel", "manga") else "movie"
    elif provider == "tmdb":
        if not kind or not ident:
            match = re.match(r"https://(?:www\.)?themoviedb\.org/(movie|tv)/([0-9]+)(?:[/?#-]|$)",
                             str(src.get("url") or ""))
            if not match:
                return None
            kind, ident = match.groups()
        ident = ident.lstrip("0")
    elif len(KINDS[provider]) == 1 or not kind:
        kind = KINDS[provider][0]
    return _ident(provider, kind, ident)


def _require(condition):
    if not condition:
        raise ValueError("字段来源格式不正确或引用无效")


def validate(data):
    """v1 严格校验。未来版本是只读扩展，原样保留但不展示或生成绑定。"""
    _require(isinstance(data, dict) and type(data.get("v")) is int and data["v"] >= 1)
    if data["v"] != 1:
        return
    refs, fields = data.get("refs"), data.get("fields")
    if "primary" in data:
        _require(isinstance(data["primary"], str) and re.fullmatch(r"[0-9a-f]{32}", data["primary"]))
    _require(set(data) <= {"v", "refs", "fields", "primary"} and isinstance(refs, dict) and len(refs) <= 16
             and isinstance(fields, dict) and len(fields) <= 64)
    active = set()
    for key, ref in refs.items():
        _require(isinstance(key, str) and re.fullmatch(r"r[1-9][0-9]?", key) and isinstance(ref, dict)
                 and set(ref) <= {"provider", "kind", "id", "active"}
                 and type(ref.get("active", True)) is bool
                 and all(isinstance(ref.get(k), str) for k in ("provider", "kind", "id"))
                 and _ident(ref["provider"], ref["kind"], ref["id"]))
        if ref.get("active", True):
            _require(ref["provider"] not in active)
            active.add(ref["provider"])
    for key, mark in fields.items():
        _require(key in FIELDS and isinstance(mark, dict)
                 and set(mark) <= {"via", "ref", "provider", "origin", "locked", "at", "digest", "mixed"}
                 and isinstance(mark.get("via"), str) and mark["via"] in VIA
                 and type(mark.get("locked", False)) is bool and type(mark.get("mixed", False)) is bool)
        if "ref" in mark:
            _require(isinstance(mark["ref"], str) and mark["ref"] in refs and "provider" not in mark)
        if "provider" in mark:
            _require(isinstance(mark["provider"], str) and mark["provider"] in PROVIDERS)
        if "origin" in mark:
            _require(isinstance(mark["origin"], str) and mark["origin"] in ORIGINS and key == "ratingRef")
        if "digest" in mark:
            _require(isinstance(mark["digest"], str) and re.fullmatch(r"[0-9a-f]{32}", mark["digest"]))
        if "at" in mark:
            _require(isinstance(mark["at"], str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", mark["at"]))


def _primary(work):
    src = _source(work)
    identity = _source_id(src, work.get("category"))
    return _digest({"source": [_provider(src), identity]}, "source")


def _stale(work, data):
    return bool(data and data.get("primary") and data["primary"] != _primary(work))


def _known(work):
    data = (work or {}).get("provenance")
    if data is not None:
        try:
            validate(data)
        except ValueError:
            return None
        if data["v"] == 1:
            return data
    return None


def _value(item, key):
    value = item.get(key)
    if key == "year" and type(value) is int:
        value = str(value)
    if isinstance(value, str):
        value = value.strip()
        if key == "cover" and value.startswith("/covers/"):
            value = value[1:]
    if key == "ratingRef" and value not in (None, ""):
        try:
            value = float(value)
        except (TypeError, ValueError, OverflowError):
            pass
        return [value, item.get("ratingMeta") or {}]
    return None if value in ("", [], None) else value


def _digest(item, key):
    encoded = json.dumps(_value(item, key), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:32]


def display(work):
    """不把旧程序编辑前的归属误标到新值上，也不改动主档案。"""
    data = _known(work)
    if data is None:
        return None, "字段来源无法识别，已保留原始记录" if "provenance" in work else ""
    if _stale(work, data):
        return None, "条目来源已变更，原字段归属待确认"
    marks = {key: mark for key, mark in data["fields"].items()
             if not mark.get("digest") or mark["digest"] == _digest(work, key)}
    warning = "部分字段已变更，来源待确认" if len(marks) != len(data["fields"]) else ""
    return {**data, "fields": marks}, warning


def locked_fields(work):
    data, _ = display(work)
    return {key for key, mark in (data or {}).get("fields", {}).items() if mark.get("locked")}


def active_identity(work, provider):
    data = _known(work)
    if data and not _stale(work, data):
        for ref in data["refs"].values():
            if ref["provider"] == provider and ref.get("active", True):
                return ref["kind"], ref["id"]
        if any(ref["provider"] == provider for ref in data["refs"].values()):
            return None
    src = _source(work)
    if src.get("name") == provider:
        return _source_id(src, work.get("category"))
    return None


def _identities(work):
    data = _known(work)
    providers = {ref["provider"] for ref in data["refs"].values()} if data else set()
    provider = _source(work).get("name")
    if isinstance(provider, str) and provider in KINDS:
        providers.add(provider)
    return {(name, *ident) for name in providers if (ident := active_identity(work, name))}


def ensure_unique(lib, work, previous=None):
    """仅复核本次新增的可靠身份。旧重复档案仍可手动编辑或撤销，不按标题猜测。"""
    added = _identities(work) - _identities(previous or {})
    if not added:
        return
    for other in lib["works"]:
        if other.get("id") != work.get("id") and added.intersection(_identities(other)):
            raise Conflict("该资料条目已绑定其他作品，请先核对作品来源")


def _bind(data, provider, identity):
    if not identity:
        return None
    kind, ident = identity
    refs = data["refs"]
    matching = None
    for token, ref in refs.items():
        if ref["provider"] == provider:
            if (ref["kind"], ref["id"]) == identity:
                matching = token
            else:
                ref["active"] = False
    if matching:
        refs[matching].pop("active", None)
        return matching
    if len(refs) >= 16:
        raise ValueError("此作品来源引用已达到 16 项，请先核对旧绑定")
    token = next(f"r{i}" for i in range(1, 17) if f"r{i}" not in refs)
    refs[token] = {"provider": provider, "kind": kind, "id": ident}
    return token


def _provider(src):
    name = src.get("name")
    return name if isinstance(name, str) and name in PROVIDERS else "manual"


def _method(provider, via):
    if provider == "manual":
        return "manual"
    if provider == "douban_game":
        return "import"
    if provider == "youshu":
        return "bookmark"
    if isinstance(via, str) and via in VIA:
        return via
    return "page" if provider in ("douban", "link", "web", "fanqie", "qidian", "ciweimao") else "api"


def _changed(before, after):
    return [key for key in FIELDS if _value(before, key) != _value(after, key)]


def adopt(work, merged, draft, via=None, *, locks=(), bind=False):
    """按实际落地差异记录归属。旧值未动不补标，手改或显式清空的字段加保护。"""
    work = work or {}
    result = dict(merged)
    if "provenance" in work and not _known(work):
        result["provenance"] = work["provenance"]
        return result
    src = _source(draft)
    provider = _provider(src)
    via = _method(provider, via or src.get("via"))
    prior, _ = display(work)
    data = deepcopy(prior or {"v": 1, "refs": {}, "fields": {}})
    changed = _changed(work, result)
    identity = _source_id(src, result.get("category"))
    if identity and (changed or bind or provider == "tmdb"):
        ref = _bind(data, provider, identity)
    else:
        ref = None
    if not changed and not locks and not ref:
        return result
    for key in FIELDS:
        if key not in changed:
            if key not in locks:
                continue
            if key in data["fields"]:
                data["fields"][key]["locked"] = True
                continue
        value = _value(result, key)
        if key == "ratingRef" and value is None:
            data["fields"].pop(key, None)
            continue
        adopted = value == _value(draft, key)
        if key == "cover":
            adopted = bool(value and (draft.get("coverUrl") or draft.get("cover")))
        mixed = key == "infobox" and not adopted and bool(draft.get(key))
        manual = via == "manual" or not (adopted or mixed)
        mark = {"via": "manual" if manual else via, "digest": _digest(result, key),
                "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        if manual or key in locks:
            mark["locked"] = True
        if not manual:
            if ref:
                mark["ref"] = ref
            else:
                mark["provider"] = provider
            if mixed:
                mark["mixed"] = True
            if key == "ratingRef":
                meta = result.get("ratingMeta")
                origin = meta.get("source") if isinstance(meta, dict) else None
                if isinstance(origin, str) and origin in ORIGINS:
                    mark["origin"] = origin
        data["fields"][key] = mark
    if data["fields"] or data["refs"] or "provenance" in work:
        data["primary"] = _primary(result)
        result["provenance"] = data
    else:
        result.pop("provenance", None)
    return result


def record_edit(work, result, payload):
    """普通表单含未改动字段，不能仅因收到键就改归属。"""
    locks = payload.get("lockFields", [])
    if not isinstance(locks, list) or any(key not in FIELDS for key in locks):
        raise ValueError("保护字段无效")
    original = payload.get("originalDraft")
    if work:
        if (isinstance(original, dict) and _source(original).get("name") == "youshu"
                and work.get("category") == "novel"):
            return adopt(work, result, original, via="bookmark", locks=locks)
        return adopt(work, result, {}, locks=locks)
    src = _source(result)
    if src.get("name") == "manual" and src.get("label") == "导入":
        return result
    draft = dict(original) if isinstance(original, dict) else dict(payload)
    draft["source"] = src
    if isinstance(original, dict):
        if (payload.get("cover") or payload.get("coverUrl")) != (draft.get("cover") or draft.get("coverUrl")):
            draft.pop("cover", None)
            draft.pop("coverUrl", None)
    return adopt({}, result, draft, locks=locks, bind=True)


def _clean_group(key, values):
    if not isinstance(values, list) or len(values) > 200:
        raise ValueError("候选资料列表格式不正确")
    cleaned = []
    for value in values:
        if key in ("tags", "aliases"):
            if not isinstance(value, str):
                raise ValueError("标签和别名必须为文本")
            if value.strip():
                cleaned.append(value.strip())
            continue
        if not isinstance(value, dict):
            raise ValueError("候选资料项格式不正确")
        field, detail = ("name", "role") if key == "creators" else ("key", "value")
        label, text = value.get(field), value.get(detail, "")
        if not isinstance(label, str) or not isinstance(text, (str, int, float)) or isinstance(text, bool):
            raise ValueError("候选资料键值无效")
        if label.strip() and (key == "creators" or text != ""):
            if key == "creators" and not isinstance(text, str):
                raise ValueError("创作者角色必须为文本")
            cleaned.append({field: label.strip(), detail: text})
    return cleaned


def _metadata(value):
    if not isinstance(value, dict):
        return {}
    result = {}
    if isinstance(value.get("source"), str) and value["source"] in ORIGINS:
        result["source"] = value["source"]
    for key in ("total", "votes", "rank"):
        if re.fullmatch(r"[0-9]{1,15}", str(value.get(key))):
            result[key] = int(value[key])
    return result


def _candidate(work, draft):
    if not isinstance(draft, dict) or not draft or not isinstance(draft.get("source", {}), dict):
        raise ValueError("没有有效候选资料")
    if len(json.dumps(draft, ensure_ascii=False, allow_nan=False)) > 120000:
        raise ValueError("候选资料过长")
    src = _source(draft)
    provider = _provider(src)
    if provider == "tmdb":
        raise ValueError("请通过 TMDB 专用预览确认来源和绑定")
    source = {"name": provider, "via": _method(provider, src.get("via"))}
    identity = _source_id(src, work.get("category"))
    if identity:
        source["type"], source["id"] = identity
    incoming = {"source": source}
    for key in FIELDS:
        value = draft.get(key)
        if key == "cover":
            value = draft.get("coverUrl") or value
        if value in (None, "", []):
            continue
        if key == "ratingRef":
            try:
                if isinstance(value, bool) or not 0 <= float(value) <= 10:
                    continue
            except (ValueError, TypeError, OverflowError):
                continue
            incoming[key] = float(value)
            incoming["ratingMeta"] = _metadata(draft.get("ratingMeta"))
        elif key in ("tags", "aliases", "creators", "infobox"):
            group = _clean_group(key, value)
            if group:
                incoming[key] = group
        else:
            if key == "year" and type(value) is int:
                value = str(value)
            if not isinstance(value, str):
                raise ValueError("候选资料必须是文本")
            if value.strip():
                incoming[key] = value.strip()
    if "cover" in incoming:
        incoming["coverProxy"] = bool(draft.get("coverProxy"))
        if isinstance(draft.get("coverReferer"), str):
            incoming["coverReferer"] = draft["coverReferer"]
    return incoming


def _merge_info(old, incoming):
    current = [dict(entry) for entry in old or []]
    names = [str(entry.get("key", "")).strip() for entry in current]
    counts = Counter(names)
    inputs = Counter(entry["key"] for entry in incoming)
    duplicates = False
    for entry in incoming:
        key = entry["key"]
        if inputs[key] != 1 or counts[key] > 1:
            duplicates = True
        elif key in counts:
            current[names.index(key)]["value"] = entry["value"]
        else:
            current.append(dict(entry))
    return current, duplicates


def _label(data, mark):
    if not mark:
        return "未记录"
    if mark.get("via") == "manual":
        return "手动"
    if mark.get("mixed"):
        return "混合来源"
    provider = data["refs"].get(mark.get("ref"), {}).get("provider") or mark.get("provider")
    return mark.get("origin") or _labels().get(provider, "未记录")


def _labels():
    # 延迟取现有来源表，避免在目录模块初始化时形成循环依赖。
    from .catalog import SOURCE_LABELS
    return SOURCE_LABELS


def _differences(work, draft):
    data, warning = display(work)
    if data is None and warning and _known(work) is None:
        raise ValueError("此作品来源标注暂不可编辑，原数据未修改")
    fields, warnings = [], [warning] if warning else []
    for key in FIELDS:
        if key not in draft:
            continue
        value = draft[key]
        if key == "infobox":
            value, repeated = _merge_info(work.get(key), value)
            if repeated:
                warnings.append("重名资料项已保留原值，请手动核对")
        elif key == "creators":
            # 只比较候选支持的姓名和角色，不清除同一人员已有的本地扩展属性。
            originals = {(item.get("name"), item.get("role", "")): item for item in work.get(key) or []}
            value = [dict(originals.get((item["name"], item.get("role", "")), item)) for item in value]
        if _value(work, key) == _value({**draft, key: value}, key):
            continue
        mark = (data or {}).get("fields", {}).get(key, {})
        locked = bool(mark.get("locked"))
        provider = draft["source"]["name"]
        row = {"key": key, "current": work.get(key), "incoming": value,
               "currentSource": _label(data, mark), "incomingSource": _labels().get(provider, provider),
               "selected": not locked and _value(work, key) is None, "locked": locked}
        if key == "ratingRef":
            row["currentMeta"] = _metadata(work.get("ratingMeta"))
            row["incomingMeta"] = draft["ratingMeta"]
            row["incomingSource"] = draft["ratingMeta"].get("source") or row["incomingSource"]
        fields.append(row)
    return fields, warnings


def preview(work, draft, revision):
    """只在内存保留必要候选，预览不下载图片、不写档案。"""
    candidate = _candidate(work, draft)
    fields, warnings = _differences(work, candidate)
    token = remember_preview(work["id"], revision, candidate)
    return {"ok": True, "previewId": token, "baseRevision": revision, "fields": fields, "warnings": warnings}


def remember_preview(owner, revision, candidate):
    token = secrets.token_urlsafe(18)
    with _PREVIEW_LOCK:
        now = time.monotonic()
        while _PREVIEWS and (len(_PREVIEWS) >= 64 or next(iter(_PREVIEWS.values()))[0] <= now):
            _PREVIEWS.popitem(last=False)
        _PREVIEWS[token] = (now + 600, owner, revision, deepcopy(candidate))
    return token


def checked_preview(owner, body, revision, *, consume=False):
    token = body.get("previewId")
    with _PREVIEW_LOCK:
        saved = _PREVIEWS.get(token) if isinstance(token, str) else None
        if (not saved or saved[0] <= time.monotonic() or saved[1] != owner or
                not revision or saved[2] != revision or body.get("baseRevision") != revision):
            raise StalePreview(saved[3] if saved and saved[1] == owner else None)
        if consume:
            del _PREVIEWS[token]
        return saved[3]


def apply_preview(work, body, revision, save_cover):
    """提交时重新计算允许切换的差异；调用者在锁外执行，提交前在锁内再次核对版本。"""
    draft = checked_preview(work.get("id"), body, revision)
    fields, warnings = _differences(work, draft)
    keys = {row["key"] for row in fields}
    selected = body.get("fields")
    if not isinstance(selected, list) or any(not isinstance(key, str) or key not in keys for key in selected):
        raise ValueError("请仅选择本次预览中的字段")
    merged = dict(work)
    for row in fields:
        key = row["key"]
        if key not in selected:
            continue
        value = row["incoming"]
        if key == "cover":
            try:
                value = save_cover(value, referer=draft.get("coverReferer"), proxy=draft.get("coverProxy", False))
            except (OSError, ValueError):
                value = None
            if not value:
                warnings.append("新封面不可用，已保留原封面和来源")
                continue
        if key == "ratingRef":
            merged["ratingMeta"] = dict(draft["ratingMeta"])
        merged[key] = deepcopy(value)
    changed = _changed(work, merged)
    if "cover" in changed:
        record_cover(merged, draft.get("cover"))
    if changed:
        merged = adopt(work, merged, draft)
        merged["updatedAt"] = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    return merged, {"changed": bool(changed), "changedFields": changed, "warnings": warnings,
                    "bindingsChanged": _identities(merged) != _identities(work)}
