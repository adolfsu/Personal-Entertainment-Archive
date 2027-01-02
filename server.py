#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
娱乐档案 · 本地服务端
核心服务使用 Python 标准库，封面包按需加载 Pillow。默认端口 8777。
服务入口：配置和依赖装配、素材管理、资料导入及 HTTP 业务处理。
"""
import base64
import concurrent.futures
import difflib
import functools
import hashlib
import http.client
import ssl
import html as _html
import io
import csv
import json
import logging
import logging.handlers
import mimetypes
import os
import re
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import unicodedata
import uuid
import webbrowser
import zipfile
import zlib
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, unquote, urljoin, urlparse
from urllib.request import Request, build_opener, ProxyHandler

import update_release
from archive_core.http_api import ArchiveRequestHandler, ImageFailure
from archive_core.exchange_reports import IMAGE_ERRORS
from archive_core import cover_pack, exchange_reports, exchange_sync
from archive_core import assistant_exchange, backup, catalog, douban_game, provenance, source_health, sources, storage, tmdb_api
from archive_core.sources import (
    _norm_title, _query_year, _valid_year, _bangumi_rank, _cinemeta_year, _cinemeta_list, _cinemeta_rank,
    clean_weread_title, _bilibili_year, _unescape_js, _fanqie_decode_image_url, _fanqie_cover_candidates,
    _hg_draft,
    CINEMETA_BASE, CINEMETA_ID_RE, CINEMETA_IMAGE_BASE, CREATOR_KEYS, DOUBAN_POSTER_MIN_WIDTH, HG_HEADERS,
    WEREAD_COVER_MIN_WIDTH, _TITLE_STRIP_RE,
)
from archive_core.catalog import (
    parse_date_loose, record_date, status_from_label, rating_score, optional_score, record_tags,
    record_group, add_record_entry, parse_records, apply_source_rating, bookmark_rating_meta,
    merge_infobox, merge_work_details, experience_order, effective_experience, experience_status,
    effective_status, cover_url, series_member_index,
    CATEGORIES, CATEGORY_ALIASES, CSV_HEAD_ALIASES, SERIES_KINDS, SERIES_ROLES, SERIES_STATUS_LABELS,
    SOURCE_LABELS, STATUS_ALIASES, STATUS_LABELS, STATUS_ORDER,
)
from archive_core.backup import trim_snapshots
from archive_core.storage import LibraryCorrupt, file_revision

# 保留 server 的公开入口，读写和备份路径仍通过本模块的名称调用。
from archive_core.schema import (
    LIB_VERSION, default_settings, default_library, positive_integer, library_version,
    check_settings, check_item_id, check_series_links, check_score, check_library_item,
    check_library, fill_item_defaults, fill_library_defaults,
)

BASE_DIR = os.path.abspath(os.environ.get("GRDAG_BASE_DIR") or os.path.dirname(os.path.abspath(__file__)))
VERSION_FILE = os.path.join(BASE_DIR, "VERSION")
VERSION_UNKNOWN = "未标注"
_VERSION_CACHE = {"mtime": None, "value": ""}


def read_version():
    """版本号唯一来源：项目根目录的 VERSION 文件。

    只接受「数字.数字」或「数字.数字.数字」的写法（允许前导 v）；文件缺失、读不出、
    内容不合规都返回空字符串，由调用方决定怎么展示。按 mtime 缓存，文件被覆盖后
    重新读取，避免每个请求都读盘。
    """
    try:
        stat = os.stat(VERSION_FILE)
    except OSError:
        return ""
    if _VERSION_CACHE["mtime"] == stat.st_mtime_ns:
        return _VERSION_CACHE["value"]
    value = ""
    try:
        # utf-8-sig 兼容记事本「UTF-8 带 BOM」另存的 VERSION：BOM 会被自动丢掉，
        # 否则首字符是 \ufeff，正则匹配失败会被误判成「未标注」。
        with open(VERSION_FILE, "r", encoding="utf-8-sig") as f:
            raw = f.read().strip()
        first = raw.splitlines()[0].strip() if raw else ""
        candidate = re.sub(r"^[vV]\s*", "", first)
        if re.fullmatch(r"\d+\.\d+(?:\.\d+)?", candidate):
            value = candidate
    except Exception:
        value = ""
    _VERSION_CACHE.update({"mtime": stat.st_mtime_ns, "value": value})
    return value


# 启动时读一次：界面显示的是「本次运行加载的版本」，而不是磁盘上可能刚被同步覆盖的版本。
VERSION = read_version() or VERSION_UNKNOWN
# 写进 HTTP Server 头和 User-Agent 的版本标识只能是 ASCII；VERSION 缺失时用 unversioned。
VERSION_ASCII = read_version() or "unversioned"
WEB_DIR = os.path.join(BASE_DIR, "web")
DATA_DIR = os.path.join(BASE_DIR, "data")
COVER_DIR = os.path.join(DATA_DIR, "covers")
AUDIO_DIR = os.path.join(DATA_DIR, "audio")
AUDIO_LIMIT = 30 * 1024 * 1024
ZIP_CHUNK_SIZE = 1024 * 1024
IMPORT_ZIP_LIMIT = 256 * 1024 * 1024
BACKGROUND_IMAGE_LIMIT = 20 * 1024 * 1024
EXTERNAL_RESPONSE_LIMIT = 16 * 1024 * 1024
BACKUP_DIR = os.path.join(BASE_DIR, "backups")
DAILY_BACKUP_DIR = os.path.join(BACKUP_DIR, "daily")          # 每日自动备份，只保留最近 15 天
PRE_RESTORE_DIR = os.path.join(BACKUP_DIR, "pre-restore")     # 恢复/撤销前的安全快照，不参与自动清理
UNDO_USED_DIR = os.path.join(BACKUP_DIR, "undo-used")         # 已被「撤销」消费掉的写前快照
UNDO_BOUNDARY = os.path.join(BACKUP_DIR, ".undo-boundary")
WRITE_SNAPSHOT = re.compile(r"library_\d{8}_\d{6}(?:_\d{6})?\.json")
DAILY_SNAPSHOT = re.compile(r"library_\d{4}-\d{2}-\d{2}\.json")
SAFETY_SNAPSHOT = re.compile(r"(?:恢复|撤销)前_\d{8}_\d{6}(?:_\d{6})?\.json")
LOG_DIR = os.path.join(BASE_DIR, "logs")
SIBLING_BACKUP_DIR = os.path.join(os.path.dirname(BASE_DIR), "娱乐档案_备份")
LIB_PATH = os.path.join(DATA_DIR, "library.json")
IMAGE_CACHE_DIR = os.path.join(DATA_DIR, "image_cache")
MEDIA_STAGING_DIR = os.path.join(DATA_DIR, "素材暂存区")
MEDIA_LAYOUT_PATH = os.path.join(DATA_DIR, "media-layout")
MEDIA_GRACE_SECONDS = 24 * 60 * 60
DAILY_KEEP = 15
PORT = int(os.environ.get("GRDAG_PORT", "8777"))

# ---------------------------------------------------------------- 日志
LOG = logging.getLogger("grdag")
_SECRET_PATTERNS = (
    (re.compile(r"(?i)(?:authorization|cookie|deepseek[_-]?key|api[_-]?key|token|password|secret|应用密码|令牌)"
                r"[\"']?\s*[=:：]\s*[^\r\n]*"), "***"),
    (re.compile(r"(?i)\b(?:basic|bearer)\s+\S+|sk-[A-Za-z0-9_\-]{8,}|eyJ[\w-]+\.[\w.-]+"), "***"),
    (re.compile(r"(?i)\b(?:https?|file)://\S+|(?:[a-z]:[\\/]|\\\\|(?<!\w)/)[^\r\n]*"), "***"),
)


def redact(text):
    """日志脱敏：密钥、令牌、Authorization 一律不进日志。"""
    s = str(text if text is not None else "")
    for pattern, repl in _SECRET_PATTERNS:
        s = pattern.sub(repl, s)
    return s


def log_event(module, operation, result="ok", detail="", level=logging.INFO, exc=None):
    """仅记录栈帧位置，避免 logging 追加未脱敏的异常原文、完整路径和源码。"""
    try:
        msg = f"{module} | {operation} | {result}"
        if detail:
            msg += " | " + redact(detail)
        if exc:
            error = sys.exc_info()[1]
            if error is not None:
                frames = traceback.extract_tb(error.__traceback__)
                stack = " -> ".join(f"{os.path.basename(f.filename)}:{f.lineno} {f.name}" for f in frames)
                msg += f" | {type(error).__name__}: {redact(error)} | {stack}"
        LOG.log(level, msg)
    except Exception:
        pass


def setup_logging():
    """本地滚动日志：logs/app.log，2 MB × 3 份。失败时静默降级，不启动也照常跑。"""
    try:
        if LOG.handlers:
            return
        os.makedirs(LOG_DIR, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            os.path.join(LOG_DIR, "app.log"), maxBytes=2 * 1024 * 1024,
            backupCount=3, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        LOG.addHandler(handler)
        LOG.setLevel(logging.INFO)
        LOG.propagate = False
        logging.raiseExceptions = False
    except Exception:
        pass


setup_logging()


UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
UA_BGM = f"GRDAG/{VERSION_ASCII} (https://bgm.tv/)"

_lock = threading.Lock()
_media_lock = threading.RLock()


# ---------------------------------------------------------------- 作品与系列入口
def record_rating(item, score, reason):
    return catalog.record_rating(item, score, reason, now_iso=now_iso)


def make_experience(date, status, content, *, series=False, images=None):
    return catalog.make_experience(date, status, content, series=series, images=images, new_id=new_id,
        now_iso=now_iso)


def add_experience(item, body, *, series):
    return catalog.add_experience(item, body, series=series, experience_image_urls=experience_image_urls,
        make_experience=make_experience)


def merge_record_group(work, group):
    return catalog.merge_record_group(work, group, make_experience=make_experience,
        record_rating=record_rating)


def import_records(lib, groups):
    return catalog.import_records(lib, groups, merge_record_group=merge_record_group,
        normalize_work=normalize_work, now_iso=now_iso, save_library=save_library)


def plan_assistant(lib, bundle):
    return assistant_exchange.plan(lib, bundle, normalize_work=normalize_work, related_series=related_series,
                                   merge_record_group=merge_record_group, record_rating=record_rating, now_iso=now_iso)


def normalize_series_links(links, valid_ids=None):
    return catalog.normalize_series_links(links, valid_ids, check_series_links=check_series_links)


def normalize_details(item, payload):
    return catalog.normalize_details(item, payload, apply_bgm=apply_bgm,
        apply_immersive_background=apply_immersive_background, fill_item_defaults=fill_item_defaults,
        now_iso=now_iso, save_cover=save_cover)


def normalize_work(payload, existing=None):
    return catalog.normalize_work(payload, existing, new_id=new_id, normalize_details=normalize_details,
        normalize_series_links=normalize_series_links)


def normalize_series(payload, existing=None):
    return catalog.normalize_series(payload, existing, new_id=new_id, normalize_details=normalize_details)


def experience_records(item):
    return catalog.experience_records(item)


def work_view(work):
    return catalog.work_view(work, experience_records=experience_records)


def update_member_order(series, *, added=(), removed=()):
    return catalog.update_member_order(series, added=added, removed=removed, now_iso=now_iso)


def related_series(lib, before, after):
    return catalog.related_series(lib, before, after, update_member_order=update_member_order)


def series_views(lib, series):
    return catalog.series_views(lib, series, series_view=series_view)


def series_view(s, lib, linked_members=None):
    return catalog.series_view(s, lib, linked_members, experience_records=experience_records)


# ---------------------------------------------------------------- 基础工具
def now_iso():
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def new_id(prefix):
    return prefix + uuid.uuid4().hex[:10]


def ensure_dirs():
    for d in (DATA_DIR, COVER_DIR, AUDIO_DIR, IMAGE_CACHE_DIR, BACKUP_DIR, DAILY_BACKUP_DIR,
              PRE_RESTORE_DIR, UNDO_USED_DIR, WEB_DIR, LOG_DIR):
        os.makedirs(d, exist_ok=True)


# ---------------------------------------------------------------- 存储入口
def atomic_output(path):
    return storage.atomic_output(path, log_event=log_event)


def atomic_write_bytes(path, data):
    return storage.atomic_write_bytes(path, data, atomic_output=atomic_output)


def library_revision():
    return storage.library_revision(path=LIB_PATH, file_revision=file_revision)


def read_library_file(path):
    return storage.read_library_file(path, check_library=check_library)


def load_library():
    return storage.load_library(path=LIB_PATH, default_library=default_library,
        fill_library_defaults=fill_library_defaults, log_event=log_event,
        read_library_file=read_library_file, write_library=write_library)


def library_health():
    return storage.library_health(path=LIB_PATH, corrupt_library_info=corrupt_library_info,
        read_library_file=read_library_file)


def corrupt_library_info(error):
    return storage.corrupt_library_info(error, path=LIB_PATH, datetime=datetime)


def write_library(lib, *, media_keys=None):
    return storage.write_library(lib, media_keys=media_keys, path=LIB_PATH,
        atomic_write_bytes=atomic_write_bytes, ensure_dirs=ensure_dirs,
        organize_saved_media=organize_saved_media)


def save_library(lib, snapshot=True, *, media_keys=None, staged_media=None):
    return storage.save_library(lib, snapshot, media_keys=media_keys, staged_media=staged_media,
        ensure_daily_backup=ensure_daily_backup, ensure_dirs=ensure_dirs,
        library_revision=library_revision, log_event=log_event, pending_snapshot=pending_snapshot,
        write_library=write_library)


def strip_html(s):
    if not s:
        return ""
    s = re.sub(r"<br\s*/?>", "\n", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = _html.unescape(s)
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def to_text(v):
    if isinstance(v, list):
        return "、".join(to_text(x) for x in v)
    if isinstance(v, dict):
        return "、".join(f"{k}:{to_text(val)}" for k, val in v.items())
    return str(v)


def organize_saved_media(lib, media_keys):
    # 主档案已提交。素材整理失败可稍后重试，不能让导入流程误删已被引用的文件。
    if media_keys is not None and not media_keys:
        return
    try:
        if os.path.isfile(MEDIA_LAYOUT_PATH):
            with _media_lock:
                result = relocate_media(media_relocation_plan(lib, media_keys))
            if result["skipped"]:
                log_event("media", "organize", "partial", f"skipped={len(result['skipped'])}", logging.WARNING)
    except Exception as e:
        log_event("media", "organize", "fail", f"{type(e).__name__}: {e}", logging.WARNING)


# ---------------------------------------------------------------- 备份清单 / 校验
BACKUP_KINDS = {
    "write": (BACKUP_DIR, "写前快照"),
    "daily": (DAILY_BACKUP_DIR, "每日自动备份"),
    "pre-restore": (PRE_RESTORE_DIR, "恢复前安全快照"),
}


# ---------------------------------------------------------------- 备份与恢复入口
def snapshot_time(name):
    return backup.snapshot_time(name, datetime=datetime)


def snapshot_names(folder, pattern):
    return backup.snapshot_names(folder, pattern, snapshot_time=snapshot_time)


def all_write_snapshots():
    return backup.all_write_snapshots(backup_dir=BACKUP_DIR, write_snapshot=WRITE_SNAPSHOT,
        snapshot_names=snapshot_names)


def undo_boundary():
    return backup.undo_boundary(undo_boundary=UNDO_BOUNDARY)


def snapshot_path(folder, prefix):
    return backup.snapshot_path(folder, prefix, backup_dir=BACKUP_DIR, write_snapshot=WRITE_SNAPSHOT,
        datetime=datetime, snapshot_names=snapshot_names, snapshot_time=snapshot_time,
        undo_boundary=undo_boundary)


def copy_snapshot(folder, prefix, operation):
    return backup.copy_snapshot(folder, prefix, operation, lib_path=LIB_PATH,
        atomic_write_bytes=atomic_write_bytes, ensure_dirs=ensure_dirs, log_event=log_event,
        snapshot_path=snapshot_path)


def snapshot_library(keep, *, defer_cleanup=False):
    return backup.snapshot_library(keep, defer_cleanup=defer_cleanup, backup_dir=BACKUP_DIR,
        cleanup_write_snapshots=cleanup_write_snapshots, copy_snapshot=copy_snapshot)


def snapshot_before_restore(tag="恢复"):
    return backup.snapshot_before_restore(tag, pre_restore_dir=PRE_RESTORE_DIR,
        copy_snapshot=copy_snapshot)


def cleanup_write_snapshots(keep):
    return backup.cleanup_write_snapshots(keep, backup_dir=BACKUP_DIR,
        all_write_snapshots=all_write_snapshots, log_event=log_event)


def pending_snapshot(lib, previous):
    return backup.pending_snapshot(lib, previous, cleanup_write_snapshots=cleanup_write_snapshots,
        library_revision=library_revision, log_event=log_event, snapshot_library=snapshot_library)


def daily_backup_path(day=None):
    return backup.daily_backup_path(day, daily_backup_dir=DAILY_BACKUP_DIR, datetime=datetime)


def cleanup_daily(keep=DAILY_KEEP, *, current=None):
    return backup.cleanup_daily(keep, current=current, daily_backup_dir=DAILY_BACKUP_DIR,
        daily_snapshot=DAILY_SNAPSHOT, log_event=log_event, snapshot_names=snapshot_names)


def ensure_daily_backup(force=False):
    return backup.ensure_daily_backup(force, lib_path=LIB_PATH, atomic_write_bytes=atomic_write_bytes,
        check_library=check_library, cleanup_daily=cleanup_daily, daily_backup_path=daily_backup_path,
        ensure_dirs=ensure_dirs, log_event=log_event)


def reset_undo_history():
    return backup.reset_undo_history(undo_boundary=UNDO_BOUNDARY, all_write_snapshots=all_write_snapshots,
        atomic_write_bytes=atomic_write_bytes)


def write_snapshots():
    return backup.write_snapshots(all_write_snapshots=all_write_snapshots, undo_boundary=undo_boundary)


def managed_snapshots():
    return backup.managed_snapshots(backup_dir=BACKUP_DIR, daily_backup_dir=DAILY_BACKUP_DIR,
        daily_snapshot=DAILY_SNAPSHOT, pre_restore_dir=PRE_RESTORE_DIR, safety_snapshot=SAFETY_SNAPSHOT,
        undo_used_dir=UNDO_USED_DIR, write_snapshot=WRITE_SNAPSHOT, media_directory=media_directory,
        media_file_info=media_file_info, snapshot_names=snapshot_names)


def list_backups(limit=60, *, strict=False):
    return backup.list_backups(limit, strict=strict, backup_kinds=BACKUP_KINDS, datetime=datetime)


def resolve_backup(kind, name):
    return backup.resolve_backup(kind, name, backup_kinds=BACKUP_KINDS)


def check_backup_item(item):
    return backup.check_backup_item(item, apply_bgm=apply_bgm,
        apply_immersive_background=apply_immersive_background, check_score=check_score,
        check_series_links=check_series_links)


def validate_backup(data, *, merge=False, allow_duplicate_works=False):
    return backup.validate_backup(data, merge=merge, allow_duplicate_works=allow_duplicate_works,
        check_backup_item=check_backup_item, check_item_id=check_item_id, check_settings=check_settings,
        library_version=library_version, new_id=new_id, positive_integer=positive_integer)


def load_backup_payload(path):
    return backup.load_backup_payload(path, fill_library_defaults=fill_library_defaults,
        validate_backup=validate_backup)


def restore_revisions(path):
    return backup.restore_revisions(path, file_revision=file_revision, library_revision=library_revision)


def verify_saved_library(expected):
    return backup.verify_saved_library(expected, lib_path=LIB_PATH, read_library_file=read_library_file)


def restore_library(lib, *, undo_snapshot=None):
    return backup.restore_library(lib, undo_snapshot=undo_snapshot, lib_path=LIB_PATH,
        undo_used_dir=UNDO_USED_DIR, atomic_write_bytes=atomic_write_bytes, log_event=log_event,
        organize_saved_media=organize_saved_media, reset_undo_history=reset_undo_history,
        snapshot_before_restore=snapshot_before_restore, snapshot_path=snapshot_path,
        verify_saved_library=verify_saved_library, write_library=write_library)


def recover_new_start():
    return backup.recover_new_start(data_dir=DATA_DIR, lib_path=LIB_PATH, datetime=datetime,
        default_library=default_library, log_event=log_event, reset_undo_history=reset_undo_history,
        uuid=uuid, verify_saved_library=verify_saved_library, write_library=write_library)


def write_backup_zip(output, lib, *, all_files=False, snapshots=()):
    return backup.write_backup_zip(output, lib, all_files=all_files, snapshots=snapshots,
        base_dir=BASE_DIR, managed_media=MANAGED_MEDIA, media_roots=MEDIA_ROOTS,
        add_audio_to_zip=add_audio_to_zip, add_images_to_zip=add_images_to_zip, iter_media=iter_media)


def import_zip(source, mode):
    return backup.import_zip(source, mode, _lock=_lock, import_library=import_library)


def merge_backup(lib, data, mode):
    return backup.merge_backup(lib, data, mode, fill_library_defaults=fill_library_defaults)


def import_media(archive, counts):
    return backup.import_media(archive, counts, _media_lock=_media_lock, backup_media=backup_media,
        log_event=log_event, restore_media_entry=restore_media_entry)


def import_library(data, mode, archive=None):
    return backup.import_library(data, mode, archive, import_media=import_media,
        load_library=load_library, merge_backup=merge_backup, save_library=save_library,
        validate_backup=validate_backup)


def backup_media(archive):
    return backup.backup_media(archive, audio_limit=AUDIO_LIMIT)


def restore_media_entry(archive, info, kind, name):
    return backup.restore_media_entry(archive, info, kind, name, media_roots=MEDIA_ROOTS,
        zip_chunk_size=ZIP_CHUNK_SIZE, atomic_output=atomic_output, find_media=find_media,
        is_mp3_stream=is_mp3_stream, media_filename=media_filename)


def clear_data():
    return backup.clear_data(base_dir=BASE_DIR, data_dir=DATA_DIR, sibling_backup_dir=SIBLING_BACKUP_DIR,
        undo_boundary=UNDO_BOUNDARY, atomic_output=atomic_output, datetime=datetime,
        default_library=default_library, ensure_dirs=ensure_dirs, load_library=load_library,
        log_event=log_event, managed_snapshots=managed_snapshots, media_file_info=media_file_info,
        write_backup_zip=write_backup_zip, write_library=write_library)


# ---------------------------------------------------------------- 网络层
_proxy_cache = {"at": 0.0, "value": None, "source": None}
_proxy_lock = threading.Lock()
_proxy_settings_lock = threading.Lock()
_proxy_settings_revision = None
_proxy_settings = None
PROXY_CACHE_TTL = 600
PROXY_NEGATIVE_TTL = 30
PROXY_PORTS = ["7897", "7890", "10808", "1080", "8888", "10809", "2080", "8118"]


def _bgm_probe(proxy_url, timeout=3):
    try:
        op = build_opener(ProxyHandler({"http": proxy_url, "https": proxy_url}))
        req = Request("https://api.bgm.tv/v0/subjects/253046", headers={"User-Agent": UA_BGM})
        with op.open(req, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def detect_proxy(preferred_port=""):
    ports = list(PROXY_PORTS)
    preferred = str(preferred_port or "").strip()
    if preferred:
        ports = [preferred] + [p for p in ports if p != preferred]
    for port in ports:
        try:
            socket.create_connection(("127.0.0.1", int(port)), timeout=0.25).close()
        except Exception:
            continue
        url = f"http://127.0.0.1:{port}"
        if _bgm_probe(url):
            return url, f"auto:{port}"
    return None, "auto:none"


def proxy_settings():
    # 一次全站搜索和随后的缩略图请求共用配置。恢复、撤销和外部改档也会改变 revision。
    global _proxy_settings_revision, _proxy_settings
    with _proxy_settings_lock:
        try:
            revision = library_revision()
        except FileNotFoundError:
            revision = None
        if revision is None or revision != _proxy_settings_revision:
            settings = load_library()["settings"]
            _proxy_settings = (settings.get("proxy"), settings.get("proxy_port"))
            _proxy_settings_revision = revision
        return _proxy_settings


def proxy_state(config, port):
    cfg = (config or "auto").strip()
    if cfg.lower() in ("direct", "none", "off", "关闭"):
        return None, "direct"
    if cfg not in ("auto", ""):
        return cfg, "manual"
    cache = _proxy_cache.copy()
    ttl = PROXY_CACHE_TTL if cache["value"] else PROXY_NEGATIVE_TTL
    if cache.get("port") == port and cache["at"] and time.monotonic() - cache["at"] < ttl:
        return cache["value"], cache["source"]
    return None, "auto:pending"


def resolve_proxy(force=False):
    try:
        config, port = proxy_settings()
    except LibraryCorrupt:
        return _proxy_cache["value"]
    value, source = proxy_state(config, port)
    if source in ("manual", "direct"):
        return value
    if os.environ.get("GRDAG_SKIP_PROXY_DETECT"):
        return None
    if not force and source != "auto:pending":
        return value
    started = time.monotonic()
    with _proxy_lock:
        value, source = proxy_state(config, port)
        if source != "auto:pending" and (not force or _proxy_cache["at"] >= started):
            return value
        cached = _proxy_cache["value"] if _proxy_cache.get("port") == port else None
        if cached and not force and _bgm_probe(cached, 3):
            _proxy_cache["at"] = time.monotonic()
            return cached
        value, source = detect_proxy(port)
        _proxy_cache.update(at=time.monotonic(), value=value, source=source, port=port)
        return value


def tmdb_proxy():
    """仅提供明确保存的本机代理；不探测、不沿用历史探测缓存，也不以 proxy_port 猜测。"""
    try:
        config, _ = proxy_settings()
    except LibraryCorrupt:
        raise ValueError("无法读取已保存的代理设置") from None
    value = (config or "").strip()
    if value.lower() in ("", "auto", "direct", "none", "off", "关闭"):
        return None
    # 由 TMDB 客户端统一验证协议、回环主机和端口。无效配置必须报错，不得改走直连。
    return value


# 同一份列表决定表单、单源和聚合的参与范围；取函数时保留测试和本地替换点。
_tmdb_client = tmdb_api.Client(BASE_DIR, proxy_provider=tmdb_proxy)
_source_health = source_health.SourceHealth(BASE_DIR)


def effective_sources(category, operation, config=None):
    names = list(CATEGORIES.get(category, {}).get("sources", ()))
    if category == "movie":
        status = _tmdb_client.status() if config is None else config
        if status.get("available") and (operation != "global" or status.get("globalSearch")):
            names.insert(1, "tmdb")
    if operation == "detail":
        names = [key for key in names if key != "web"]
    return names


def source_categories(config=None):
    return [{"key": key, "label": info["label"], "sources": effective_sources(key, "search", config),
             "statuses": STATUS_LABELS[key]} for key, info in CATEGORIES.items()]


def search_functions():
    return {"bangumi": bangumi_search, "douban": douban_search, "weread": weread_search,
            "steam": steam_search, "bilibili": bilibili_search, "cinemeta": cinemeta_search,
            "anilist": anilist_search, "web": web_search, "hongguo": hongguo_search,
            "tmdb": _tmdb_client.search}


# 严格匹配本机配置模块的固定提示，决不将未知异常原文传至页面。
_TMDB_CONFIG_ERRORS = {
    "TMDB 配置字段无效": "config_invalid", "TMDB 开关或主机无效": "config_invalid",
    "TMDB 配置格式无效": "config_invalid", "请单独执行替换或清除": "config_invalid",
    "请只输入 TMDB 只读令牌，不要带 Bearer 前缀": "config_token",
    "令牌来自环境变量，请在启动环境中修改并重启": "config_environment",
    "请使用项目外的本机配置目录": "config_storage", "无法保存本机配置，请检查配置目录": "config_storage",
}
_TMDB_ROUTES = ("system", "manual", "direct", "simulated", "none")


def source_error(error):
    # 不回传上游正文、请求参数、认证头和原始异常。
    if isinstance(error, tmdb_api.TMDBError):
        return str(tmdb_api.TMDBError(error.code))
    if isinstance(error, HTTPError):
        return f"来源请求失败 HTTP {error.code}"
    if isinstance(error, TimeoutError):
        return "响应超时"
    if isinstance(error, URLError):
        return "网络不可达，请检查网络和代理设置"
    return {"network": "网络不可达", "timeout": "响应超时", "rate_limited": "请求频繁，请稍后重试",
            "access_denied": "来源拒绝访问", "auth": "请检查 TMDB 只读令牌", "not_found": "条目不存在",
            "parse_changed": "来源返回格式异常", "skipped": "来源未启用或冷却中"}.get(
                getattr(error, "code", None), "来源暂时不可用，请稍后再试")


def search_channel(source, category):
    # 漫画与出版书共享 Bangumi type=1；截止时也要与正常回报使用同一个桶。
    return "book" if source == "bangumi" and category == "manga" else category


def observe_source(batch, source, channel, operation, fn, *args):
    if _source_health.cooling(source):
        raise SourceCooling()
    with batch.observe(source, channel or "default", operation) as event:
        return event.result(fn(*args))


class SourceCooling(ValueError):
    code = "skipped"


def source_call(source, channel, operation, fn, *args):
    batch = _source_health.begin()
    try:
        return observe_source(batch, source, channel, operation, fn, *args)
    finally:
        batch.finish()


def resolve_source_link(url, category):
    host = (urlparse(url).hostname or "").lower()
    sites = {"qidian.com": "qidian", "fanqienovel.com": "fanqie", "ciweimao.com": "ciweimao",
             "douban.com": "douban", "bgm.tv": "bangumi", "bangumi.tv": "bangumi",
             "steampowered.com": "steam", "hongguoduanju.com": "hongguo"}
    for suffix, provider in sites.items():
        if host == suffix or host.endswith("." + suffix):
            if provider == "douban" and host != "book.douban.com":
                break
            return source_call(provider, category, "link", parse_link, url, category)
    return parse_link(url, category)


SEARCH_TIMEOUT = 10
_search_workers = concurrent.futures.ThreadPoolExecutor(max_workers=24, thread_name_prefix="search")
_search_context = threading.local()


class SearchBatch:
    """一次全站搜索共享截止时间和相同的上游查询，重搜时可以立即重试失败的来源。"""
    def __init__(self):
        self.deadline = time.monotonic() + SEARCH_TIMEOUT
        self.requests = {}
        self.lock = threading.Lock()
        self.health = _source_health.begin()

    def run(self, fn, keyword, category, source):
        _search_context.batch = self
        try:
            if time.monotonic() >= self.deadline:
                raise TimeoutError()
            if source == "tmdb":
                # 限时从整个顶栏批次开始计算，不能在轮到慢任务后重置预算。
                fn = functools.partial(fn, deadline=self.deadline)
            return observe_source(self.health, source, search_channel(source, category),
                                  "search", fn, keyword, category)
        finally:
            del _search_context.batch


def search_json(url, **kwargs):
    # 仅用于相同 URL 对应同一查询的 GET 接口。各分类独立转换和排序原始结果。
    batch = getattr(_search_context, "batch", None)
    if batch is None:
        return http_json(url, **kwargs)
    request = concurrent.futures.Future()
    with batch.lock:
        future = batch.requests.setdefault(url, request)
    if future is request:
        try:
            future.set_result(http_json(url, **kwargs))
        except Exception as error:
            future.set_exception(error)
    return future.result(timeout=max(0, batch.deadline - time.monotonic()))


def http_get(url, headers=None, proxy=None, timeout=12, data=None, method=None):
    batch = getattr(_search_context, "batch", None)
    if batch is not None:
        timeout = min(timeout, batch.deadline - time.monotonic())
        if timeout <= 0:
            raise TimeoutError()
    h = {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9", "Accept": "*/*"}
    if headers:
        h.update({k: v for k, v in headers.items() if v})
    req = Request(url, headers=h, data=data, method=method)
    if proxy:
        op = build_opener(ProxyHandler({"http": proxy, "https": proxy}))
    else:
        op = build_opener(ProxyHandler({}))
    t0 = time.time()
    with op.open(req, timeout=timeout) as resp:
        body = resp.read(EXTERNAL_RESPONSE_LIMIT + 1)
        if len(body) > EXTERNAL_RESPONSE_LIMIT:
            raise ValueError("来源响应超过大小限制")
        return resp.status, body, resp.geturl(), round(time.time() - t0, 2)


def http_json(url, headers=None, proxy=None, timeout=12, data=None, method=None):
    status, body, final, elapsed = http_get(url, headers=headers, proxy=proxy, timeout=timeout, data=data, method=method)
    return json.loads(body.decode("utf-8", "ignore"))


def image_proxy_url(url):
    """把远程图片换成同源代理地址，避免浏览器直连墙外的图片站。"""
    url = (url or "").strip()
    if not url:
        return ""
    return "/api/img?url=" + quote(url, safe="")


def _image_ext(body):
    if body.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if body.startswith(b"RIFF") and body[8:12] == b"WEBP":
        return ".webp"
    if body.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if body[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    return ""


def _image_size(body):
    """读图片像素尺寸（PNG/JPEG/WebP/GIF），只用于封面清晰度校验。失败返回 None。"""
    if not body:
        return None
    try:
        if body[:8] == b"\x89PNG\r\n\x1a\n" and len(body) >= 24:
            w, h = struct.unpack(">II", body[16:24])
            return (w, h) if w and h else None
        if body[:2] == b"\xff\xd8":
            i, n = 2, len(body)
            while i + 4 <= n:
                if body[i] != 0xFF:
                    i += 1
                    continue
                marker = body[i + 1]
                if marker == 0xFF:
                    i += 1
                    continue
                if marker in (0x01, 0xD8) or 0xD0 <= marker <= 0xD7:
                    i += 2
                    continue
                seg = struct.unpack(">H", body[i + 2:i + 4])[0]
                if seg < 2:
                    return None
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                              0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    if i + 9 > n:
                        return None
                    h, w = struct.unpack(">HH", body[i + 5:i + 9])
                    return (w, h) if w and h else None
                if marker == 0xDA:
                    return None
                i += 2 + seg
            return None
        if body[:4] == b"RIFF" and body[8:12] == b"WEBP" and len(body) >= 25:
            chunk = body[12:16]
            if chunk == b"VP8X":
                w = int.from_bytes(body[24:27], "little") + 1
                h = int.from_bytes(body[27:30], "little") + 1
                return (w, h)
            if chunk == b"VP8 ":
                w = struct.unpack("<H", body[26:28])[0] & 0x3FFF
                h = struct.unpack("<H", body[28:30])[0] & 0x3FFF
                return (w, h) if w and h else None
            if chunk == b"VP8L":
                v = int.from_bytes(body[21:25], "little")
                return ((v & 0x3FFF) + 1, ((v >> 14) & 0x3FFF) + 1)
            return None
        if body[:6] in (b"GIF87a", b"GIF89a") and len(body) >= 10:
            w, h = struct.unpack("<HH", body[6:10])
            return (w, h) if w and h else None
    except Exception:
        return None
    return None


_public_image_slots = threading.BoundedSemaphore(4)
_IMAGE_MIME = {'.jpg': 'image/jpeg', '.png': 'image/png', '.webp': 'image/webp', '.gif': 'image/gif'}


_cover_failures = ContextVar('cover_failures', default=None)


def _check_extension(ext, declared, *, local=False):
    declared = declared.lower()
    if declared == '.jpeg':
        declared = '.jpg'
    # 动态图床可以没有扩展名，或使用 .php 等路由。只把图片后缀视为格式声明。
    is_image = declared in _IMAGE_MIME or declared in ('.svg', '.avif', '.bmp', '.ico', '.tiff')
    if declared and (local or is_image) and declared != ext:
        raise ImageFailure(IMAGE_ERRORS['extension'])


def _verify_png_pixels(body, size):
    """无 Pillow 时按扫描行计算数据长度，流式解压，避免分配整张位图。"""
    width, height = size
    depth, color, compression, filtering, interlace = body[24:29]
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color)
    if (not channels or depth not in (1, 2, 4, 8, 16) or compression or filtering or interlace > 1
            or (color == 3 and depth == 16) or (channels > 1 and depth < 8)):
        raise ImageFailure(IMAGE_ERRORS['damaged'])
    # Adam7 各遍分别有独立的扫描行和滤波字节。
    passes = [(0, 0, 1, 1)]
    if interlace:
        passes = [(0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4),
                  (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2)]
    remaining = 0
    for x, y, dx, dy in passes:
        cols = (width - x + dx - 1) // dx
        rows = (height - y + dy - 1) // dy
        if cols and rows:
            remaining += rows * (1 + (cols * channels * depth + 7) // 8)
    stream = zlib.decompressobj()
    offset = 8
    try:
        while offset < len(body):
            length = int.from_bytes(body[offset:offset + 4], 'big')
            if body[offset + 4:offset + 8] == b'IDAT':
                data = memoryview(body)[offset + 8:offset + 8 + length]
                while data:
                    remaining -= len(stream.decompress(data, 65536))
                    if remaining < 0 or stream.unused_data:
                        raise ImageFailure(IMAGE_ERRORS['damaged'])
                    data = stream.unconsumed_tail
            offset += 12 + length
    except zlib.error:
        raise ImageFailure(IMAGE_ERRORS['damaged']) from None
    if not stream.eof or remaining:
        raise ImageFailure(IMAGE_ERRORS['damaged'])


def _complete_image(body, ext):
    """便携标准库环境也要核对容器结构，拒绝仅有尺寸头的文件。"""
    if ext == '.png':
        if body[8:16] != b'\0\0\0\rIHDR':
            return False
        offset, pixels = 8, False
        while offset + 12 <= len(body):
            length = int.from_bytes(body[offset:offset + 4], 'big')
            kind = body[offset + 4:offset + 8]
            end = offset + 8 + length
            if end + 4 > len(body):
                return False
            expected_crc = int.from_bytes(body[end:end + 4], 'big')
            if zlib.crc32(memoryview(body)[offset + 4:end]) != expected_crc:
                return False
            if kind == b'IDAT' and length:
                pixels = True
            if kind == b'IEND':
                return pixels and length == 0 and end + 4 == len(body)
            offset = end + 4
        return False
    if ext == '.jpg':
        # 逐段抵达实际扫描数据，避免把元数据中的字节误认成图像。
        offset = 2
        while offset + 4 <= len(body) and body[offset] == 0xff:
            marker = body[offset + 1]
            if marker == 0xff:
                offset += 1
                continue
            length = int.from_bytes(body[offset + 2:offset + 4], 'big')
            if length < 2:
                return False
            if marker == 0xda:
                return (length >= 8 and offset + 2 + length < len(body) - 2
                        and body.rstrip(b'\0\r\n ').endswith(b'\xff\xd9'))
            offset += length + 2
        return False
    if ext == '.gif':
        return body.endswith(b'\x00;') and gif_frame_status(body) in ('', '动图')
    if int.from_bytes(body[4:8], 'little') != len(body) - 8:
        return False
    offset = 12
    while offset + 8 <= len(body):
        kind = body[offset:offset + 4]
        length = int.from_bytes(body[offset + 4:offset + 8], 'little')
        offset += 8
        if offset + length > len(body):
            return False
        if kind == b'VP8 ':
            return length > 10 and body[offset + 3:offset + 6] == b'\x9d\x01\x2a'
        if kind == b'VP8L':
            return length > 5 and body[offset] == 0x2f
        if kind == b'ANMF':
            return length > 24 and body[offset + 16:offset + 20] in (b'VP8 ', b'VP8L', b'ALPH')
        offset += length + (length & 1)
    return False


def validate_image(body, *, mime=None, extension='', urls=()):
    """外部图片统一入口。远端必须声明 MIME，本地无类型的二进制上传按内容判断。"""
    if not body:
        raise ImageFailure(IMAGE_ERRORS['empty'])
    if len(body) > BACKGROUND_IMAGE_LIMIT:
        raise ImageFailure(IMAGE_ERRORS['limit'], allow_resize=True)
    ext = _image_ext(body)
    if mime is not None and mime not in _IMAGE_MIME.values():
        raise ImageFailure(IMAGE_ERRORS['mime'])
    if not ext:
        raise ImageFailure(IMAGE_ERRORS['format'])
    if mime and _IMAGE_MIME[ext] != mime:
        raise ImageFailure(IMAGE_ERRORS['mismatch'])
    _check_extension(ext, extension, local=True)
    for url in urls:
        _check_extension(ext, os.path.splitext(unquote(urlparse(url).path))[1])
    size = _image_size(body)
    if not size:
        raise ImageFailure(IMAGE_ERRORS['damaged'])
    if size[0] * size[1] > 50_000_000:
        raise ImageFailure(IMAGE_ERRORS['pixels'])
    if not _complete_image(body, ext):
        raise ImageFailure(IMAGE_ERRORS['damaged'])
    try:
        from PIL import Image
    except ImportError:
        if ext == '.png':
            _verify_png_pixels(body, size)
        return ext, size
    # 有 Pillow 时进一步解码首帧，限定解码器并交叉核对容器尺寸。
    try:
        fmt = _IMAGE_MIME[ext].split('/')[1].upper()
        with Image.open(io.BytesIO(body), formats=(fmt,)) as image:
            if image.size != size:
                raise ValueError
            image.load()
    except Exception:
        raise ImageFailure(IMAGE_ERRORS['damaged']) from None
    return ext, size


def _remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError
    return seconds


_TMDB_IMAGE_HOSTS = ('image.tmdb.org', 'media.themoviedb.org')


def _public_connection(parts, deadline, proxy_url=None):
    # 助手包只对固定 TMDB 图片域名使用代理；站点适配器可使用本机既有代理。
    host = parts.hostname
    secure = parts.scheme == 'https'
    port = 443 if secure else 80
    proxy = None
    if secure and host in _TMDB_IMAGE_HOSTS:
        try:
            route, proxy = tmdb_api._connection_route(host, tmdb_proxy)
        except tmdb_api.TMDBError:
            raise ImageFailure('TMDB 图片代理配置无效，请检查系统或 PEA 代理') from None
    elif secure and proxy_url:
        route = 'manual'
        parsed = urlparse(proxy_url)
        if parsed.scheme == 'http' and parsed.hostname and not parsed.username:
            proxy = (parsed.hostname, parsed.port or 80)
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not addresses or not all(provenance.public_address(a[4][0]) for a in addresses):
        raise ImageFailure('域名解析到本机、内网或非公网地址')
    family, kind, proto, _, address = min(addresses, key=lambda a: a[0] != socket.AF_INET)
    if proxy:
        label = '系统代理' if route == 'system' else 'PEA 代理'
        # CONNECT 固定为已校验的公网地址，TLS SNI、证书校验与 HTTP Host 使用原域名。
        conn = http.client.HTTPConnection(*proxy, timeout=_remaining(deadline))
        target = f'[{address[0]}]' if family == socket.AF_INET6 else address[0]
        conn.set_tunnel(target, port)
        try:
            conn.connect()
        except (OSError, http.client.HTTPException) as exc:
            conn.close()
            reason = '超时' if isinstance(exc, TimeoutError) else '失败'
            source = 'TMDB ' if host in _TMDB_IMAGE_HOSTS else ''
            raise ImageFailure(f'{label}建立 {source}图片隧道{reason}，请检查代理设置') from None
        sock = conn.sock
    else:
        conn = http.client.HTTPConnection(host, port, timeout=_remaining(deadline))
        sock = socket.socket(family, kind, proto)
    try:
        if not proxy:
            sock.settimeout(_remaining(deadline))
            sock.connect(address)
        if secure:
            context = ssl.create_default_context()
            sock.settimeout(_remaining(deadline))
            sock = context.wrap_socket(sock, server_hostname=host)
        sock.settimeout(_remaining(deadline))
        conn.sock = sock
        conn.auto_open = False
        return conn
    except Exception:
        sock.close()
        raise


def _read_image(response, deadline, limit, urls):
    mime = (response.getheader('Content-Type') or '').split(';', 1)[0].strip().lower()
    if mime not in _IMAGE_MIME.values():
        raise ImageFailure(IMAGE_ERRORS['mime'])
    length = response.getheader('Content-Length')
    if length is not None:
        if not re.fullmatch('[0-9]{1,12}', length):
            raise ImageFailure('图片长度无效')
        length = int(length)
        if length > limit:
            raise ImageFailure(IMAGE_ERRORS['limit'], allow_resize=True)
    raw = bytearray()
    while len(raw) <= limit:
        _remaining(deadline)
        chunk = response.read1(min(65536, limit + 1 - len(raw)))
        if not chunk:
            break
        raw.extend(chunk)
    if len(raw) > limit:
        raise ImageFailure(IMAGE_ERRORS['limit'], allow_resize=True)
    if length is not None and len(raw) != length:
        raise ImageFailure(IMAGE_ERRORS['transfer'])
    body = bytes(raw)
    validate_image(body, mime=mime, urls=urls)
    return body


def _public_image(url, deadline, limit, *, assistant=True, referer=None, proxy=None):
    tmdb_only = False
    urls = []
    for hop in range(4):
        _remaining(deadline)
        try:
            parts = provenance.cover_link(url)
        except ValueError as exc:
            raise ImageFailure(str(exc)) from None
        if tmdb_only and (parts.scheme != 'https' or parts.hostname not in _TMDB_IMAGE_HOSTS):
            raise ImageFailure('TMDB 封面重定向超出受信图片域名')
        tmdb_only = assistant and parts.scheme == 'https' and parts.hostname in _TMDB_IMAGE_HOSTS
        urls.append(url)
        if proxy and not hop and parts.scheme == 'https' and parts.hostname not in _TMDB_IMAGE_HOSTS:
            conn = _public_connection(parts, deadline, proxy)
        else:
            conn = _public_connection(parts, deadline)
        try:
            path = (parts.path or '/') + ('?' + parts.query if parts.query else '')
            headers = {'User-Agent': UA, 'Host': parts.netloc, 'Accept': ', '.join(_IMAGE_MIME.values()),
                       'Connection': 'close', 'Accept-Encoding': 'identity'}
            if not assistant:
                headers['Referer'] = referer if referer and not hop else f'{parts.scheme}://{parts.netloc}/'
            conn.request('GET', path, headers=headers)
            with conn.getresponse() as response:
                if response.status in (301, 302, 303, 307, 308):
                    target = response.getheader('Location')
                    if not target or hop == 3:
                        raise ImageFailure(IMAGE_ERRORS['redirect'])
                    try:
                        url = urljoin(url, target)
                    except ValueError:
                        raise ImageFailure(IMAGE_ERRORS['redirect']) from None
                    continue
                if response.status != 200:
                    raise ImageFailure(f'图片服务器返回 HTTP {response.status}', allow_resize=response.status == 404)
                return _read_image(response, deadline, limit, urls)
        finally:
            conn.close()


def _bounded_public_image(url, timeout, limit, **options):
    # 系统 DNS 和慢速响应可能超出套接字超时；后台只读且不接触档案或素材。
    deadline = time.monotonic() + timeout
    # 搜索结果可能同时显示多张预览，等待下载槽位也计入总超时。
    wait = 0 if options.get('assistant', True) else max(0, timeout)
    if not _public_image_slots.acquire(timeout=wait):
        raise ImageFailure('图片下载繁忙，请稍后重试')
    future = concurrent.futures.Future()

    def read():
        try:
            future.set_result(_public_image(url, deadline, limit, **options))
        except Exception as exc:
            future.set_exception(exc)
        finally:
            _public_image_slots.release()

    try:
        threading.Thread(target=read, daemon=True).start()
    except RuntimeError:
        _public_image_slots.release()
        raise ImageFailure('无法启动图片下载') from None
    try:
        return future.result(timeout=_remaining(deadline))
    except ImageFailure:
        raise
    except TimeoutError:
        raise ImageFailure(IMAGE_ERRORS['timeout']) from None
    except socket.gaierror:
        raise ImageFailure('封面域名解析失败') from None
    except ssl.SSLError:
        raise ImageFailure('封面 HTTPS 握手或证书验证失败') from None
    except ConnectionResetError:
        raise ImageFailure('封面连接被重置，请检查网络或代理') from None
    except ConnectionRefusedError:
        raise ImageFailure('封面连接被拒绝') from None
    except Exception:
        raise ImageFailure('封面连接或传输失败') from None


def _public_background_image(url, timeout, limit):
    return _bounded_public_image(url, timeout, limit, assistant=False)


def _download_image(url, referer=None, timeout=10, want_proxy=False, *, public_limit=None):
    if public_limit is not None:
        return _bounded_public_image(url, timeout, public_limit)
    # 来源适配器按需使用现有代理，CONNECT 仍固定到已验证的公网 IP。
    try:
        host = provenance.cover_link(url).hostname
    except ValueError as exc:
        raise ImageFailure(str(exc)) from None
    proxy = None
    if host not in _TMDB_IMAGE_HOSTS and (want_proxy or host == 'bgm.tv' or host.endswith('.bgm.tv')):
        try:
            proxy = resolve_proxy()
        except (OSError, ValueError):
            raise ImageFailure('图片代理配置无效，请检查代理设置') from None
    batch = getattr(_search_context, 'batch', None)
    if batch is not None:
        timeout = min(timeout, batch.deadline - time.monotonic())
    return _bounded_public_image(url, timeout, EXTERNAL_RESPONSE_LIMIT, assistant=False,
                                 referer=referer, proxy=proxy)


@functools.lru_cache(maxsize=1024)
def _check_cached_image(path, revision, limit, url):
    # 文件被替换后重新检查，重复预览和 HEAD 请求只需核对文件指纹。
    with open(path, 'rb') as cached:
        body = cached.read(limit + 1)
    if len(body) > limit:
        raise ImageFailure(IMAGE_ERRORS['limit'])
    validate_image(body, extension=os.path.splitext(path)[1], urls=(url,))


def cache_remote_image(url):
    """旧缓存也需核对内容和后缀；只在下载完整并通过校验后原子写入。"""
    try:
        provenance.cover_link(url)
    except ValueError as exc:
        raise ImageFailure(str(exc)) from None
    key = hashlib.sha1(url.encode("utf-8")).hexdigest()[:20]
    limit = min(EXTERNAL_RESPONSE_LIMIT, BACKGROUND_IMAGE_LIMIT)
    for ext in _IMAGE_MIME:
        path = os.path.join(IMAGE_CACHE_DIR, key + ext)
        try:
            _check_cached_image(path, file_revision(path), limit, url)
            return path
        except (OSError, ImageFailure):
            continue
    body = _public_background_image(url, 8, limit)
    dst = os.path.join(IMAGE_CACHE_DIR, key + _image_ext(body))
    try:
        os.makedirs(IMAGE_CACHE_DIR, exist_ok=True)
        atomic_write_bytes(dst, body)
    except OSError:
        raise ImageFailure(IMAGE_ERRORS['storage']) from None
    return dst


def save_cover(url, referer=None, proxy=False, timeout=10):
    if not url:
        return None
    url = url.strip()
    if url.startswith("/covers/") or url.startswith("covers/"):
        return url
    candidates = [url]
    host = (urlparse(url).hostname or "").lower()
    if host in _TMDB_IMAGE_HOSTS and "/t/p/original/" in url:
        # 原图不存在或过大时采用同图 w500。
        candidates.append(url.replace("/t/p/original/", "/t/p/w500/", 1))
    for candidate in candidates:
        try:
            body = _download_image(candidate, referer=referer, timeout=timeout, want_proxy=proxy)
            if not body:
                continue
            path, _ = store_cover_bytes(body, candidate)
            if not path:
                raise ImageFailure(IMAGE_ERRORS['storage'])
            return path
        except ImageFailure as exc:
            if exc.allow_resize and candidate != candidates[-1]:
                continue
            failures = _cover_failures.get()
            if failures is not None:
                failures.append(str(exc))
            break
    return None


def store_cover_bytes(body, url):
    ext = _image_ext(body)
    if not ext:
        raise ImageFailure(IMAGE_ERRORS['format'])
    # 同一地址的内容可能已经改变，不能覆盖旧快照仍引用的封面。
    name = hashlib.sha256(body).hexdigest()[:16] + ext
    try:
        ensure_dirs()
        created = store_media("covers", name, body)
    except Exception:
        return None, False
    return "covers/" + name, created


def prepare_cover_downloads(rows):
    """只在确认后、档案锁外下载。总量、整批时间及等待网络的线程数均有界。"""
    deadline = time.monotonic() + 12
    budget = 2 * BACKGROUND_IMAGE_LIMIT
    images, failures, resolved = {}, {}, {}
    for row in rows:
        if row.get('coverStatus') != 'pending':
            continue
        url = row['coverUrl']
        if url in images:
            if url in resolved:
                row['downloadedUrl'] = resolved[url]
            continue
        if url in failures:
            row.update(coverStatus='failed', coverReason=failures[url])
            continue
        try:
            if budget <= 0:
                raise ImageFailure('已达本包封面容量上限')
            timeout = min(5, deadline - time.monotonic())
            if timeout <= 0:
                raise ImageFailure('本包封面下载时间已用完')
            limit = min(budget, BACKGROUND_IMAGE_LIMIT)
            try:
                body = _download_image(url, timeout=timeout, public_limit=limit)
            except ImageFailure as exc:
                # 仅原图不存在或过大时换尺寸；连接、鉴权、安全检查失败绝不改道重试。
                parts = provenance.cover_link(url)
                if not (parts.scheme == 'https' and parts.hostname in _TMDB_IMAGE_HOSTS
                        and re.fullmatch(r'/t/p/original/[A-Za-z0-9_-]+[.](?:jpg|png|webp)', parts.path)
                        and not parts.query and exc.allow_resize):
                    raise
                fallback = url.replace('/t/p/original/', '/t/p/w500/', 1)
                remaining = min(5, deadline - time.monotonic())
                if remaining <= 0:
                    raise ImageFailure('本包封面下载时间已用完') from None
                body = _download_image(fallback, timeout=remaining, public_limit=limit)
                row['downloadedUrl'] = resolved[url] = fallback
            budget -= len(body)
            images[url] = body
        except ImageFailure as exc:
            failures[url] = str(exc)
            row.update(coverStatus='failed', coverReason=str(exc))
    return images


@contextmanager
def bind_import_covers(lib, result, images):
    """媒体锁覆盖存储和档案提交；提交失败只撤回这一次新建的文件。"""
    added, keys = [], set()
    previous = result['baseRevision']
    works = {w['id']: w for w in lib['works']}
    series = {s['id']: s for s in lib.get('series', [])}
    with _media_lock:
        try:
            for row in result['items']:
                if row.get('coverStatus') != 'pending':
                    continue
                url = row['coverUrl']
                if row.get('op') == 'update_series':
                    target = series.get(row.get('seriesId'))
                    if target is None:
                        row.update(coverStatus='failed', coverReason='目标系列不存在')
                        continue
                else:
                    target = works[row['targetWorkId']]
                path, created = store_cover_bytes(images[url], url)
                if not path:
                    row.update(coverStatus='failed', coverReason='封面文件保存失败')
                    continue
                if created:
                    added.append(os.path.join(COVER_DIR, os.path.basename(path)))
                keys.add(path)
                # 仅归属封面，不更换原作品主来源，不重绑其他字段。
                draft = {'source': {'name': 'link'}, 'coverUrl': url}
                if row.get('op') == 'update_series':
                    merged = provenance.adopt(target, dict(target, cover=path), draft, via='import')
                    provenance.record_cover(merged, row.get('downloadedUrl', url))
                    merged['updatedAt'] = now_iso()
                    target.update(merged)
                    row.update(coverStatus='replaced', coverReason='系列封面已替换')
                elif row.get('op') == 'replace_cover':
                    merged = provenance.adopt(target, dict(target, cover=path), draft, via='import')
                    provenance.record_cover(merged, row.get('downloadedUrl', url))
                    merged['updatedAt'] = now_iso()
                    target.update(merged)
                    row.update(coverStatus='replaced', coverReason='现有封面已替换')
                else:
                    merged = provenance.adopt(target, dict(target, cover=path), draft, via='import')
                    provenance.record_cover(merged, row.get('downloadedUrl', url))
                    merged['updatedAt'] = now_iso()
                    target.update(merged)
                    if row['state'] == 'matched':
                        row.update(coverStatus='filled', coverReason='已补齐已有作品的封面')
                    else:
                        row.update(coverStatus='created', coverReason='新作封面已保存')
                if row.get('downloadedUrl'):
                    row['coverReason'] += '（使用 TMDB w500）'
            result['changed'] = bool(result['created'] or result['updated'] or keys)
            yield keys
        except Exception:
            # 只有在原档案仍在时才清理；提交后异常不能删除已被引用的图片。
            if library_revision() != previous:
                raise
            for path in added:
                try:
                    os.remove(path)
                except OSError:
                    log_event('media', 'cover-rollback', 'fail', '新封面清理失败', logging.ERROR)
            raise


# ---------------------------------------------------------------- 资料源入口
def _creators_from_infobox(infobox):
    return sources._creators_from_infobox(infobox, to_text=to_text)


def _infobox_pairs(infobox):
    return sources._infobox_pairs(infobox, to_text=to_text)


def _bangumi_fetch_type(keyword, t):
    return sources._bangumi_fetch_type(keyword, t, ua_bgm=UA_BGM, resolve_proxy=resolve_proxy,
        search_json=search_json)


def bangumi_search(keyword, category):
    return sources.bangumi_search(keyword, category, categories=CATEGORIES,
        _bangumi_fetch_type=_bangumi_fetch_type, image_proxy_url=image_proxy_url)


def bangumi_draft(ref):
    return sources.bangumi_draft(ref, ua_bgm=UA_BGM, _creators_from_infobox=_creators_from_infobox,
        _infobox_pairs=_infobox_pairs, http_json=http_json, image_proxy_url=image_proxy_url,
        resolve_proxy=resolve_proxy, strip_html=strip_html)


def _cinemeta_get_json(url, timeout=12):
    return sources._cinemeta_get_json(url, timeout, http_json=http_json, resolve_proxy=resolve_proxy)


def _cinemeta_search_type(kind, keyword, timeout=12):
    return sources._cinemeta_search_type(kind, keyword, timeout, _cinemeta_get_json=_cinemeta_get_json)


def cinemeta_search(keyword, category):
    return sources.cinemeta_search(keyword, category, _cinemeta_search_type=_cinemeta_search_type,
        image_proxy_url=image_proxy_url)


def _cinemeta_poster(tt, timeout=8):
    return sources._cinemeta_poster(tt, timeout, _download_image=_download_image, _image_size=_image_size)


def cinemeta_draft(ref):
    return sources.cinemeta_draft(ref, _cinemeta_get_json=_cinemeta_get_json,
        _cinemeta_poster=_cinemeta_poster, image_proxy_url=image_proxy_url, strip_html=strip_html,
        to_text=to_text)


def _douban_large_poster(pic, timeout=8):
    return sources._douban_large_poster(pic, timeout, _image_size=_image_size, http_get=http_get)


def douban_search(keyword, category):
    return sources.douban_search(keyword, category, search_json=search_json)


def douban_draft(ref):
    return sources.douban_draft(ref, _douban_large_poster=_douban_large_poster, http_get=http_get,
        strip_html=strip_html)


def _weread_cover_key(cover_url):
    return sources._weread_cover_key(cover_url)


def _verify_weread_cover(url, timeout=8):
    return sources._verify_weread_cover(url, timeout, _image_size=_image_size, http_get=http_get)


def _weread_large_cover(deep_link, small_cover="", timeout=8):
    return sources._weread_large_cover(deep_link, small_cover, timeout,
        _verify_weread_cover=_verify_weread_cover, _weread_cover_key=_weread_cover_key, http_get=http_get)


def weread_search(keyword, category):
    return sources.weread_search(keyword, category, search_json=search_json)


def weread_draft(ref):
    return sources.weread_draft(ref, _weread_large_cover=_weread_large_cover, strip_html=strip_html)


def _steam_get_json(url, timeout=8):
    return sources._steam_get_json(url, timeout, http_json=http_json, resolve_proxy=resolve_proxy)


def steam_search(keyword, category):
    return sources.steam_search(keyword, category, _steam_get_json=_steam_get_json)


def steam_draft(ref):
    return sources.steam_draft(ref, _steam_get_json=_steam_get_json, strip_html=strip_html)


def bilibili_search(keyword, category):
    return sources.bilibili_search(keyword, category, http_json=http_json, strip_html=strip_html)


def bilibili_draft(ref):
    return sources.bilibili_draft(ref, http_json=http_json, strip_html=strip_html)


def _anilist_post_json(payload, timeout=8):
    return sources._anilist_post_json(payload, timeout, http_json=http_json, resolve_proxy=resolve_proxy)


def anilist_search(keyword, category):
    return sources.anilist_search(keyword, category, _anilist_post_json=_anilist_post_json)


def anilist_draft(ref):
    return sources.anilist_draft(ref, _anilist_post_json=_anilist_post_json, strip_html=strip_html)


def parse_qidian(book_id):
    return sources.parse_qidian(book_id, http_get=http_get, strip_html=strip_html)


def _pick_fanqie_cover(txt, title):
    return sources._pick_fanqie_cover(txt, title, _download_image=_download_image,
        _image_size=_image_size)


def parse_fanqie(book_id):
    return sources.parse_fanqie(book_id, _pick_fanqie_cover=_pick_fanqie_cover, http_get=http_get,
        strip_html=strip_html)


def parse_ciweimao(book_id):
    return sources.parse_ciweimao(book_id, http_get=http_get, strip_html=strip_html)


def parse_douban_link(url):
    return sources.parse_douban_link(url, douban_draft=douban_draft, http_get=http_get,
        strip_html=strip_html)


def parse_bangumi_link(url):
    return sources.parse_bangumi_link(url, bangumi_draft=bangumi_draft)


def parse_steam_link(url):
    return sources.parse_steam_link(url, steam_draft=steam_draft)


def parse_link(url, category=None):
    return sources.parse_link(url, category, parse_bangumi_link=parse_bangumi_link,
        parse_ciweimao=parse_ciweimao, parse_douban_link=parse_douban_link, parse_fanqie=parse_fanqie,
        parse_hongguo_link=parse_hongguo_link, parse_qidian=parse_qidian,
        parse_steam_link=parse_steam_link)


def bing_ids(keyword, site, pattern):
    return sources.bing_ids(keyword, site, pattern, http_get=http_get)


def web_search(keyword, category):
    return sources.web_search(keyword, category, bing_ids=bing_ids, parse_fanqie=parse_fanqie,
        parse_qidian=parse_qidian)


def hongguo_search(keyword, category=None):
    return sources.hongguo_search(keyword, category, http_json=http_json)


def hongguo_draft(ref):
    return sources.hongguo_draft(ref, hongguo_search=hongguo_search)


def parse_hongguo_link(url):
    return sources.parse_hongguo_link(url, hongguo_search=hongguo_search)


# ---------------------------------------------------------------- 草稿 → 作品
def validate_immersive_background(value):
    """兼容旧远程背景与保存在封面资源目录中的本地背景。"""
    if value is None or value == "":
        return ""
    if not isinstance(value, str) or len(value) > 4096:
        raise ValueError("沉浸背景链接必须是 4096 字以内的网址")
    value = value.strip()
    if not value:
        return ""
    if re.fullmatch(r"/?covers/[A-Za-z0-9_-]+\.(?:png|jpe?g|webp|gif)", value):
        return "/" + value.lstrip("/")
    try:
        provenance.cover_link(value)
    except ValueError:
        raise ValueError("沉浸背景请填写公开的 HTTP 或 HTTPS 图片链接") from None
    return value


def download_background_image(url):
    """有界下载用户明确添加的图片直链，并固定到已验证的公网地址。"""
    return _public_background_image(url, 15, BACKGROUND_IMAGE_LIMIT)


def save_immersive_image(value):
    url = validate_immersive_background(value)
    if not url or url.startswith("/covers/"):
        raise ValueError("请填写完整的 HTTP 或 HTTPS 图片直链")
    return save_uploaded_immersive_image(download_background_image(url))


def save_uploaded_immersive_image(raw, *, mime=None, extension=''):
    ext, size = validate_image(raw, mime=mime, extension=extension)
    name = "background_" + hashlib.sha256(raw).hexdigest() + ext
    with _lock:
        load_library()  # 下载期间档案损坏时也不能继续写入资源。
        ensure_dirs()
        store_media("covers", name, raw, touch=True)
    return {"url": "/covers/" + name, "width": size[0], "height": size[1], "bytes": len(raw)}


def save_uploaded_cover(raw, *, mime=None, extension=''):
    """保存本地选择的主封面；按内容命名，旧封面文件保留以支持撤销。"""
    _, size = validate_image(raw, mime=mime, extension=extension)
    with _lock:
        load_library()
        path, _ = store_cover_bytes(raw, 'local-upload')
    if not path:
        raise ImageFailure(IMAGE_ERRORS['storage'])
    return {"url": "/" + path.lstrip("/"), "width": size[0], "height": size[1], "bytes": len(raw)}


def add_images_to_zip(archive, lib):
    """打包档案引用的本地图片，相同资源只打包一次。"""
    paths = {key for item in lib.get("works", []) + lib.get("series", [])
             for key in item_media_references(item) if key.startswith("covers/")}
    for relative in sorted(paths, key=lambda key: (key.lower(), key)):
        path = find_media("covers", os.path.basename(relative))
        if path:
            archive.write(path, relative)


def item_media_references(item):
    paths = set()
    if not isinstance(item, dict):
        return paths
    values = [item.get("cover"), item.get("immersiveBackgroundUrl")]
    if isinstance(item.get("immersiveBackgroundUrls"), list):
        values.extend(item["immersiveBackgroundUrls"])
    for record in item.get("experiences") or []:
        if isinstance(record, dict) and isinstance(record.get("imageUrls"), list):
            values.extend(record["imageUrls"])
    if isinstance(item.get("bgm"), dict):
        values.append(item["bgm"].get("src"))
    for value in values:
        if not isinstance(value, str):
            continue
        try:
            url = urlparse(value.strip())
        except ValueError:
            continue
        path = unquote(url.path).lstrip("/")
        if not url.scheme and not url.netloc and re.fullmatch(r"(?:covers|audio)/[^/\\]+", path):
            paths.add(path)
    return paths


def media_references(lib):
    return {key.lower() for item in lib.get("works", []) + lib.get("series", [])
            for key in item_media_references(item)}


def experience_image_urls(raw):
    if not isinstance(raw, list) or len(raw) > 20:
        raise ValueError("每条经历最多添加 20 张图片")
    urls = []
    with _media_lock:
        for url in raw:
            if (not isinstance(url, str) or
                    not re.fullmatch(r"/covers/background_[a-f0-9]{64}\.(?:png|jpe?g|webp|gif)", url) or
                    not find_media("covers", os.path.basename(url))):
                raise ValueError("有配图无法在本地找到，请移除后重新上传")
            if url not in urls:
                urls.append(url)
    return urls


def media_directory(path):
    """Never scan or stage through a symbolic link or Windows junction."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise ValueError(f"无法安全使用目录：{os.path.basename(path)}")
    return True


MEDIA_ROOTS = {"covers": COVER_DIR, "audio": AUDIO_DIR}
MEDIA_CATEGORIES = (*CATEGORIES, "shared", "series")
MANAGED_MEDIA = {
    "covers": r"(?:[0-9a-f]{16}|background_[0-9a-f]{64})\.(?:jpe?g|png|webp|gif)",
    "audio": r"[0-9a-f]{64}\.mp3",
}


def media_filename(name):
    return bool(name and name not in (".", "..") and not re.search(r'[/\\:\x00-\x1f]', name)
                and not name.endswith((".", " ")))


def media_file_info(path):
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    if stat.S_ISREG(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400:
        return info
    return None


def find_media(kind, name):
    if not media_filename(name):
        return None
    root = MEDIA_ROOTS[kind]
    for bucket in ("", *MEDIA_CATEGORIES):
        folder = os.path.join(root, bucket) if bucket else root
        try:
            if not media_directory(folder):
                continue
        except ValueError:
            if not bucket:
                raise
            continue
        path = os.path.join(folder, name)
        if media_file_info(path):
            return path
    return None


def read_local_cover(name):
    with _media_lock:
        path = find_media('covers', name)
        if not path:
            raise FileNotFoundError(name)
        return Path(path).read_bytes()


def exchange_snapshot():
    with _lock:
        revision = library_revision()
        lib = fill_library_defaults(read_library_file(LIB_PATH))
        if revision != library_revision():
            raise provenance.Conflict('档案已变更，请重试')
        return lib, revision


_exchange = exchange_sync.Exchange(BASE_DIR, LIB_PATH, _lock, exchange_snapshot, VERSION)


def iter_media(kind):
    root = MEDIA_ROOTS[kind]
    if not media_directory(root):
        return
    for bucket in ("", *MEDIA_CATEGORIES):
        folder = os.path.join(root, bucket) if bucket else root
        try:
            if not media_directory(folder):
                continue
        except ValueError:
            continue
        with os.scandir(folder) as entries:
            for entry in entries:
                if media_filename(entry.name) and (info := media_file_info(entry.path)):
                    yield bucket, entry.name, entry.path, info


def store_media(kind, name, raw, *, replace=False, touch=False):
    if not media_filename(name):
        raise ValueError("素材文件名不合法")
    with _media_lock:
        existing = find_media(kind, name)
        if not existing or replace:
            path = existing or os.path.join(MEDIA_ROOTS[kind], name)
            if not existing and os.path.lexists(path):
                raise ValueError("素材位置已被占用")
            atomic_write_bytes(path, raw)
        elif touch:
            os.utime(existing, None)
        return existing is None


def series_media_keys(lib, ids):
    if not ids:
        return set()
    return {key for series in lib.get("series", []) if isinstance(series, dict) and series.get("id") in ids
            for key in item_media_references(series)}


def changed_media_keys(lib, before, after):
    """同时考虑解除绑定和新增绑定。成员分类变化也会影响系列素材的归属。"""
    old_keys = item_media_references(before)
    new_keys = item_media_references(after)
    old_links = {link.get("id") for link in before.get("seriesLinks") or [] if isinstance(link, dict)}
    new_links = {link.get("id") for link in after.get("seriesLinks") or [] if isinstance(link, dict)}
    if before.get("category") != after.get("category"):
        return old_keys | new_keys | series_media_keys(lib, old_links | new_links)
    return (old_keys ^ new_keys) | series_media_keys(lib, old_links ^ new_links)


def media_relocation_plan(lib, media_keys=None):
    # 共享文件的最终分类取决于所有引用者，只对本次涉及的文件查找磁盘路径。
    selected = None if media_keys is None else {os.path.normcase(key).replace("\\", "/") for key in media_keys}
    owners = {}
    series_categories = {}

    def add_owners(item, categories):
        for key in item_media_references(item):
            key = os.path.normcase(key).replace("\\", "/")
            if selected is None or key in selected:
                owners.setdefault(key, set()).update(categories)

    for work in lib.get("works", []):
        if not isinstance(work, dict):
            continue
        category = work.get("category")
        if not isinstance(category, str) or category not in CATEGORIES:
            category = "shared"
        add_owners(work, {category})
        for link in work.get("seriesLinks") or []:
            if isinstance(link, dict) and isinstance(link.get("id"), str):
                series_categories.setdefault(link["id"], set()).add(category)
    for series in lib.get("series", []):
        if not isinstance(series, dict):
            continue
        categories = series_categories.get(series.get("id")) or {"series"}
        add_owners(series, categories)
    plan = []
    missing = []
    for key, categories in sorted(owners.items()):
        kind, name = key.split("/", 1)
        bucket = next(iter(categories)) if len(categories) == 1 else "shared"
        source = find_media(kind, name)
        if source is None:
            missing.append(key)
            continue
        target = os.path.join(MEDIA_ROOTS[kind], bucket, name)
        if os.path.normcase(source) != os.path.normcase(target):
            plan.append((kind, name, source, target))
    return plan, missing


def relocate_media(plan_result):
    plan, missing = plan_result
    result = {"covers": 0, "audio": 0, "missing": missing, "skipped": []}
    for kind, name, source, target in plan:
        try:
            folder = os.path.dirname(target)
            if not media_directory(folder):
                os.mkdir(folder)
            if os.path.lexists(target):
                raise ValueError("目标素材已存在")
            # Same-volume rename keeps the original file intact if the move fails.
            os.rename(source, target)
            result[kind] += 1
        except (OSError, ValueError):
            result["skipped"].append(f"{kind}/{name}")
    return result


def backup_media_layout(plan):
    folder = os.path.join(BACKUP_DIR, "media-layout")
    if not media_directory(folder):
        os.mkdir(folder)
    name = f"素材整理前_{datetime.now():%Y%m%d-%H%M%S}_{uuid.uuid4().hex[:8]}.zip"
    path = os.path.join(folder, name)
    pending = path + ".tmp"
    try:
        with zipfile.ZipFile(pending, "x", zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
            archive.write(LIB_PATH, "library.json")
            for kind, filename, source, _ in plan:
                archive.write(source, f"{kind}/{filename}", compress_type=zipfile.ZIP_STORED)
        with zipfile.ZipFile(pending) as archive:
            if archive.testzip() is not None:
                raise ValueError("素材备份校验失败")
        os.rename(pending, path)
    finally:
        if os.path.exists(pending):
            os.remove(pending)
    return path


def scan_unused_media():
    # The settings list is capped; all restorable snapshots must protect their media.
    try:
        active = media_references(read_library_file(LIB_PATH))
    except (OSError, ValueError):
        raise ValueError("无法检查主档案，未移动任何文件") from None
    backups = set()
    for folder, label in BACKUP_KINDS.values():
        if not media_directory(folder):
            continue
        with os.scandir(folder) as entries:
            for entry in entries:
                if not entry.name.endswith(".json") or not entry.is_file():
                    continue
                try:
                    backups.update(media_references(read_library_file(entry.path)))
                except (OSError, ValueError):
                    raise ValueError(f"无法检查{label}「{entry.name}」，未移动任何文件") from None
    candidates = []
    counts = {"backupOnly": 0, "recent": 0}
    cutoff = time.time() - MEDIA_GRACE_SECONDS
    for kind, pattern in MANAGED_MEDIA.items():
        for bucket, name, _, info in iter_media(kind):
            if not re.fullmatch(pattern, name, re.IGNORECASE):
                continue
            key = f"{kind}/{name.lower()}"
            if key in active:
                continue
            if key in backups:
                counts["backupOnly"] += 1
            elif info.st_mtime > cutoff:
                counts["recent"] += 1
            else:
                candidates.append((kind, name, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino, bucket))
    candidates.sort()
    token = hashlib.sha256(json.dumps(candidates).encode("ascii")).hexdigest()
    return candidates, counts, token


def stage_unused_media(candidates):
    # A new batch keeps filenames and provenance without overwriting earlier batches.
    if not media_directory(MEDIA_STAGING_DIR):
        os.mkdir(MEDIA_STAGING_DIR)
    batch = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
    dest = os.path.join(MEDIA_STAGING_DIR, batch)
    os.mkdir(dest)
    moved = size = 0
    skipped = []
    for kind, name, length, mtime, ctime, inode, bucket in candidates:
        source = os.path.join(MEDIA_ROOTS[kind], bucket, name)
        try:
            info = os.lstat(source)
            actual = (info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino)
            if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400 or actual != (length, mtime, ctime, inode):
                skipped.append(name)
                continue
            target_folder = os.path.join(dest, kind, bucket)
            os.makedirs(target_folder, exist_ok=True)
            os.rename(source, os.path.join(target_folder, name))
            moved += 1
            size += length
        except OSError:
            skipped.append(name)
    return {"moved": moved, "bytes": size, "skipped": skipped, "folder": dest}


def apply_immersive_background(target, payload):
    if "immersiveBackgroundUrls" in payload or "immersiveBackgroundUrl" in payload:
        raw = payload.get("immersiveBackgroundUrls")
        if raw is None:
            raw = [payload.get("immersiveBackgroundUrl", "")]
        if not isinstance(raw, list) or len(raw) > 20:
            raise ValueError("沉浸背景最多添加 20 张图片")
        values = []
        for item in raw:
            value = validate_immersive_background(item)
            if value and value not in values:
                values.append(value)
        if values:
            target["immersiveBackgroundUrls"] = values
            target["immersiveBackgroundUrl"] = values[0]
        else:
            target.pop("immersiveBackgroundUrls", None)
            target.pop("immersiveBackgroundUrl", None)


# 桌面控制台按显示高度统计本地沉浸图。同一份图片可能绑定到多个作品或系列。
UPSCALE_GROUPS = (
    ("720p", "约 720p", "低于 900", 900, 1440),
    ("1080p", "约 1080p", "900–1259", 1260, 1440),
    ("1440p", "约 1440p", "1260–1799", 1800, 2160),
    ("2160p", "约 2160p", "1800–2399", 2400, 2160),
    ("higher", "更高分辨率", "2400 及以上", float("inf"), 2880),
)
UPSCALE_TARGETS = (1080, 1440, 2160, 2880)


def background_slots(item):
    urls = item.get("immersiveBackgroundUrls")
    return urls if isinstance(urls, list) else [item.get("immersiveBackgroundUrl")]


def gif_frame_status(raw):
    if len(raw) < 13:
        return "图片无法读取"

    def table_size(flags):
        return 3 * (2 << (flags & 7)) if flags & 128 else 0

    pos = 13 + table_size(raw[10])
    frames = 0
    while pos < len(raw):
        block = raw[pos]
        if block == 0x3b:
            return "" if frames else "图片无法读取"
        if block == 0x2c and pos + 10 < len(raw):
            frames += 1
            if frames > 1:
                return "动图"
            pos += 11 + table_size(raw[pos + 9])
        elif block == 0x21:
            pos += 2
        else:
            break
        while pos < len(raw) and raw[pos]:
            pos += 1 + raw[pos]
        pos += 1
    return "图片无法读取"


def upscale_metadata(raw):
    """Read orientation from the container's EXIF record, and identify animation before decoding."""
    ext = _image_ext(raw)
    exif = b""
    if ext == ".gif":
        return 1, gif_frame_status(raw)
    if ext == ".jpg":
        pos = 2
        while pos + 4 <= len(raw) and raw[pos] == 255:
            marker = raw[pos + 1]
            if marker in (0xda, 0xd9):
                break
            if marker == 255:
                pos += 1
                continue
            length = int.from_bytes(raw[pos + 2:pos + 4], "big")
            if length < 2:
                break
            if marker == 0xe1 and raw[pos + 4:pos + 10] == b"Exif\0\0":
                exif = raw[pos + 10:pos + 2 + length]
                break
            pos += 2 + length
    else:
        png = ext == ".png"
        pos = 8 if png else 12
        while pos + 8 <= len(raw):
            head = raw[pos:pos + 8]
            kind = head[4:] if png else head[:4]
            length = int.from_bytes(head[:4], "big") if png else int.from_bytes(head[4:], "little")
            if kind in (b"acTL", b"ANIM", b"ANMF"):
                return 1, "动图"
            if kind in (b"EXIF", b"eXIf"):
                exif = raw[pos + 8:pos + 8 + length].removeprefix(b"Exif\0\0")
            pos += 8 + length + (4 if png else length % 2)
    if len(exif) >= 8 and exif[:4] in (b"II*\0", b"MM\0*"):
        order = "little" if exif[:2] == b"II" else "big"
        offset = int.from_bytes(exif[4:8], order)
        count = int.from_bytes(exif[offset:offset + 2], order)
        for p in range(offset + 2, min(offset + 2 + count * 12, len(exif) - 11), 12):
            if int.from_bytes(exif[p:p + 2], order) == 274:
                value = int.from_bytes(exif[p + 8:p + 10], order)
                if 1 <= value <= 8:
                    return value, ""
    return 1, ""


@functools.lru_cache(maxsize=2048)
def upscale_file_info(path, size, mtime, ctime):
    # The file identity in the cache key also catches older archives edited in place.
    if size > BACKGROUND_IMAGE_LIMIT:
        return None, "超过 20 MB"
    raw = Path(path).read_bytes()
    dimensions = _image_size(raw)
    if not dimensions:
        return None, "图片无法读取"
    orientation, reason = upscale_metadata(raw)
    if reason:
        return None, reason
    w, h = dimensions
    return (hashlib.sha256(raw).hexdigest(), w, h, orientation), ""


def upscale_source(name):
    with _media_lock:
        path = find_media("covers", name)
        if not path:
            return None, "文件缺失"
        st = os.stat(path)
        return upscale_file_info(path, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def upscale_inventory():
    with _lock:
        lib = load_library()
    owners = {}
    for collection in ("works", "series"):
        for item in lib[collection]:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                continue
            for url in background_slots(item):
                if isinstance(url, str) and url.strip():
                    owners.setdefault(url.strip().lstrip("/"), []).append(
                        (collection, item["id"], item.get("title") or item.get("name") or item["id"]))
    rows, excluded = {}, {}
    for url, uses in owners.items():
        info, reason = None, "外链"
        if url.startswith("covers/"):
            try:
                info, reason = upscale_source(url[7:])
            except (ValueError, OSError):
                reason = "图片无法读取"
        if not info:
            excluded[reason] = excluded.get(reason, 0) + 1
            continue
        digest, w, h, orientation = info
        height = w if orientation >= 5 else h
        group = next(g[0] for g in UPSCALE_GROUPS if height < g[3])
        row = rows.setdefault(digest, dict(digest=digest, width=w, height=h, orientation=orientation,
                                          displayHeight=height, group=group, uses={}, title=uses[0][2]))
        row["uses"][url] = sorted({(kind, key) for kind, key, _ in uses})
    groups = []
    for key, label, span, _, recommended in UPSCALE_GROUPS:
        members = sorted((r for r in rows.values() if r["group"] == key), key=lambda r: r["digest"])
        selection = [(r["digest"], r["uses"]) for r in members]
        groups.append(dict(id=key, label=label, span=span, recommended=recommended, count=len(members),
                           eligible={str(t): sum(r["displayHeight"] < t for r in members) for t in UPSCALE_TARGETS},
                           token=hashlib.sha256(json.dumps(selection, sort_keys=True).encode()).hexdigest()))
    return {"groups": groups, "excluded": excluded}, rows


# The five upstream Git blobs match the Windows 2.15.0 release byte-for-byte.
UPSCALE_REV = "4f39acfc6f88260d105920a64deff8431d5e1544"
UPSCALE_FILES = {
    "bin/upscayl-bin.exe": (6467072, "704fd622984220c8c646a8dff4c7eba1cc62fbb8c47383996f38571f76b73fbf"),
    "bin/vcomp140.dll": (196688, "d49b394de1154176b39611c37c669ebff50aa5a818dbd5ff3d2214a299368ddd"),
    "bin/vcomp140d.dll": (223344, "879ff638ac1c12a436ad794fb4bbbaf06ac4b43a980ebe5509f56acde2f3e5ab"),
    "models/upscayl-lite-4x.bin": (2435272, "85ee266b632a765a725425ba6a5620c088c8aa2939a03063b2d83b3462724cc1"),
    "models/upscayl-lite-4x.param": (5019, "22174924330297357434ad21ed0af7f4b820008d2a502b492754d130d4142714"),
}


def upscale_component():
    return Path(BASE_DIR) / ".pea-control" / "upscayl-2.15.0"


def upscale_locations():
    yield upscale_component()
    yield Path(BASE_DIR).parent / "Upscayl" / "resources"
    for var, sub in (("ProgramFiles", "Upscayl"), ("LOCALAPPDATA", "Programs/Upscayl"),
                     ("LOCALAPPDATA", "Upscayl")):
        if os.environ.get(var):
            yield Path(os.environ[var]) / sub / "resources"


def has_upscale_files(folder):
    return all((folder / name).is_file() for name in UPSCALE_FILES)


def fetch_upscale_file(name, size, checksum):
    relative = "resources/" + ("win/" if name.startswith("bin/") else "") + name
    urls = (f"https://raw.githubusercontent.com/upscayl/upscayl/{UPSCALE_REV}/{relative}",
            f"https://cdn.jsdelivr.net/gh/upscayl/upscayl@{UPSCALE_REV}/{relative}")
    for url in urls:
        try:
            with update_release.open_release(url, {urlparse(url).hostname}) as response:
                raw = response.read(size + 1)
            if len(raw) == size and hashlib.sha256(raw).hexdigest() == checksum:
                return raw
        except (OSError, update_release.UpdateError):
            pass
    raise ValueError(f"{name} 下载或校验失败。可重试，或选择本机 Upscayl 2.15.0 目录。")


def prepare_upscale_component(folder, download, report, check):
    dest = upscale_component()
    if folder:
        selected = Path(folder)
        if not selected.is_absolute() or selected.drive.startswith("\\\\"):
            raise ValueError("请选择本机磁盘上的 Upscayl 目录")
        candidates = [selected, selected / "resources"]
    else:
        candidates = list(upscale_locations())
    sources = [p for p in candidates if has_upscale_files(p)]
    if not sources and not download:
        raise ValueError("未找到完整组件，请点「一键安装组件」或选择 Upscayl 2.15.0 目录")
    dest.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix="upscayl-install-") as temp:
        pending = Path(temp)
        for name, (size, checksum) in UPSCALE_FILES.items():
            check()
            raw = None
            for source in sources:
                path = source / name
                if path.stat().st_size == size and update_release.digest_file(path) == checksum:
                    if source == dest:
                        break
                    raw = path.read_bytes()
                    break
            else:
                if not download:
                    raise ValueError("组件与 Upscayl 2.15.0 不匹配，请一键安装兼容版本")
                report("正在下载 " + name.split("/")[-1])
                raw = fetch_upscale_file(name, size, checksum)
            if raw is not None:
                if len(raw) != size or hashlib.sha256(raw).hexdigest() != checksum:
                    raise ValueError("组件文件已改变，请重试")
                path = pending / name
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(raw)
        check()
        for name in UPSCALE_FILES:
            if (pending / name).exists():
                path = dest / name
                path.parent.mkdir(parents=True, exist_ok=True)
                os.replace(pending / name, path)
    return dest


class UpscaleCancelled(Exception):
    pass


def run_upscale_process(args, cwd, check, timeout):
    with subprocess.Popen(args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        deadline = time.monotonic() + timeout
        try:
            while True:
                check()
                try:
                    output = proc.communicate(timeout=0.4)[0]
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= deadline:
                        raise ValueError("图片处理超时，请检查显卡驱动或选用较低的目标高度")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
    if proc.returncode:
        log_event("upscale", "process", "fail", output.decode("utf-8", "replace")[-1600:], logging.WARNING)
        raise ValueError("图像处理失败，请检查图片和支持 Vulkan 的显卡驱动。详情见日志。")


def render_upscale(component, stage, raw, row, target, check):
    w, h, rotation = row["width"], row["height"], row["orientation"]
    display_w, display_h = (h, w) if rotation >= 5 else (w, h)
    width = max(1, (display_w * target + display_h // 2) // display_h)
    ext = _image_ext(raw)
    source = "input" + ext
    (stage / source).write_bytes(raw)
    intermediate = stage / "ai.png"
    current_height = display_h
    while current_height < target:
        scale = "2" if target <= 2 * current_height else "4"
        run_upscale_process([str(component / "bin/upscayl-bin.exe"), "-i", source, "-o", intermediate.name,
                             "-m", str(component / "models"), "-n", "upscayl-lite-4x", "-z", "4",
                             "-s", scale, "-j", "1:1:1", "-f", "png"], stage, check, 600)
        if not intermediate.is_file():
            raise ValueError("引擎没有生成图片，请检查显卡的 Vulkan 驱动和显存")
        with intermediate.open("rb") as stream:
            size = _image_size(stream.read(32))
        if not size or size[0] * h != size[1] * w:
            raise ValueError("引擎输出的宽高比异常")
        next_height = size[0] if rotation >= 5 else size[1]
        if next_height <= current_height:
            raise ValueError("引擎没有放大图片")
        current_height = next_height
        if current_height < target:
            source = "pass.png"
            intermediate.replace(stage / source)
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = Path(__file__).resolve().with_name("desktop.ps1")
    fmt = "jpg" if ext == ".jpg" else "png"
    run_upscale_process([str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                         "-File", str(script), "-FinishUpscale", "-OriginalWidth", str(w), "-OriginalHeight", str(h),
                         "-ResultWidth", str(width), "-ResultHeight", str(target), "-Orientation", str(rotation),
                         "-ResultFormat", fmt], stage, check, 120)
    path = stage / ("result." + fmt)
    if path.stat().st_size > BACKGROUND_IMAGE_LIMIT:
        raise ValueError("成图超过档案单张 20 MB 限制，请选择较低的目标高度")
    result = path.read_bytes()
    if _image_size(result) != (width, target) or _image_ext(result) != "." + fmt:
        raise ValueError("成图尺寸或格式未通过校验")
    return result, "." + fmt


def probe_upscale(component, check):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    w, h = 37, 23
    pixels = b"".join(b"\0" + bytes(channel for x in range(w) for channel in (x * 6, y * 10, 95))
                      for y in range(h))
    raw = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))
    with tempfile.TemporaryDirectory(prefix="pea-gpu-") as temp:
        render_upscale(component, Path(temp), raw, dict(width=w, height=h, orientation=1), 43, check)


def commit_upscale(prepared):
    replacements = {}
    with _lock, _media_lock:
        lib = load_library()
        for row, path, name in prepared:
            for url, owners in row["uses"].items():
                current, _ = upscale_source(url[7:])
                if current and current[0] == row["digest"]:
                    for owner in owners:
                        replacements.setdefault(owner, {})[url] = (row["digest"], path, name)
        used, bindings = {}, 0
        media_keys = set()
        for collection in ("works", "series"):
            for item in lib[collection]:
                changes = replacements.get((collection, item.get("id"))) if isinstance(item, dict) else None
                if not changes:
                    continue
                slots = list(background_slots(item))
                changed = False
                for i, value in enumerate(slots):
                    match = changes.get(value.strip().lstrip("/")) if isinstance(value, str) else None
                    if match:
                        digest, path, name = match
                        media_keys.update((value.strip().lstrip("/"), "covers/" + name))
                        slots[i] = "/covers/" + name
                        used[digest] = (path, name)
                        bindings += 1
                        changed = True
                if changed:
                    # Replace the slots in their current order, including in legacy single-image records.
                    item["immersiveBackgroundUrls"] = slots
                    item["immersiveBackgroundUrl"] = slots[0]
        if used:
            with pending_snapshot(lib, library_revision()):
                for path, name in used.values():
                    store_media("covers", name, path.read_bytes(), touch=True)
                save_library(lib, snapshot=False, media_keys=media_keys)
    return len(used), bindings


def upscale_failure(exc, phase, operation):
    # 上游输出、组件目录和异常原文只能进脱敏日志。只向报告提供固定提示。
    if isinstance(exc, OSError) or phase == "committing":
        return "本地数据问题", "图片或档案读写失败。", "检查磁盘空间和文件权限，刷新分组后重试。"
    if str(exc) in ("原图已变更或移除", "这组图片已有变化，请刷新后重新选择", "这组没有低于目标高度的图片"):
        return "版本变化", "这组图片已有变化，当前选择已失效。", "刷新分组，重新核对图片和目标高度。"
    if phase == "preparing" and operation == "install":
        return "组件安装失败", "高清化组件未能下载或通过校验。", "检查网络后重试，或选择本机的 Upscayl 2.15.0 目录。"
    if phase == "preparing":
        return "组件检测失败", "未找到完整、兼容的高清化组件。", "重新安装组件，或选择本机的 Upscayl 2.15.0 目录。"
    if "超时" in str(exc):
        return "高清化失败", "处理图片超时。", "尝试较低的目标高度，并检查显卡驱动。"
    if "20 MB" in str(exc):
        return "高清化失败", "成图超过单张 20 MB 的限制。", "选择较低的目标高度后重试。"
    if phase == "checking":
        return "组件检测失败", "显卡试跑或成图校验失败。", "检查 Vulkan 显卡驱动和显存，再检测此电脑。"
    if phase == "scanning":
        return "本地数据问题", "无法读取当前图片分组。", "检查档案和图片文件，刷新分组后重试。"
    return "高清化失败", "图片放大或成图校验失败。", "检查原图是否可打开，检测显卡后尝试较低的目标高度。"


class UpscaleJobs:
    def __init__(self):
        self.lock = threading.Lock()
        self.cancel = threading.Event()
        self.thread = None
        self.closing = False
        self.tested = False
        self.state = {"phase": "idle", "active": False, "message": "", "issues": []}

    def status(self):
        with self.lock:
            return {**self.state, "tested": self.tested, "present": any(has_upscale_files(p) for p in upscale_locations())}

    def publish(self, **changes):
        with self.lock:
            self.state.update(changes)

    def check(self):
        if self.cancel.is_set():
            raise UpscaleCancelled()

    def stop(self, closing=False):
        with self.lock:
            self.closing |= closing
            if self.state["phase"] != "committing":
                self.cancel.set()
            thread = self.thread
        if closing and thread:
            thread.join()

    def start(self, operation, body):
        if os.name != "nt":
            raise ValueError("高清化组件目前支持 Windows")
        if operation == "start" and (body.get("group") not in [g[0] for g in UPSCALE_GROUPS]
                                     or type(body.get("height")) is not int or body["height"] not in UPSCALE_TARGETS
                                     or not isinstance(body.get("token"), str)):
            raise ValueError("请刷新分组并选择目标高度")
        folder = body.get("folder", "")
        if not isinstance(folder, str) or len(folder) > 1024:
            raise ValueError("组件目录无效")
        with self.lock:
            if self.closing or self.state["active"]:
                raise ValueError("已有任务正在运行，请稍候")
            self.cancel.clear()
            scanning = operation == "start"
            self.state = dict(phase="scanning" if scanning else "preparing", active=True,
                              jobId=uuid.uuid4().hex[:12], operation=operation, target=body.get("height") if scanning else None,
                              message="正在核对图片分组…" if scanning else "正在检查组件…", done=0, total=0, issues=[])
            self.thread = threading.Thread(target=self.run, args=(operation, body), name="upscale")
            self.thread.start()

    def failure(self, exc, operation, row=None, index=None):
        log_event("upscale", operation, "fail", str(exc), logging.WARNING)
        with self.lock:
            phase = self.state["phase"]
            batch = self.state.get("jobId", "未分配")
        category, reason, suggestion = upscale_failure(exc, phase, operation)
        action = {"install": "安装高清化组件", "detect": "检测显卡", "start": "大图高清化"}[operation]
        title, record = "整批", "保存图片及绑定" if phase == "committing" else "准备任务"
        if row:
            title = exchange_reports.report_label(row["title"]) or "未命名作品"
            record = f"第 {index} 张 · {row['width']} × {row['height']} · 图片 {row['digest'][:12]}"
        report = dict(time=datetime.now().astimezone().isoformat(timespec="seconds"), version=VERSION,
                      batch=batch, receipt="不适用", category=category, title=title, record=record,
                      operation=action, reason=reason, suggestion=suggestion, owner=exchange_reports.LOCAL)
        self.publish(report=report, issues=[f"{title} · {record} · {reason}"])
        return reason

    def run(self, operation, body):
        try:
            rows = []
            if operation == "start":
                self.publish(phase="scanning", message="正在核对图片分组…")
                catalog, inventory = upscale_inventory()
                group = next(g for g in catalog["groups"] if g["id"] == body["group"])
                if group["token"] != body["token"]:
                    raise ValueError("这组图片已有变化，请刷新后重新选择")
                rows = [r for r in inventory.values() if r["group"] == body["group"] and r["displayHeight"] < body["height"]]
                if not rows:
                    raise ValueError("这组没有低于目标高度的图片")
            self.check()
            self.publish(phase="preparing", total=len(rows), message="正在检查组件…")
            component = prepare_upscale_component(body.get("folder"), operation == "install",
                                                  lambda msg: self.publish(message=msg), self.check)
            if operation != "start" or not self.tested:
                self.publish(phase="checking", message="正在用测试图检测显卡和成图尺寸…")
                self.tested = False
                probe_upscale(component, self.check)
                self.tested = True
            if operation == "start":
                message = self.batch(component, rows, body["height"])
            else:
                message = "组件就绪，显卡试跑和尺寸校验已通过。"
            with self.lock:
                phase = "failed" if self.state["issues"] else "finished"
                self.state.update(phase=phase, active=False, message=message)
        except UpscaleCancelled:
            self.publish(phase="cancelled", active=False, message="本批已取消，档案保留原图。")
        except Exception as exc:
            reason = self.failure(exc, operation)
            self.publish(phase="failed", active=False, message=reason)

    def batch(self, component, rows, height):
        prepared = []
        failed = 0
        with tempfile.TemporaryDirectory(prefix="pea-upscale-") as temp:
            root = Path(temp)
            for i, row in enumerate(rows):
                self.check()
                title = exchange_reports.report_label(row["title"]) or "未命名作品"
                self.publish(phase="running", total=len(rows), done=i, current=i + 1, title=title,
                             message=f"正在处理第 {i + 1} 张 · {title}")
                try:
                    raw = None
                    with _media_lock:
                        for url in row["uses"]:
                            path = find_media("covers", url[7:])
                            if path:
                                candidate = Path(path).read_bytes()
                                if hashlib.sha256(candidate).hexdigest() == row["digest"]:
                                    raw = candidate
                                    break
                    if raw is None:
                        raise ValueError("原图已变更或移除")
                    with tempfile.TemporaryDirectory(dir=root) as stage:
                        output, ext = render_upscale(component, Path(stage), raw, row, height, self.check)
                    name = "background_" + hashlib.sha256(output).hexdigest() + ext
                    path = root / name
                    path.write_bytes(output)
                    prepared.append((row, path, name))
                except UpscaleCancelled:
                    raise
                except Exception as exc:
                    self.failure(exc, "start", row, i + 1)
                    failed = 1
                    break
            with self.lock:
                self.check()
                self.state.update(phase="committing", done=len(prepared), message="正在保存并更新轮播绑定…")
            saved, bindings = commit_upscale(prepared) if prepared else (0, 0)
        skipped = len(prepared) - saved
        self.publish(saved=saved, bindings=bindings, skipped=skipped)
        return f"已高清化 {saved} 张，更新 {bindings} 处绑定。绑定变更跳过 {skipped} 张，失败 {failed} 张。"


def validate_bgm(value):
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("背景音乐配置格式不正确")
    src, title, artist = value.get("src", ""), value.get("title", ""), value.get("artist", "")
    if (not isinstance(src, str) or not isinstance(title, str) or not isinstance(artist, str)
            or len(title) > 200 or len(artist) > 200):
        raise ValueError("背景音乐链接、曲名或演唱者格式不正确（曲名和演唱者各最多 200 字）")
    src = src.strip()
    if not src:
        return None
    if not re.fullmatch(r"/audio/[a-f0-9]{64}\.mp3", src):
        try:
            parsed = urlparse(src)
            valid = parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password and parsed.port != 0
        except ValueError:
            valid = False
        if not valid or len(src) > 4096 or re.search(r"[\s\x00-\x1f\x7f]", src):
            raise ValueError("背景音乐请使用本地导入的 MP3 或完整的 HTTPS 音频直链")
    return {"src": src, "title": title.strip() or "背景音乐", "artist": artist.strip()}


def apply_bgm(target, payload):
    if "bgm" in payload:
        value = validate_bgm(payload["bgm"])
        if value:
            target["bgm"] = value
        else:
            target.pop("bgm", None)


def is_mp3(raw):
    return is_mp3_stream(io.BytesIO(raw), len(raw))


def is_mp3_stream(source, size):
    """识别 ID3 后的 MPEG 音频帧头；实际解码由浏览器完成。"""
    if not 0 < size <= AUDIO_LIMIT:
        return False
    header = source.read(10)
    start = 0
    if header[:3] == b"ID3":
        if len(header) < 10 or any(n > 127 for n in header[6:10]):
            return False
        start = 10 + sum(n << shift for n, shift in zip(header[6:10], (21, 14, 7, 0)))
    if start >= size:
        return False
    source.seek(start)
    raw = source.read(65536 + 3)
    for i in range(len(raw) - 3):
        a, b, c = raw[i:i + 3]
        if a == 255 and b & 224 == 224 and (b >> 3) & 3 != 1 and (b >> 1) & 3 == 1 and (c >> 4) not in (0, 15) and (c >> 2) & 3 != 3:
            return True
    return False


def add_audio_to_zip(archive, lib):
    names = {
        (item.get("bgm") or {}).get("src", "").rsplit("/", 1)[-1]
        for item in lib.get("works", []) + lib.get("series", [])
        if isinstance(item.get("bgm"), dict) and (item["bgm"].get("src") or "").startswith("/audio/")}
    for name in sorted(names):
        if re.fullmatch(r"[a-f0-9]{64}\.mp3", name):
            path = find_media("audio", name)
            if path:
                archive.write(path, "audio/" + name)


# ---------------------------------------------------------------- TMDB 剪贴板导入
TMDB_JSON_LIMIT = 120000
TMDB_IMPORT_MODES = ("merge", "overwrite")
TMDB_DETAIL_RE = re.compile(
    r"^https://(?:www\.)?themoviedb\.org/(movie|tv)/(\d+)(?:-[^/?#]*)?/?(?:\?language=zh-CN)?$",
    re.I,
)
TMDB_IMAGE_HOSTS = ("image.tmdb.org", "media.themoviedb.org")
TMDB_INFOBOX_KEYS = {
    "条目类型", "首播日期", "上映日期", "国家/地区", "集数", "时长",
    "IMDb ID", "TMDB ID", "评分", "评分人数",
}


def _tmdb_text(value, max_len, label, required=False):
    """校验剪贴板里的文本字段，去掉 HTML 并限制长度。"""
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValueError(f"{label}必须是文本")
    value = strip_html(value).strip()
    if len(value) > max_len:
        raise ValueError(f"{label}过长（最多 {max_len} 字）")
    if required and not value:
        raise ValueError(f"{label}不能为空")
    return value


def _tmdb_detail_info(url):
    """只接受 TMDB 的电影、整剧或分季详情页，返回规范化地址。"""
    raw = str(url or "").strip()
    if not raw:
        raise ValueError("缺少 TMDB 来源地址")
    if len(raw) > 500:
        raise ValueError("TMDB 来源地址过长")
    season = re.fullmatch(r"https://(?:www\.)?themoviedb\.org/tv/([1-9][0-9]{0,11})/season/"
                          r"(0|[1-9][0-9]{0,5})/?(?:\?language=zh-CN)?", raw)
    if season:
        identity = ":".join(season.groups())
        return "season", identity, "https://www.themoviedb.org/" + tmdb_api.season_path(identity)
    m = TMDB_DETAIL_RE.fullmatch(raw)
    if not m:
        raise ValueError("来源地址不是合法的 TMDB movie/tv 详情页")
    kind = m.group(1).lower()
    tid = m.group(2)
    if not tid.isdigit() or int(tid) <= 0:
        raise ValueError("TMDB 数字 ID 不合法")
    canonical = f"https://www.themoviedb.org/{kind}/{tid}?language=zh-CN"
    return kind, tid, canonical


def _tmdb_cover_url(value):
    """封面只允许 TMDB 官方图片域名，避免粘贴内容把服务端变成任意 URL 下载器。"""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("封面地址必须是文本")
    raw = value.strip()
    if not raw:
        return ""
    if len(raw) > 800:
        raise ValueError("封面地址过长")
    try:
        u = urlparse(raw)
    except Exception:
        raise ValueError("封面地址不合法")
    if u.scheme != "https" or (u.hostname or "").lower() not in TMDB_IMAGE_HOSTS:
        raise ValueError("封面必须来自 TMDB 官方图片域名")
    if not u.path.startswith("/t/p/") or u.query or u.fragment:
        raise ValueError("封面地址不是 TMDB 图片路径")
    return raw


def _tmdb_string_list(value, max_items, max_len, label):
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{label}必须是列表")
    if len(value) > max_items:
        raise ValueError(f"{label}条目过多")
    out = []
    for item in value:
        text = _tmdb_text(item, max_len, label)
        if text and text not in out:
            out.append(text)
    return out


def _tmdb_creators(value):
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("创作者必须是列表")
    if len(value) > 60:
        raise ValueError("创作者条目过多")
    out = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("创作者条目结构不正确")
        role = _tmdb_text(item.get("role"), 20, "创作者角色") or "创作者"
        name = _tmdb_text(item.get("name"), 200, "创作者姓名", required=True)
        if any(c.get("role") == role and c.get("name") == name for c in out):
            continue
        out.append({"role": role, "name": name})
    return out


def _tmdb_infobox(value):
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("infobox 必须是列表")
    if len(value) > 80:
        raise ValueError("infobox 条目过多")
    out = []
    keys = set()
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("infobox 条目结构不正确")
        key = _tmdb_text(item.get("key"), 30, "infobox 键")
        val = _tmdb_text(item.get("value"), 2000, "infobox 值")
        if not key or not val:
            continue
        if key not in TMDB_INFOBOX_KEYS:
            continue
        if key in keys:
            continue
        keys.add(key)
        out.append({"key": key, "value": val})
    return out


def _tmdb_rating_ref(value):
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError("TMDB 评分格式不正确")
    try:
        score = float(value)
    except (TypeError, ValueError):
        raise ValueError("TMDB 评分格式不正确")
    if not 0 <= score <= 10:
        raise ValueError("TMDB 评分超出范围")
    return round(score, 1)


def validate_tmdb_payload(raw):
    """解析并校验 Bookmarklet 输出，返回干净、可保存的 TMDB 草稿。"""
    if isinstance(raw, dict):
        obj = raw
        try:
            size = len(json.dumps(obj, ensure_ascii=False))
        except Exception:
            size = TMDB_JSON_LIMIT + 1
        if size > TMDB_JSON_LIMIT:
            raise ValueError("粘贴内容过长")
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise ValueError("请先粘贴 TMDB JSON")
        if len(text) > TMDB_JSON_LIMIT:
            raise ValueError("粘贴内容过长")
        try:
            obj = json.loads(text)
        except Exception:
            raise ValueError("JSON 格式不正确")
    else:
        raise ValueError("粘贴内容必须是 JSON 文本")
    if not isinstance(obj, dict):
        raise ValueError("JSON 顶层必须是对象")

    src = obj.get("source")
    if not isinstance(src, dict):
        raise ValueError("缺少 source 对象")
    name = str(src.get("name") or "").strip()
    if name != "tmdb":
        raise ValueError("source.name 必须是 tmdb")
    kind, tid, canonical = _tmdb_detail_info(src.get("url"))
    src_kind = str(src.get("type") or "").strip().lower()
    src_id = str(src.get("id") or "").strip()
    if src_kind and src_kind != kind:
        raise ValueError("source.type 与来源 URL 不一致")
    if src_id and src_id != tid:
        raise ValueError("source.id 与来源 URL 不一致")

    category = obj.get("category")
    if category and category != "movie":
        raise ValueError("TMDB 资料只能导入影视剧分类")

    title = _tmdb_text(obj.get("title"), 200, "标题", required=True)
    original_title = _tmdb_text(obj.get("originalTitle"), 200, "原始标题")
    year = str(obj.get("year") or "").strip()
    if year and not re.fullmatch(r"(19|20)\d{2}", year):
        raise ValueError("年份格式不正确")
    aliases = _tmdb_string_list(obj.get("aliases"), 20, 200, "别名")
    tags = _tmdb_string_list(obj.get("tags"), 40, 40, "标签")
    summary = _tmdb_text(obj.get("summary"), 20000, "简介")
    creators = _tmdb_creators(obj.get("creators"))
    infobox = _tmdb_infobox(obj.get("infobox"))
    cover_url = _tmdb_cover_url(obj.get("coverUrl"))
    rating_ref = _tmdb_rating_ref(obj.get("ratingRef"))
    rating_meta = bookmark_rating_meta("TMDB", obj, infobox) if rating_ref is not None else {}

    return {
        "category": "movie",
        "title": title,
        "originalTitle": original_title,
        "aliases": aliases,
        "year": year,
        "tags": tags,
        "summary": summary,
        "creators": creators,
        "infobox": infobox,
        "source": {
            "name": "tmdb",
            "label": "TMDB",
            "type": kind,
            "id": tid,
            "url": canonical,
        },
        "coverUrl": cover_url,
        "previewUrl": image_proxy_url(cover_url) if cover_url else "",
        "coverReferer": canonical,
        # TMDB 图片在部分网络下直连超时，保存时允许先走本机代理再回退直连。
        "coverProxy": True,
        "ratingRef": rating_ref,
        "ratingMeta": rating_meta,
    }


# API 资料在本机短暂保存。预览和导入只认服务端取得的快照，不信任表单回传的来源标记。
_tmdb_candidates = {}
_tmdb_candidate_lock = threading.Lock()
_tmdb_generation = 0


def configure_tmdb(body):
    global _tmdb_generation
    with _tmdb_candidate_lock:
        _tmdb_client.configure(body)
        _tmdb_generation += 1
        _tmdb_candidates.clear()


def remember_tmdb(draft, generation):
    key = uuid.uuid4().hex
    with _tmdb_candidate_lock:
        if generation != _tmdb_generation:
            raise ValueError("TMDB 配置已变更，请重新获取资料")
        while len(_tmdb_candidates) >= 64:
            del _tmdb_candidates[next(iter(_tmdb_candidates))]
        _tmdb_candidates[key] = (time.monotonic() + 900, draft)
    return key


def tmdb_request(body):
    raw = body.get("json")
    key = body.get("apiPreviewId") or (raw.get("apiPreviewId") if isinstance(raw, dict) else None)
    if not key:
        return raw, "bookmark"
    with _tmdb_candidate_lock:
        stamp, draft = _tmdb_candidates.get(str(key), (0, None))
    if time.monotonic() >= stamp:
        raise ValueError("TMDB 候选已过期，请重新获取资料")
    return draft, "api"


def _tmdb_work_identity(work):
    identity = provenance.active_identity(work, "tmdb")
    if identity:
        return identity
    src = (work or {}).get("source")
    if not isinstance(src, dict) or src.get("name") != "tmdb":
        return None
    kind = str(src.get("type") or "").strip().lower()
    tid = str(src.get("id") or "").strip()
    if kind not in ("movie", "tv") or not tid.isdigit():
        try:
            kind, tid, _ = _tmdb_detail_info(src.get("url"))
        except ValueError:
            return None
    return kind, tid.lstrip("0") or "0"


def _tmdb_work_brief(work):
    if not work:
        return None
    return {
        "id": work.get("id"),
        "title": work.get("title") or "",
        "year": work.get("year") or "",
        "category": work.get("category") or "",
        "source": {
            "name": (work.get("source") or {}).get("name") or "",
            "label": (work.get("source") or {}).get("label") or "",
            "type": (work.get("source") or {}).get("type") or "",
            "id": (work.get("source") or {}).get("id") or "",
        },
        "coverUrl": cover_url(work),
    }


def _tmdb_norm_title(value):
    return re.sub(r"\W+", "", str(value or "")).lower()


def _tmdb_find_targets(lib, draft, target_id=None):
    works = lib.get("works") or []
    target = None
    if target_id:
        target = next((w for w in works if str(w.get("id")) == str(target_id)), None)
        if not target:
            raise ValueError("要导入的作品不存在")
        if target.get("category") != "movie":
            raise ValueError("只能向影视剧作品导入 TMDB 资料")
    identity = _tmdb_work_identity(draft)
    matches = [w for w in works if _tmdb_work_identity(w) == identity]
    match = next((w for w in matches if w is not target), None)
    if not match and matches:
        match = matches[0]
    if not target and len(matches) > 1:
        raise ValueError("多个作品绑定了相同的 TMDB 条目，请先在作品库中核对来源")
    title_matches = []
    norm = _tmdb_norm_title(draft["title"])
    if norm:
        for w in works:
            if w.get("category") != "movie":
                continue
            if _tmdb_norm_title(w.get("title")) != norm:
                continue
            if _tmdb_work_identity(w) == identity:
                continue
            title_matches.append(w)
            if len(title_matches) >= 5:
                break
    return target, match, title_matches


def _tmdb_binding(target, match, draft):
    if target and match and match is not target:
        return {"conflict": f"该 TMDB 条目已绑定《{match.get('title') or '未命名'}》，请前往已有作品更新。"}
    current = _tmdb_work_identity(target)
    incoming = _tmdb_work_identity(draft)
    if current and current != incoming:
        return {"change": {"from": "/".join(current), "to": "/".join(incoming)}}
    return {}


def _tmdb_preview_response(lib, draft, target_id=None):
    target, match, title_matches = _tmdb_find_targets(lib, draft, target_id)
    binding = _tmdb_binding(target, match, draft)
    warnings = []
    if "conflict" in binding:
        warnings.append(binding["conflict"])
    elif "change" in binding:
        change = binding["change"]
        warnings.append(f"当前绑定 {change['from']}，新资料为 {change['to']}。更换绑定需要确认覆盖。")
    elif target and not _tmdb_work_identity(target):
        if (target.get("source") or {}).get("name") in (None, "", "manual"):
            warnings.append("导入后将为当前作品绑定此 TMDB 条目。")
        else:
            warnings.append("仅补空字段会保留原来源，覆盖资料会将来源更换为 TMDB。")
    elif match and not target:
        warnings.append("库中已有相同 TMDB 条目，确认后会更新该作品，不会新建重复条目。")
    if title_matches and not target and not match:
        warnings.append("存在同名但 TMDB ID 不同的作品；本次不会按标题合并，会新建独立条目。")
    action = "conflict" if "conflict" in binding else "update" if (target or match) else "create"
    return {
        **binding,
        "draft": draft,
        "identity": {"type": draft["source"]["type"], "id": draft["source"]["id"]},
        "target": _tmdb_work_brief(target),
        "match": _tmdb_work_brief(match),
        "titleMatches": [_tmdb_work_brief(w) for w in title_matches],
        "action": action,
        "warnings": warnings,
    }


def tmdb_seasons(lib, expansion, *, apply=False):
    """按强身份复用成员。已有作品只补关联，不覆盖个人字段或资料。"""
    group = expansion["series"]
    groups = [s for s in lib["series"] if _tmdb_work_identity(s) == _tmdb_work_identity(group)]
    if len(groups) > 1 or (not groups and any(s.get("name") == group["name"] for s in lib["series"])):
        raise provenance.Conflict("系列重名或绑定不唯一，请先人工核对")
    series = groups[0] if groups else None
    rows, order = [], []
    changed = False
    for draft in expansion["works"]:
        preview = _tmdb_preview_response(lib, draft)
        match = preview["match"]
        reason = "匹配已有季，保留原资料" if match else "新增"
        conflict = not match and preview["titleMatches"]
        rows.append({"title": draft["title"], "year": draft["year"], "identity": draft["source"]["id"],
                     "episodes": next((i["value"] for i in draft["infobox"] if i["key"] == "集数"), "—"),
                     "match": match, "reason": "同名待核对，跳过" if conflict else reason})
        if not apply or conflict:
            continue
        if not series:
            series = normalize_series({**group, "memberOrder": []})
            lib["series"].append(series)
            changed = True
        link = dict(draft["seriesLinks"][0], id=series["id"])
        if match:
            work = next(w for w in lib["works"] if w["id"] == match["id"])
            if not any(l["id"] == series["id"] for l in work["seriesLinks"]):
                work["seriesLinks"].append(link)
                changed = True
        else:
            work = normalize_work(dict(draft, seriesLinks=[link]))
            provenance.ensure_unique(lib, work)
            lib["works"].append(work)
            changed = True
        order.append(work["id"])
    if apply and series and order:
        previous = series.get("memberOrder", [])
        order.extend(w for w in previous if w not in order)
        # 部分季请求失败时仍按既有季号放回，不将失败季移到末尾。
        numbers = {w["id"]: int(key[1].split(":")[1]) for w in lib["works"]
                   if (key := _tmdb_work_identity(w)) and key[0] == "season"
                   and key[1].startswith(group["source"]["id"] + ":")}
        order.sort(key=lambda wid: numbers.get(wid, 1000000))
        if previous != order:
            series["memberOrder"] = order
            changed = True
    return {"rows": rows, "failedSeasons": expansion["failedSeasons"], "changed": changed}


def _tmdb_update_work(work, draft, *, overwrite):
    existing = dict(work)
    if overwrite and _tmdb_work_identity(existing) != _tmdb_work_identity(draft):
        existing.pop("ratingRef", None)
        existing.pop("ratingMeta", None)
    payload = merge_work_details(existing, {**draft, "coverProxy": True}, overwrite=overwrite)
    payload["category"] = "movie"
    if "infobox" not in provenance.locked_fields(work):
        payload["infobox"] = merge_infobox(existing.get("infobox"), draft["infobox"], overwrite=overwrite)
    return normalize_work(payload, existing=existing)


def _tmdb_apply_overrides(draft, overrides):
    """只接受表单里允许编辑的字段，服务端仍按同样规则复核。"""
    if not overrides:
        return draft
    if not isinstance(overrides, dict):
        raise ValueError("overrides 结构不正确")
    allowed = {"title", "originalTitle", "year", "tags", "summary", "creators", "immersiveBackgroundUrl", "immersiveBackgroundUrls", "bgm"}
    unknown = [k for k in overrides.keys() if k not in allowed]
    if unknown:
        raise ValueError("overrides 包含不允许的字段")
    if "title" in overrides:
        draft["title"] = _tmdb_text(overrides.get("title"), 200, "标题", required=True)
    if "originalTitle" in overrides:
        draft["originalTitle"] = _tmdb_text(overrides.get("originalTitle"), 200, "原始标题")
    if "year" in overrides:
        year = str(overrides.get("year") or "").strip()
        if year and not re.fullmatch(r"(19|20)\d{2}", year):
            raise ValueError("年份格式不正确")
        draft["year"] = year
    if "tags" in overrides:
        draft["tags"] = _tmdb_string_list(overrides.get("tags"), 40, 40, "标签")
    if "summary" in overrides:
        draft["summary"] = _tmdb_text(overrides.get("summary"), 20000, "简介")
    if "creators" in overrides:
        draft["creators"] = _tmdb_creators(overrides.get("creators"))
    if "immersiveBackgroundUrl" in overrides or "immersiveBackgroundUrls" in overrides:
        apply_immersive_background(draft, overrides)
    apply_bgm(draft, overrides)
    return draft


def _tmdb_first_experience(value):
    if not isinstance(value, dict):
        raise ValueError("firstExperience 结构不正确")
    status = str(value.get("status") or "planned")
    if status not in STATUS_ORDER:
        raise ValueError("firstExperience.status 不合法")
    content = _tmdb_text(value.get("content"), 2000, "第一条经历")
    date = value.get("date")
    if date:
        date = _tmdb_text(date, 10, "经历日期")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) or not parse_date_loose(date):
            raise ValueError("经历日期格式不正确")
    return make_experience(date or datetime.now().strftime("%Y-%m-%d"), status, content)


def work_changed(before, after):
    # 归一化会自动刷新时间，但时间本身不是写入理由。
    return any(before.get(key) != after.get(key) for key in before.keys() | after.keys() if key != "updatedAt")


def import_tmdb_work(raw, target_id=None, overrides=None, rating=None, first_experience=None, mode="merge",
                     confirmed_change=None, via="bookmark"):
    """校验并保存 TMDB 资料；mode=merge 只补空，mode=overwrite 覆盖 TMDB 字段。"""
    mode = str(mode or "merge").strip().lower()
    if mode not in TMDB_IMPORT_MODES:
        raise ValueError("导入方式不正确")
    draft = validate_tmdb_payload(raw)
    if via == "api":
        draft["source"]["via"] = via
    original = dict(draft)

    def verify_preview():
        if via == "api":
            with _tmdb_candidate_lock:
                if not any(item is raw and stamp > time.monotonic() for stamp, item in _tmdb_candidates.values()):
                    raise provenance.Conflict("TMDB 配置已变更或预览已过期，请重新获取资料")

    if overrides:
        draft = _tmdb_apply_overrides(draft, overrides)
    else:
        # 原始标题、年份等即使表单未提交，也保持从剪贴板校验后的值
        draft = dict(draft)
    with _lock:
        lib = load_library()
        target, match, _ = _tmdb_find_targets(lib, draft, target_id)
        binding = _tmdb_binding(target, match, draft)
        if "conflict" in binding:
            raise ValueError(binding["conflict"])
        if binding.get("change") != confirmed_change or (confirmed_change and mode != "overwrite"):
            raise ValueError("TMDB 绑定发生变化，请重新预览并确认更换绑定")
        existing = target or match
        revision = library_revision()
    # 不持有档案锁下载图片；并发修改后放弃本次提交，绝不覆盖另一窗口的结果。
    if existing:
        merged = _tmdb_update_work(existing, draft, overwrite=mode == "overwrite")
        # 旧版新增表单总会提交空背景和空音乐。仅在明确指定编辑目标时允许解绑。
        if isinstance(overrides, dict):
            if target or draft.get("immersiveBackgroundUrls"):
                apply_immersive_background(merged, overrides)
            if target or draft.get("bgm"):
                apply_bgm(merged, overrides)
        merged = provenance.adopt(existing, merged, original, via=via)
        with _lock:
            if library_revision() != revision:
                raise provenance.Conflict("档案已更新，请重新预览 TMDB 资料")
            verify_preview()
            if not work_changed(existing, merged):
                return "unchanged", existing
            provenance.ensure_unique(lib, merged, existing)
            works = lib.get("works") or []
            for i, w in enumerate(works):
                if str(w.get("id")) == str(existing.get("id")):
                    works[i] = merged
                    break
            save_library(lib, media_keys=changed_media_keys(lib, existing, merged))
            return "updated", merged
    experience = _tmdb_first_experience(first_experience) if first_experience else None
    score = rating_score(rating, strict=True) if rating not in (None, "") else None
    work = provenance.adopt({}, normalize_work(draft), original, via=via)
    with _lock:
        if library_revision() != revision:
            raise provenance.Conflict("档案已更新，请重新预览 TMDB 资料")
        verify_preview()
        provenance.ensure_unique(lib, work)
        if score is not None:
            record_rating(work, score, "导入初评")
        if experience:
            work["experiences"] = [experience]
        (lib.setdefault("works", [])).append(work)
        save_library(lib, media_keys=changed_media_keys(lib, {}, work))
        return "created", work


# ---------------------------------------------------------------- 优书网剪贴板导入
YOUSHU_JSON_LIMIT = 120000
YOUSHU_DETAIL_HOSTS = ("youshu.me", "www.youshu.me")
YOUSHU_COVER_SUFFIXES = ("qq.com", "byteimg.com", "yuewen.com", "qpic.cn", "kuangxiangit.com", "ciweimao.com")
YOUSHU_INFOBOX_KEYS = {
    "优书 ID", "阅读平台", "分类", "状态", "字数",
    "优书评分", "评分人数", "原书链接",
}


def _youshu_text(value, limit, label, required=False):
    if value is None:
        s = ""
    elif isinstance(value, str):
        s = value
    else:
        raise ValueError("%s格式不正确" % label)
    s = strip_html(_html.unescape(s)).strip()
    if len(s) > limit:
        s = s[:limit]
    if required and not s:
        raise ValueError("%s不能为空" % label)
    return s


def _youshu_string_list(value, limit, item_limit, label):
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("%s格式不正确" % label)
    out = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError("%s格式不正确" % label)
        s = _youshu_text(item, item_limit, label)
        if s and s not in out:
            out.append(s)
        if len(out) >= limit:
            break
    return out


def _youshu_creators(value):
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("演职人员格式不正确")
    out = []
    seen = set()
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("演职人员格式不正确")
        role = _youshu_text(item.get("role"), 30, "演职人员角色")
        name = _youshu_text(item.get("name"), 100, "演职人员姓名")
        if not role or not name:
            continue
        key = (role, name)
        if key in seen:
            continue
        seen.add(key)
        out.append({"role": role, "name": name})
        if len(out) >= 30:
            break
    return out


def _youshu_infobox(value):
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("资料表格式不正确")
    out = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("资料表格式不正确")
        key = _youshu_text(item.get("key"), 30, "资料表字段名")
        if key not in YOUSHU_INFOBOX_KEYS:
            continue
        raw = item.get("value")
        if raw is None:
            continue
        if not isinstance(raw, (str, int, float)):
            raise ValueError("资料表字段值格式不正确")
        val = _youshu_text(str(raw), 1200, "资料表字段值")
        if not val:
            continue
        out.append({"key": key, "value": val})
        if len(out) >= 20:
            break
    return out


def _youshu_detail_info(raw):
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("source.url 不能为空")
    raw = raw.strip()
    u = urlparse(raw)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("source.url 不是合法的网址")
    if (u.hostname or "").lower() not in YOUSHU_DETAIL_HOSTS:
        raise ValueError("source.url 必须是优书网详情页")
    path = (u.path or "").rstrip("/")
    sid = ""
    if path == "/modules/article/articleinfo.php":
        ids = parse_qs(u.query).get("id") or []
        if len(ids) != 1:
            raise ValueError("优书网详情页 ID 不合法")
        sid = ids[0]
    else:
        m = re.fullmatch(r"/book/(\d+)", path)
        if m:
            sid = m.group(1)
    if not sid or not re.fullmatch(r"\d+", sid):
        raise ValueError("source.url 必须是 /book/{id} 详情页")
    return sid, "https://www.youshu.me/book/" + sid


def _youshu_cover_info(value):
    if value is None:
        return "", ""
    if not isinstance(value, str):
        raise ValueError("封面地址必须是文本")
    raw = value.strip()
    if not raw:
        return "", ""
    if len(raw) > 1600:
        return "", "封面地址过长，已忽略"
    u = urlparse(raw)
    if u.scheme != "https" or not u.hostname:
        return "", "封面地址不是 https 图片，已忽略"
    host = (u.hostname or "").lower()
    if host in YOUSHU_DETAIL_HOSTS:
        return "", "优书网占位图或详情页地址不作为封面"
    if not any(host == s or host.endswith("." + s) for s in YOUSHU_COVER_SUFFIXES):
        return "", "封面域名不在优书网支持范围，已忽略"
    if "nocover" in (u.path or "").lower():
        return "", "已识别占位图 nocover.jpg，未作为封面"
    return raw, ""


def _youshu_rating(value):
    if value in (None, "") or isinstance(value, bool):
        return None
    try:
        score = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not 0 <= score <= 10:
        return None
    return round(score, 1)


def validate_youshu_payload(raw):
    """校验 Bookmarklet 生成的优书网 JSON；返回 (draft, warnings)。"""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("请先粘贴优书网书签生成的 JSON")
    if len(raw) > YOUSHU_JSON_LIMIT:
        raise ValueError("粘贴内容过长，无法导入")
    try:
        obj = json.loads(raw)
    except Exception as e:
        raise ValueError("JSON 格式不正确：%s" % e)
    if not isinstance(obj, dict):
        raise ValueError("JSON 顶层必须是对象")
    source = obj.get("source")
    if not isinstance(source, dict):
        raise ValueError("缺少 source，无法识别来源")
    if _youshu_text(source.get("name"), 30, "来源名称").lower() != "youshu":
        raise ValueError("来源不是优书网（source.name 必须为 youshu）")

    sid, canonical = _youshu_detail_info(source.get("url"))
    raw_sid = source.get("id")
    if isinstance(raw_sid, (int, float)) and not isinstance(raw_sid, bool):
        if int(raw_sid) != raw_sid:
            raise ValueError("优书网作品 ID 不合法")
        source_id = str(int(raw_sid))
    else:
        source_id = _youshu_text(raw_sid, 30, "作品 ID")
    if not source_id:
        source_id = sid
    if not re.fullmatch(r"\d+", source_id):
        raise ValueError("优书网作品 ID 不合法")
    if source_id != sid:
        raise ValueError("source.id 与详情页 URL 不一致")

    category = _youshu_text(obj.get("category"), 20, "分类")
    if category and category != "novel":
        raise ValueError("优书网资料只能导入到网文分类")
    source_type = _youshu_text(source.get("type"), 20, "来源类型")
    if source_type and source_type != "novel":
        raise ValueError("来源类型不是网文")

    title = _youshu_text(obj.get("title"), 200, "标题", required=True)
    summary = _youshu_text(obj.get("summary"), 20000, "简介")
    tags = _youshu_string_list(obj.get("tags"), 40, 40, "标签")
    creators = _youshu_creators(obj.get("creators"))
    infobox = _youshu_infobox(obj.get("infobox"))
    cover_url, cover_warning = _youshu_cover_info(obj.get("coverUrl"))
    score = _youshu_rating(obj.get("ratingRef"))
    warnings = []
    if cover_warning:
        warnings.append(cover_warning)

    draft = {
        "category": "novel",
        "title": title,
        "originalTitle": "",
        "aliases": [],
        "year": "",
        "summary": summary,
        "tags": tags,
        "creators": creators,
        "infobox": infobox,
        "coverUrl": cover_url,
        "previewUrl": cover_url,
        "coverProxy": False,
        "coverReferer": canonical,
        "ratingRef": score,
        "source": {
            "name": "youshu",
            "label": "优书网",
            "type": "novel",
            "id": source_id,
            "url": canonical,
        },
    }
    if score is not None:
        draft["ratingMeta"] = bookmark_rating_meta("优书网", obj, infobox)
    return draft, warnings


def _youshu_work_identity(work):
    src = work.get("source") if isinstance(work.get("source"), dict) else {}
    if (src.get("name") or "").strip().lower() != "youshu":
        return ""
    sid = str(src.get("id") or "").strip()
    if re.fullmatch(r"\d+", sid):
        return sid
    try:
        sid2, _ = _youshu_detail_info(src.get("url"))
        return sid2
    except Exception:
        return ""


def _youshu_work_brief(work):
    src = work.get("source") if isinstance(work.get("source"), dict) else {}
    return {
        "id": work.get("id") or "",
        "title": work.get("title") or "",
        "category": work.get("category") or "",
        "year": work.get("year") or "",
        "coverUrl": cover_url(work),
        "source": {
            "name": src.get("name") or "",
            "label": src.get("label") or SOURCE_LABELS.get(src.get("name") or "", ""),
            "id": src.get("id") or "",
            "url": src.get("url") or "",
        },
    }


def _youshu_find_targets(lib, draft, target_id):
    works = lib.get("works") or []
    target = None
    if target_id:
        target = next((w for w in works if str(w.get("id")) == str(target_id)), None)
        if target is None:
            raise ValueError("目标作品不存在")
        if target.get("category") != "novel":
            raise ValueError("目标作品不是网文")
    sid = str(draft["source"]["id"])
    match = next((w for w in works
                  if _youshu_work_identity(w) == sid and
                  (not target or str(w.get("id")) != str(target.get("id")))), None)
    nt = _norm_title(draft.get("title") or "")
    title_matches = []
    for w in works:
        if nt and _norm_title(w.get("title") or "") == nt:
            if target and str(w.get("id")) == str(target.get("id")):
                continue
            if _youshu_work_identity(w) == sid:
                continue
            title_matches.append(_youshu_work_brief(w))
            if len(title_matches) >= 5:
                break
    return target, match, title_matches


def _youshu_preview_response(lib, draft, target_id, warnings=None):
    target, match, title_matches = _youshu_find_targets(lib, draft, target_id)
    warnings = list(warnings or [])
    sid = str(draft["source"]["id"])
    if target:
        current = _youshu_work_identity(target)
        if not current:
            warnings.append("当前作品还没有优书网来源；本次只补充资料字段，不改动个人记录。")
        elif current != sid:
            warnings.append("当前作品已有其他优书网 ID（%s），请确认是否要导入这份资料。" % current)
    if match:
        warnings.append("库中已有同一优书网 ID 的作品「%s」，继续新建可能产生重复记录。"
                        % (match.get("title") or match.get("id")))
    if title_matches:
        warnings.append("库中有同名但优书 ID 不同的作品，注意避免误合并。")
    return {
        "draft": draft,
        "identity": {"source": "youshu", "id": sid, "url": draft["source"]["url"]},
        "target": _youshu_work_brief(target) if target else None,
        "match": _youshu_work_brief(match) if match else None,
        "titleMatches": title_matches,
        "action": "update" if target else ("update" if match else "create"),
        "warnings": warnings,
    }


# ---------------------------------------------------------------- HTTP 层
class Handler(ArchiveRequestHandler):
    # HTTP Server 头只能放 ASCII：版本号缺失时用 unversioned，避免中文写进响应头。
    server_version = "GRDAG/" + VERSION_ASCII
    app_version = VERSION
    base_dir = BASE_DIR
    web_dir = WEB_DIR
    archive_lock = _lock
    media_lock = _media_lock

    @staticmethod
    def log_event(*args, **kwargs):
        return log_event(*args, **kwargs)

    def handle_one_request(self):
        # 作品或系列保存成功时，也要能单独告知封面失败；不把报告写进作品或后续请求。
        token = _cover_failures.set([])
        try:
            return super().handle_one_request()
        finally:
            _cover_failures.reset(token)

    def send_json(self, obj, code=200):
        failures = _cover_failures.get()
        if failures and code == 200 and obj.get('ok'):
            item = obj.get('work') or obj.get('series') or {}
            title = item.get('title') or item.get('name') or '当前作品'
            report = exchange_reports.image_report(failures[0], '保存封面', VERSION, title=title)
            obj = dict(obj, coverReport=report)
        return super().send_json(obj, code)

    @staticmethod
    def file_version():
        return read_version()

    @staticmethod
    def cache_image(url):
        return cache_remote_image(url)

    @staticmethod
    def locate_media(kind, name):
        return find_media(kind, name)

    def handle_bootstrap(self):
        file_version = read_version() or VERSION_UNKNOWN
        common = {
            # version 是本次运行加载的版本；versionFile 是磁盘上 VERSION 的当前内容。
            # 两者不一致说明项目文件已同步但旧进程还在跑，界面会提示重启。
            "version": VERSION,
            "versionFile": file_version,
            "versionStale": file_version != VERSION,
            # 同源浏览器请求使用 Origin；命令行或自动化调用可使用这个一次性 token。
            "csrfToken": self.csrf_token(),
            "seriesKinds": SERIES_KINDS,
            "seriesRoles": SERIES_ROLES,
            "proxyActive": None, "proxySource": None,
            "categories": source_categories(),
            "sourceLabels": SOURCE_LABELS,
        }
        try:
            with _lock:
                lib = load_library()
                revision = library_revision()
                try:
                    _exchange.ledger.recover(LIB_PATH)
                except (OSError, ValueError):
                    common['exchangeIssue'] = '操作包台账恢复失败，请检查本机交换目录'
                undo_available = bool(write_snapshots())
                backups = list_backups()
        except LibraryCorrupt as error:
            # 主档案坏了也照常返回 200，让界面能显示恢复入口；但所有写操作会被 409 拒绝。
            health = corrupt_library_info(error.__cause__ or error)
            return self.send_json({**common,
                                   "dataState": "corrupt",
                                   "dataError": health.get("reason") or "主档案损坏",
                                   "corruptFile": {"name": os.path.basename(LIB_PATH),
                                                   "size": health.get("size", 0),
                                                   "mtime": health.get("mtime", "")},
                                   "works": [], "series": [],
                                   "settings": default_settings(),
                                   "backups": list_backups(),
                                   "undoAvailable": False})
        settings = lib["settings"]
        proxy, source = proxy_state(settings.get("proxy"), settings.get("proxy_port"))
        return self.send_json({**common, "proxyActive": proxy, "proxySource": source,
                               "dataState": "normal",
                               "revision": revision,
                               "works": [work_view(w) for w in lib["works"]],
                               "series": series_views(lib, lib["series"]),
                               "settings": lib["settings"],
                               "backups": backups,
                               "undoAvailable": undo_available})

    def handle_upscale_catalog(self):
        catalog, _ = upscale_inventory()
        return self.send_json({"ok": True, **catalog})

    def handle_backups(self):
        with _lock:
            backups = list_backups(strict=True)
        return self.send_json({"ok": True, "backups": backups})

    def handle_image_upload(self, save):
        length = self.request_length(BACKGROUND_IMAGE_LIMIT, allow_empty=True)
        with _lock:
            load_library()
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ImageFailure(IMAGE_ERRORS['transfer'])
        mime = self.headers.get_content_type()
        if mime == 'application/octet-stream':
            mime = None  # 兼容剪贴板和旧客户端的无类型二进制上传。
        image = save(raw, mime=mime, extension=self.headers.get('X-Image-Extension', ''))
        return self.send_json({"ok": True, "image": image})

    def handle_local_background(self):
        return self.handle_image_upload(save_uploaded_immersive_image)

    def handle_cover_upload(self):
        return self.handle_image_upload(save_uploaded_cover)

    def handle_background(self, body):
        with _lock:
            load_library()
        return self.send_json({"ok": True, "image": save_immersive_image(body.get("url"))})

    def handle_link(self, body):
        cat = body.get("category")
        draft = resolve_source_link(body.get("url") or "", cat)
        draft["_ready"] = True
        return self.send_json({"ok": True, "draft": draft})

    def handle_proxy_check(self, body):
        val = resolve_proxy(force=not body.get("useCache"))
        state = "连通" if val else "未探测到可用代理"
        if not val and proxy_state(*proxy_settings())[1] == "direct":
            state = "直连"
        return self.send_json({"ok": True, "proxy": val, "state": state})

    def handle_audio_upload(self):
        self.close_connection = True
        load_library()  # 主档案损坏时，资源写入同样停止。
        length = self.request_length(AUDIO_LIMIT, allow_empty=True)
        if length <= 0 or length > AUDIO_LIMIT:
            self.close_connection = True
            return self.send_json({"ok": False, "error": "本地 BGM 请选择 30 MB 以内的 MP3 文件"}, 413)
        raw = self.rfile.read(length)
        if len(raw) != length or not is_mp3(raw):
            return self.send_json({"ok": False, "error": "没有识别到有效的 MP3 音频，请重新选择文件"}, 400)
        name = hashlib.sha256(raw).hexdigest() + ".mp3"
        with _lock:
            load_library()
            ensure_dirs()
            store_media("audio", name, raw, touch=True)
        title = unquote(self.headers.get("X-Audio-Name", "背景音乐"))[:200]
        return self.send_json({"ok": True, "bgm": {"src": "/audio/" + name, "title": title, "artist": ""}, "bytes": length})

    def _patch(self, u, body):
        match = re.fullmatch(r"/api/(works|series)/([^/]+)/experience/([^/]+)", u.path)
        if match:
            return self.handle_experience_edit(*map(unquote, match.groups()), body)
        m = re.match(r"^/api/series/([^/]+)/members/([^/]+)$", u.path)
        if m:
            return self.handle_series_member_update(m.group(1), m.group(2), body)
        m = re.match(r"^/api/series/([^/]+)$", u.path)
        if m:
            return self.handle_series_update(m.group(1), body)
        m = re.match(r"^/api/works/([^/]+)$", u.path)
        if not m:
            return self._send(404, "{}", "application/json")
        wid = m.group(1)
        with _lock:
            lib = load_library()
            existing = next((w for w in lib["works"] if w["id"] == wid), None)
        if existing is None:
            return self.send_json({"ok": False, "error": "not found"}, 404)
        changes = {k: v for k, v in body.items()
                   if k not in ("id", "createdAt", "ratingRef", "ratingMeta", "provenance")}
        if "source" in changes and _tmdb_work_identity(changes) != _tmdb_work_identity(existing):
            raise ValueError("更改 TMDB 绑定需要先预览并确认")
        apply_source_rating(changes, body)
        # 封面下载可能耗时，放在锁外面，避免保存封面时把评分/经历等写入一起堵住
        work = normalize_work({**existing, **changes}, existing=dict(existing))
        with _lock:
            lib = load_library()
            for i, w in enumerate(lib["works"]):
                if w["id"] == wid:
                    if "source" in changes and _tmdb_work_identity(changes) != _tmdb_work_identity(w):
                        raise provenance.Conflict("TMDB 绑定已变化，请刷新后重新确认")
                    # 下载封面期间可能有评分/经历写入，基于最新记录再归一化一次，
                    # 此时封面已是本地路径，不会再发起网络请求。
                    merged = {**w, **changes}
                    if work.get("cover") != existing.get("cover"):
                        merged["cover"] = work["cover"]
                    else:
                        merged["cover"] = w.get("cover") or ""
                    final = normalize_work(merged, existing=dict(w))
                    if work.get("cover") != existing.get("cover"):
                        provenance.record_cover(final, provenance.cover_origin(work))
                    provenance.ensure_unique(lib, final, w)
                    lib["works"][i] = final
                    return self.save_work_change(lib, final, changed_media_keys(lib, w, final), previous=w)
        return self.send_json({"ok": False, "error": "not found"}, 404)

    def save_work_change(self, lib, work, media_keys, *, previous=None):
        items = related_series(lib, previous if previous is not None else work, work)
        revisions = save_library(lib, media_keys=media_keys)
        related = series_views(lib, items)
        return self.send_json({"ok": True, "work": work_view(work), "relatedSeries": related, **revisions})

    def handle_experience_edit(self, collection, owner_id, record_id, body):
        if not isinstance(body, dict) or not (body.keys() & {"content", "status"}):
            raise ValueError("请填写经历内容或选择状态")
        with _lock:
            lib = load_library()
            owner = next((item for item in lib[collection] if item["id"] == owner_id), None)
            records = experience_records(owner) if owner else []
            entry = next((record for record in records if record["id"] == record_id), None)
            if entry is None:
                return self.send_json({"ok": False, "error": "找不到这条经历，请刷新后重试"}, 404)
            original = body.get("original", {})
            if not isinstance(original, dict):
                raise ValueError("原经历格式不正确")
            if "content" in body and not isinstance(body["content"], str):
                raise ValueError("经历内容必须是文本")
            status = body.get("status")
            if "status" in body and status not in STATUS_ORDER and not (collection == "series" and status == ""):
                raise ValueError("状态不合法")
            # 仅原位修正正文和状态。日期、首次添加时间、同日顺序与配图均取自原记录。
            for key in ("content", "status"):
                if key not in body:
                    continue
                if key in original and original[key] != entry.get(key, ""):
                    return self.send_json({"ok": False, "error": "这条经历已在其他窗口修改，请复制你的改动并刷新后重试"}, 409)
                entry[key] = body[key].strip()
            owner["experiences"] = records
            return self.save_record_change(lib, collection, owner, set())

    def _delete(self, u):
        m = re.match(r"^/api/works/([^/]+)$", u.path)
        experience = re.fullmatch(r"/api/(works|series)/([^/]+)/experience/([^/]+)", u.path)
        ms = re.match(r"^/api/series/([^/]+)$", u.path)
        ms3 = re.match(r"^/api/series/([^/]+)/members/([^/]+)$", u.path)
        with _lock:
            lib = load_library()
            if ms3:
                sid, wid = ms3.group(1), ms3.group(2)
                for w in lib["works"]:
                    if w["id"] == wid:
                        w["seriesLinks"] = [l for l in (w.get("seriesLinks") or []) if l.get("id") != sid]
                        w["updatedAt"] = now_iso()
                for s in lib["series"]:
                    if s["id"] == sid:
                        update_member_order(s, removed={wid})
                return self.save_member_changes(lib, sid, {wid})
            if experience:
                collection, ident, record_id = map(unquote, experience.groups())
                owner = next((item for item in lib[collection] if item["id"] == ident), None)
                records = experience_records(owner) if owner else []
                kept = [entry for entry in records if entry["id"] != record_id]
                if len(kept) == len(records):
                    return self.send_json({"ok": False, "error": "找不到这条经历，请刷新后重试"}, 404)
                before = dict(owner)
                owner["experiences"] = kept
                owner["updatedAt"] = now_iso()
                return self.save_record_change(lib, collection, owner, changed_media_keys(lib, before, owner))
            if ms:
                keys = series_media_keys(lib, {ms.group(1)})
                before = len(lib["series"])
                lib["series"] = [s for s in lib["series"] if s["id"] != ms.group(1)]
                if len(lib["series"]) == before:
                    return self.send_json({"ok": False, "error": "not found"}, 404)
                for w in lib["works"]:
                    w["seriesLinks"] = [l for l in (w.get("seriesLinks") or []) if l.get("id") != ms.group(1)]
                save_library(lib, media_keys=keys)
                return self.send_json({"ok": True, "works": [work_view(w) for w in lib["works"]]})
            if m:
                deleted = next((w for w in lib["works"] if w["id"] == m.group(1)), None)
                if deleted is None:
                    return self.send_json({"ok": False, "error": "not found"}, 404)
                lib["works"] = [w for w in lib["works"] if w["id"] != m.group(1)]
                items = related_series(lib, deleted, {})
                revisions = save_library(lib, media_keys=changed_media_keys(lib, deleted, {}))
                return self.send_json({"ok": True, "relatedSeries": series_views(lib, items), **revisions})
        self._send(404, "{}", "application/json")

    # --- 业务处理
    def handle_source_health(self, reset=False):
        return self.send_json(_source_health.reset() if reset else _source_health.snapshot())

    def handle_source_config(self, action=None, body=None):
        try:
            if action == "config":
                configure_tmdb(body)
            result = {}
            if action == "test":
                test = source_call("tmdb", "default", "check", _tmdb_client.test)
                route = test.get("route")
                result["route"] = route if route in _TMDB_ROUTES else "none"
            status = _tmdb_client.status()
            return self.send_json({"ok": True, "tmdb": status, "categories": source_categories(status), **result})
        except Exception as e:
            if action == "config":
                message = str(e) if type(e) is ValueError else ""
                code = _TMDB_CONFIG_ERRORS.get(message, "config_invalid")
                if message not in _TMDB_CONFIG_ERRORS:
                    message = "配置未保存，请检查开关、主机和只读令牌"
                return self.send_json({"ok": False, "error": message, "code": code}, 400)
            code, route = "unknown", "none"
            if isinstance(e, tmdb_api.TMDBError):
                code = e.code
                if e.route in _TMDB_ROUTES:
                    route = e.route
            elif isinstance(e, SourceCooling):
                code = "rate_limited"
            message = source_error(tmdb_api.TMDBError(code) if isinstance(e, SourceCooling) else e)
            return self.send_json({"ok": False, "error": message, "code": code, "route": route}, 400)

    def handle_game_preview(self, body):
        if not isinstance(body, dict):
            raise ValueError("请粘贴公开资料")
        return self.send_json({"ok": True, "draft": douban_game.parse(body.get("raw"))})

    def handle_search(self, body):
        category = body.get("category") or "book"
        source = body.get("source") or "douban"
        kw = (body.get("keyword") or "").strip()
        if not kw:
            return self.send_json({"ok": False, "error": "请输入关键词"}, 400)
        fn = search_functions().get(source)
        if not fn or source not in effective_sources(category, "search"):
            return self.send_json({"ok": False, "error": "当前分类未启用该来源"}, 400)
        try:
            items = source_call(source, search_channel(source, category), "search", fn, kw, category)
        except Exception as e:
            return self.send_json({"ok": False, "error": source_error(e)})
        return self.send_json({"ok": True, "items": items or [], "source": source,
                               "partial": bool(getattr(items, "partial", False))})

    def handle_search_all(self, body):
        kw = (body.get("keyword") or "").strip()
        if not kw:
            return self.send_json({"ok": False, "error": "请输入关键词"}, 400)
        cat_filter = body.get("categories")
        cat_keys = list(CATEGORIES)
        if isinstance(cat_filter, list) and cat_filter:
            cat_keys = [cat for cat in CATEGORIES if cat in cat_filter]
        search_fns = search_functions()
        tasks = [(cat, src, search_fns[src]) for cat in cat_keys
                 for src in effective_sources(cat, "global") if src in search_fns]
        batch = SearchBatch()
        futures = {_search_workers.submit(batch.run, fn, kw, cat, src): (cat, src) for cat, src, fn in tasks}
        pending = set(futures)
        settled = False
        stream = self.headers.get("Accept") == "application/x-ndjson"
        try:
            if stream:
                self.close_connection = True
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                last_send = time.monotonic()
            while True:
                remaining = max(0, batch.deadline - time.monotonic())
                # 聚合短时间内完成的来源，避免连续重绘。普通 JSON 调用仍只返回最终结果。
                done, pending = concurrent.futures.wait(pending, timeout=min(0.15, remaining) if stream else remaining)
                final = not pending or time.monotonic() >= batch.deadline
                if final:
                    for future in pending:
                        if future.running():
                            cat, src = futures[future]
                            batch.health.record(src, search_channel(src, cat), "search", "failed", "timeout")
                    batch.health.finish()
                    settled = True
                if final or done:
                    result = self.search_results(kw, futures, pending, final)
                    if not stream:
                        return self.send_json(result)
                    self.wfile.write((json.dumps(result, ensure_ascii=False) + "\n").encode("utf-8"))
                    last_send = time.monotonic()
                elif stream and time.monotonic() - last_send >= 1:
                    # 等待慢源时也能发现浏览器已取消，停止排队和后续重试。
                    self.wfile.write(b"\n")
                    last_send = time.monotonic()
                if final:
                    break
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
            pass
        finally:
            # 断开时不把未调度或用户取消的任务记成上游错误，忽略迟到事件。
            if not settled:
                batch.health.finish()
            batch.deadline = 0
            for future in pending:
                future.cancel()

    @staticmethod
    def search_results(kw, futures, pending, final):
        items, errors = [], []
        cat_rank = {k: idx for idx, k in enumerate(CATEGORIES.keys())}
        q_norm = _norm_title(kw)

        timeouts = 0
        aggregate = len({cat for cat, _ in futures.values()}) > 1
        # 微信读书共享一份书目；仅当书与网文均参与时才按证据分流，避免单选漏项。
        split_weread = {cat for cat, src in futures.values() if src == "weread"} >= {"book", "novel"}
        for fut, (cat, src) in futures.items():
            if fut in pending and not final:
                continue
            cat_label = CATEGORIES.get(cat, {}).get("label", cat)
            src_label = SOURCE_LABELS.get(src, src)
            try:
                if fut in pending:
                    raise TimeoutError()
                raw_items = fut.result()
                partial = bool(getattr(raw_items, "partial", False))
                raw_items = raw_items or []
            except TimeoutError:
                timeouts += 1
                errors.append({"category": cat, "categoryLabel": cat_label, "source": src,
                               "sourceLabel": src_label, "error": "响应超时"})
                continue
            except Exception as e:
                errors.append({"category": cat, "categoryLabel": cat_label, "source": src,
                               "sourceLabel": src_label, "error": source_error(e)})
                continue

            # 共享接口的一行不等于每个请求分类都命中。显式单类保留已标明的待确认候选。
            count = 0
            for it in raw_items:
                if not isinstance(it, dict) or not isinstance(it.get("title"), str) or not it["title"].strip():
                    continue
                if (split_weread if src == "weread" else aggregate) and it.get("aggregateCategory", cat) != cat:
                    continue
                if count >= 6:
                    break
                count += 1
                row = dict(it)
                row["category"] = cat
                row["categoryLabel"] = ("书籍·待确认" if split_weread and src == "weread" and
                                        it.get("categoryNeedsChoice") else cat_label)
                row["source"] = src
                row["sourceLabel"] = src_label
                if partial:
                    row["partial"] = True
                items.append(row)

        orders = {cat: effective_sources(cat, "global") for cat in cat_rank}

        def _score_row(it):
            t_norm = _norm_title(it.get("title"))
            sub_norm = _norm_title(it.get("subtitle"))
            if q_norm and (t_norm == q_norm or sub_norm == q_norm):
                tier = 0
            elif q_norm and (t_norm.startswith(q_norm) or sub_norm.startswith(q_norm)):
                tier = 1
            elif q_norm and (q_norm in t_norm or q_norm in sub_norm):
                tier = 2
            else:
                tier = 3
            cover_pen = 0 if it.get("cover") and not it.get("coverMissing") else 1
            src_list = orders[it["category"]]
            src_idx = src_list.index(it["source"]) if it["source"] in src_list else 99
            return (tier, cover_pen, cat_rank.get(it["category"], 99), src_idx)

        items.sort(key=_score_row)
        errors.sort(key=lambda e: (cat_rank.get(e["category"], 99), e["source"]))
        return {
            "ok": True,
            "keyword": kw,
            "items": items,
            "errors": errors,
            "stats": {
                "total": len(items),
                "sourcesQueried": len(futures),
                "sourcesFailed": len(errors),
                "timedOut": timeouts,
                "pending": 0 if final else len(pending),
            },
        }

    def handle_resolve(self, body):
        source = body.get("source")
        ref = body.get("ref") or {}
        category = body.get("category")
        fn = {"bangumi": bangumi_draft, "douban": douban_draft, "weread": weread_draft,
              "steam": steam_draft, "bilibili": bilibili_draft, "cinemeta": cinemeta_draft,
              "anilist": anilist_draft, "hongguo": hongguo_draft, "tmdb": _tmdb_client.draft}.get(source)
        if not fn or (category and source not in effective_sources(category, "detail")):
            return self.send_json({"ok": False, "error": "当前分类未启用该来源"}, 400)
        try:
            generation = _tmdb_generation
            channel = ref.get("kind") if source == "tmdb" else category
            draft = source_call(source, channel, "detail", fn, ref)
            if source == "weread" and category in ("book", "novel"):
                draft["category"] = category
            if source == "tmdb":
                expansion = getattr(draft, "expansion", None)
                draft = tmdb_api.Draft(validate_tmdb_payload(draft))
                draft.expansion = expansion  # 仅服务端持有分季候选，避免整剧粘贴长度上限
                draft["source"]["via"] = "api"
                draft = {**draft, "apiPreviewId": remember_tmdb(draft, generation)}
        except Exception as e:
            return self.send_json({"ok": False, "error": source_error(e)})
        draft["_ready"] = True
        return self.send_json({"ok": True, "draft": draft})

    def handle_tmdb_preview(self, body):
        """只校验并返回预览，不写作品库。"""
        target_id = body.get("targetId")
        if target_id is not None and not isinstance(target_id, (str, int)):
            return self.send_json({"ok": False, "error": "targetId 不合法"}, 400)
        try:
            raw, via = tmdb_request(body)
            draft = validate_tmdb_payload(raw)
            if via == "api":
                draft["source"]["via"] = via
                draft["apiPreviewId"] = body.get("apiPreviewId") or body["json"]["apiPreviewId"]
            with _lock:
                lib = load_library()
                preview = _tmdb_preview_response(lib, draft, str(target_id) if target_id else None)
                if via == "api" and getattr(raw, "expansion", None) and not target_id:
                    preview["seasons"] = tmdb_seasons(lib, raw.expansion)
                    preview["baseRevision"] = library_revision()
                    preview["seasonPreviewId"] = provenance.remember_preview(
                        ("tmdb_seasons", draft["apiPreviewId"]), preview["baseRevision"], True)
            preview["ok"] = True
            return self.send_json(preview)
        except ValueError as e:
            return self.send_json({"ok": False, "error": str(e)}, 400)

    def handle_tmdb_import(self, body):
        """确认后保存：同 TMDB 身份更新已有作品，否则新建；不按标题合并。"""
        target_id = body.get("targetId")
        if target_id is not None and not isinstance(target_id, (str, int)):
            return self.send_json({"ok": False, "error": "targetId 不合法"}, 400)
        try:
            raw, via = tmdb_request(body)
            if body.get("seasonBatch") is True:
                if via != "api" or not getattr(raw, "expansion", None) or target_id:
                    raise ValueError("请重新获取分季候选")
                with _lock:
                    revision = library_revision()
                    provenance.checked_preview(("tmdb_seasons", body.get("apiPreviewId")),
                        dict(body, previewId=body.get("seasonPreviewId")), revision, consume=True)
                    lib = load_library()
                # 与单条导入一致，封面下载不占档案锁；返回后重新检查候选和指纹。
                result = tmdb_seasons(lib, raw.expansion, apply=True)
                with _lock:
                    if library_revision() != revision or tmdb_request(body)[0] is not raw:
                        raise provenance.Conflict("档案或来源已更新，请重新预览")
                    if result["changed"]:
                        check_library(lib)
                        result.update(save_library(lib))
                return self.send_json({"ok": True, **result})
            action, work = import_tmdb_work(
                raw, via=via,
                target_id=str(target_id) if target_id else None,
                overrides=body.get("overrides"),
                rating=body.get("rating"),
                first_experience=body.get("firstExperience"),
                mode=body.get("mode") or "merge",
                confirmed_change=body.get("confirmedChange"),
            )
        except provenance.Conflict as e:
            return self.send_json({"ok": False, "error": str(e)}, 409)
        except ValueError as e:
            return self.send_json({"ok": False, "error": str(e)}, 400)

        return self.send_json({"ok": True, "action": "created" if action == "created" else "updated",
                               "changed": action != "unchanged", "work": work_view(work)})

    def handle_youshu_preview(self, body):
        """只校验优书网剪贴板 JSON 并返回预览，不写作品库。"""
        target_id = body.get("targetId")
        if target_id is not None and not isinstance(target_id, (str, int)):
            return self.send_json({"ok": False, "error": "targetId 不合法"}, 400)
        try:
            draft, warnings = validate_youshu_payload(body.get("json"))
            with _lock:
                lib = load_library()
                preview = _youshu_preview_response(
                    lib, draft, str(target_id) if target_id else None, warnings)
                if not target_id and preview.get("match"):
                    title = (preview["match"].get("title") or preview["match"].get("id") or "")
                    raise ValueError("作品库中已有同一优书网 ID 的作品「%s」，请打开已有作品编辑后再导入" % title)
            preview["ok"] = True
            return self.send_json(preview)
        except ValueError as e:
            return self.send_json({"ok": False, "error": str(e)}, 400)

    def handle_web_import(self, body):
        """统一网页导入入口：一个输入框同时接受作品链接和书签提取的 JSON。

        两种方式最终都收敛成同一个 draft，前端只用一套「预览 → 填入表单」流程。
        """
        raw = str(body.get("input") or body.get("url") or "").strip()
        if not raw:
            return self.send_json({"ok": False, "error": "请粘贴作品链接或书签 JSON"}, 400)
        category = body.get("category")
        first = raw[:1]
        if first in ("{", "["):
            try:
                data = json.loads(raw)
            except Exception:
                return self.send_json({"ok": False, "error": "粘贴的内容不是有效的 JSON"}, 400)
            if not isinstance(data, dict):
                return self.send_json({"ok": False, "error": "书签 JSON 应该是一个对象"}, 400)
            src = str((data.get("source") or {}).get("name") if isinstance(data.get("source"), dict)
                      else data.get("source") or "").lower()
            warnings = []
            try:
                if src == "tmdb" or data.get("tmdbId") or data.get("mediaType"):
                    draft = validate_tmdb_payload(raw)
                    source_label = "TMDB"
                elif src == "youshu" or data.get("youshuId"):
                    draft, warnings = validate_youshu_payload(raw)
                    source_label = "优书网"
                else:
                    if not str(data.get("title") or "").strip():
                        return self.send_json({"ok": False, "error": "JSON 里没有 title，无法识别"}, 400)
                    draft = {k: v for k, v in data.items() if not str(k).startswith("_")}
                    source_label = str((data.get("source") or {}).get("label") if isinstance(data.get("source"), dict) else "") or "通用草稿"
                    warnings = ["未识别的来源，按通用草稿填入，请核对标题和封面"]
            except ValueError as e:
                return self.send_json({"ok": False, "error": str(e)}, 400)
            if not str(draft.get("title") or "").strip():
                return self.send_json({"ok": False, "error": "书签内容缺少标题"}, 400)
            draft["_ready"] = True
            return self.send_json({"ok": True, "kind": "json", "sourceLabel": source_label,
                                   "draft": draft, "warnings": warnings})
        if not re.match(r"^https?://", raw, re.I):
            return self.send_json({"ok": False,
                                   "error": "请粘贴以 http 开头的作品链接，或书签复制的 JSON"}, 400)
        host = (urlparse(raw).hostname or "").lower()
        if host.endswith("themoviedb.org") or host.endswith("youshu.me"):
            return self.send_json({"ok": False,
                                   "error": "这个站点请在其详情页点击书签提取 JSON，再粘贴到这里（不做整页抓取）"}, 400)
        try:
            draft = resolve_source_link(raw, category)
        except RuntimeError as e:
            return self.send_json({"ok": False, "error": str(e)}, 400)

        draft["_ready"] = True
        return self.send_json({"ok": True, "kind": "url", "sourceLabel": "链接解析",
                               "draft": draft, "warnings": []})

    def handle_create(self, body):
        draft = body.get("draft") or body
        category = body.get("category") or draft.get("category")
        if isinstance(draft.get("source"), dict) and draft["source"].get("name") == "tmdb":
            raise ValueError("请通过 TMDB 专用预览确认导入")
        payload = dict(draft)
        payload["category"] = category
        if not (draft.get("title") or "").strip():
            return self.send_json({"ok": False, "error": "标题不能为空"}, 400)
        first = draft.get("firstExperience") or {}
        if not isinstance(first, dict) or (first.get("status") and first["status"] not in STATUS_ORDER):
            raise ValueError("第一条经历格式或状态不合法")
        first_date = record_date(first.get("date"), draft["title"])
        if first.get("content") is not None and not isinstance(first["content"], str):
            raise ValueError("经历内容必须是文本")
        work = normalize_work(payload)
        score = optional_score(draft.get("rating"))
        if score is not None:
            record_rating(work, score, "初始评分")
        if first.get("status") or first.get("content"):
            work["experiences"].append(make_experience(
                first_date or datetime.now().strftime("%Y-%m-%d"), first.get("status") or "planned",
                first.get("content") or ""))
        with _lock:
            lib = load_library()
            provenance.ensure_unique(lib, work)
            lib["works"].append(work)
            return self.save_work_change(lib, work, changed_media_keys(lib, {}, work), previous={})

    def save_record_change(self, lib, collection, owner, media_keys):
        if collection == "works":
            return self.save_work_change(lib, owner, media_keys)
        revisions = save_library(lib, media_keys=media_keys)
        return self.send_json({"ok": True, "series": series_view(owner, lib), **revisions})

    def handle_record_action(self, collection, ident, action, body):
        with _lock:
            lib = load_library()
            owner = next((item for item in lib[collection] if item["id"] == ident), None)
            if owner is None:
                return self.send_json({"ok": False, "error": "not found"}, 404)
            if action == "rating":
                score = rating_score(body.get("score"))
                if not record_rating(owner, score, body.get("reason") or ""):
                    return self.send_json({"ok": False, "error": "与当前分数相同，未记录"})
                media_keys = set()
            else:
                media_keys = add_experience(owner, body, series=collection == "series")
            owner["updatedAt"] = now_iso()
            return self.save_record_change(lib, collection, owner, media_keys)

    # --- 系列
    def save_member_changes(self, lib, sid, work_ids, *, role_only=False):
        series = next((s for s in lib["series"] if s["id"] == sid), None)
        if not series:
            return self.send_json({"ok": False, "error": "not found"}, 404)
        keys = set() if role_only else series_media_keys(lib, {sid})
        revisions = save_library(lib, media_keys=keys)
        works = [work_view(w) for w in lib["works"] if w["id"] in work_ids]
        return self.send_json({"ok": True, "series": series_view(series, lib), "changedWorks": works, **revisions})

    def handle_series_create(self, body):
        payload = body.get("draft") or body
        s = normalize_series(payload)
        if not s["name"]:
            return self.send_json({"ok": False, "error": "系列名称不能为空"}, 400)
        with _lock:
            lib = load_library()
            lib["series"].append(s)
            save_library(lib, media_keys=item_media_references(s))
            return self.send_json({"ok": True, "series": series_view(s, lib)})

    def handle_series_update(self, sid, body):
        with _lock:
            lib = load_library()
            for i, s in enumerate(lib["series"]):
                if s["id"] != sid:
                    continue
                merged = dict(s)
                merged.update({k: v for k, v in body.items() if k not in ("id", "createdAt")})
                lib["series"][i] = normalize_series(merged, existing=dict(s))
                revisions = save_library(lib, media_keys=changed_media_keys(lib, s, lib["series"][i]))
                return self.send_json({"ok": True, "series": series_view(lib["series"][i], lib), **revisions})
        return self.send_json({"ok": False, "error": "not found"}, 404)

    def handle_series_members(self, sid, body):
        ids = body.get("workIds", [])
        if not isinstance(ids, list) or not all(isinstance(wid, str) and wid.strip() for wid in ids):
            raise ValueError("成员作品必须是有效 ID 列表")
        work_ids = set(ids)
        role = body.get("role") if body.get("role") in SERIES_ROLES else "main"
        with _lock:
            lib = load_library()
            series = next((s for s in lib["series"] if s["id"] == sid), None)
            if not series:
                return self.send_json({"ok": False, "error": "系列不存在"}, 404)
            existing = {w["id"]: w for w in lib["works"] if w["id"] in work_ids}
            for work in existing.values():
                links = work["seriesLinks"]
                if not any(link["id"] == sid for link in links):
                    links.append({"id": sid, "role": role, "required": True})
                    work["updatedAt"] = now_iso()
            update_member_order(series, added=(wid for wid in ids if wid in existing))
            return self.save_member_changes(lib, sid, work_ids)

    def handle_series_member_update(self, sid, wid, body):
        role = body.get("role")
        if role is not None and role not in SERIES_ROLES:
            return self.send_json({"ok": False, "error": "角色类型不合法"}, 400)
        with _lock:
            lib = load_library()
            if not any(s["id"] == sid for s in lib.get("series", [])):
                return self.send_json({"ok": False, "error": "系列不存在"}, 404)
            target_work = next((w for w in lib.get("works", []) if w["id"] == wid), None)
            if not target_work:
                return self.send_json({"ok": False, "error": "作品不存在"}, 404)
            link = next((l for l in (target_work.get("seriesLinks") or []) if l.get("id") == sid), None)
            if not link:
                return self.send_json({"ok": False, "error": "该作品不属于此系列"}, 404)
            if role is not None:
                link["role"] = role
            if "required" in body:
                link["required"] = bool(body.get("required"))
            target_work["updatedAt"] = now_iso()
            return self.save_member_changes(lib, sid, {wid}, role_only=True)

    def handle_work_series(self, wid, body):
        links = body.get("links") or []
        with _lock:
            lib = load_library()
            sids = {s["id"] for s in lib.get("series", [])}
            for w in lib["works"]:
                if w["id"] != wid:
                    continue
                before = dict(w)
                w["seriesLinks"] = normalize_series_links(links, sids)
                w["updatedAt"] = now_iso()
                return self.save_work_change(lib, w, changed_media_keys(lib, before, w), previous=before)
        return self.send_json({"ok": False, "error": "not found"}, 404)

    # --- 重新获取作品信息（保留评分、经历、我的字段）
    def handle_source_preview(self, body):
        if not isinstance(body, dict) or not isinstance(body.get("draft"), dict):
            raise ValueError("缺少候选资料")
        draft = body["draft"]
        for key in ("coverUrl", "cover"):
            if draft.get(key):
                provenance.cover_link(draft[key])
        with _lock:
            work = next((w for w in load_library()["works"] if w["id"] == body.get("id")), None)
            revision = library_revision()
        if not work:
            return self.send_json({"ok": False, "error": "作品不存在"}, 404)
        if body.get("baseRevision") not in (None, revision):
            raise provenance.Conflict("档案已更新，请重新预览")
        return self.send_json(provenance.preview(work, draft, revision))

    def handle_work_refill(self, wid, body):
        with _lock:
            lib = load_library()
            work = next((w for w in lib["works"] if w["id"] == wid), None)
            revision = library_revision()
        if not work:
            return self.send_json({"ok": False, "error": "作品不存在"}, 404)
        # 候选比对和图片下载均在档案锁外，写入前再核对版本和身份。
        if "previewId" in body:
            merged, info = provenance.apply_preview(work, body, revision, save_cover)
        else:
            draft = body.get("draft")
            if not isinstance(draft, dict) or not draft:
                raise ValueError("没有拿到新条目数据")
            marks = work.get("provenance")
            if draft.get("source") or (isinstance(marks, dict) and marks.get("refs")):
                raise ValueError("请先预览来源差异再保存")
            payload = merge_work_details(work, draft, overwrite=True)
            if draft.get("infobox"):
                payload["infobox"] = draft["infobox"]
            merged = normalize_work(payload, existing=dict(work))
            info = {"changed": work_changed(work, merged)}
        with _lock:
            if revision != library_revision():
                raise provenance.Conflict("档案已更新，请重新预览")
            if not info["changed"]:
                return self.send_json({"ok": True, "work": work_view(work), **info})
            provenance.ensure_unique(lib, merged, work)
            lib["works"][lib["works"].index(work)] = merged
            related = related_series(lib, work, merged)
            revisions = save_library(lib, media_keys=changed_media_keys(lib, work, merged))
            return self.send_json({
                "ok": True, "work": work_view(merged), "relatedSeries": series_views(lib, related),
                "kept": {"rating": merged.get("rating"), "experiences": len(merged.get("experiences") or []),
                         "userFields": len(merged.get("userFields") or [])}, **revisions, **info,
            })

    # --- 旧记录导入（CSV / JSON）
    def handle_import_records(self, body):
        text = body.get("text") or ""
        if not str(text).strip():
            return self.send_json({"ok": False, "error": "内容为空"}, 400)
        try:
            groups = parse_records(str(text))
        except Exception as e:
            return self.send_json({"ok": False, "error": f"解析失败：{type(e).__name__}: {e}"}, 400)
        if not groups:
            return self.send_json({"ok": False, "error": "没有解析到条目。检查表头是否为「标题 / 分类 / 经历日期 / 经历状态 / 经历内容」"}, 400)
        with _lock:
            lib = load_library()
            result = import_records(lib, groups)
        return self.send_json(result)

    def handle_template(self):
        rows = [
            ["标题", "分类", "原名", "年份", "评分", "标签", "简介", "经历日期", "经历状态", "经历内容"],
            ["诡秘之主", "网文", "", "2018", "9.5", "克苏鲁、西幻", "示例行，可删", "2024-03-01", "在读", "开始看第一章"],
            ["诡秘之主", "网文", "", "2018", "", "", "", "2025-06-10", "已读完", "全书看完"],
            ["弹丸论破 希望的学园与绝望高中生", "游戏", "ダンガンロンパ", "2010", "9", "推理", "", "2023-08-20", "已通关", "一周目通关"],
        ]
        buf = io.StringIO()
        w = csv.writer(buf)
        for r in rows:
            w.writerow(r)
        data = ("\ufeff" + buf.getvalue()).encode("utf-8")
        return self._send(200, data, "text/csv; charset=utf-8",
                          {"Content-Disposition": 'attachment; filename="import_template.csv"'})

    def handle_exchange(self, action, body):
        if not isinstance(body, dict):
            raise ValueError('需要 JSON 对象')
        if action in ('reports', 'resolve'):
            resolve = body.get('id') if action == 'resolve' else None
            if action == 'resolve' and (not isinstance(resolve, str) or not re.fullmatch('[a-f0-9]{32}', resolve)):
                raise ValueError('待处理项标识无效')
            return self.send_json(dict(ok=True, **_exchange.reports.current(resolve)))
        if action == 'file-error':
            _exchange.reports.event('读取操作包', 'file')
            return self.send_json(dict(ok=True))
        config = _exchange.config
        try:
            if action == 'status':
                return self.send_json(dict(ok=True, **config.status()))
            if action == 'config':
                return self.send_json(dict(ok=True, **config.configure(body)))
            if action == 'test':
                config.client(body).test()
                return self.send_json(dict(ok=True))
            try:
                client = config.client()
            except ValueError as exc:
                _exchange.reports.event('连接坚果云', exchange_reports.sync_failure(exc))
                raise
            _exchange.reports.event('连接坚果云')
            if action == 'preview':
                bundle, digest = _exchange.download(client, body.get('name'))
                return self.preview_assistant(body, bundle, digest, client.destination)
            if action == 'covers':
                try:
                    lib, revision = exchange_snapshot()
                    result = cover_pack.sync(lib, revision, read_local_cover, _exchange.cache, client)
                except Exception as exc:
                    _exchange.reports.event('同步封面包', exchange_reports.sync_failure(exc),
                                            destination=client.destination, cover=True)
                    raise
                _exchange.reports.event('同步封面包', destination=client.destination)
            else:
                result = _exchange.check(client, body.get('startup') is True)
            return self.send_json(dict(ok=True, **result))
        except OSError:
            raise ValueError('无法读写交换记录或连接坚果云，请检查本地磁盘和网络') from None

    def handle_cover_pack(self):
        try:
            lib, revision = exchange_snapshot()
            data = cover_pack.export_zip(lib, revision, read_local_cover, _exchange.cache)
        except (ValueError, OSError) as exc:
            _exchange.reports.event('导出封面包', 'local', cover=True)
            error = str(exc) if isinstance(exc, ValueError) else '封面缓存读写失败，请检查磁盘空间'
            return self.send_json(dict(ok=False, error=error), 409)
        _exchange.reports.event('导出封面包')
        name = f'cover_pack_{exchange_sync.timestamp()}.zip'
        self._send(200, data, 'application/zip', {'Content-Disposition': f'attachment; filename="{name}"'})

    def preview_assistant(self, body, bundle, digest, destination=None):
        try:
            return self.plan_bundle(body, bundle, digest, destination)
        except (OSError, storage.LibraryCorrupt):
            _exchange.reports.event('预览操作包', 'local', digest=digest)
            raise

    def plan_bundle(self, body, bundle, digest, destination):
        owner = ('operation_bundle', LIB_PATH)
        with _lock:
            revision = library_revision()
            _exchange.ledger.recover(LIB_PATH)
            previous = _exchange.ledger.get(digest)
            _exchange.reports.event('预览操作包', digest=digest)
            repreview = body.get('repreviewRevision') == revision
            # 兼容 v1 对象调用方显式要求的重新预览。文件和云端始终按原始字节去重。
            legacy_retry = (destination is None and 'bundle' in body and 'fileText' not in body
                            and repreview and bundle['protocolVersion'] == 1)
            if previous and not legacy_retry:
                return self.send_json(dict(ok=True, type='operation_preview', alreadyProcessed=True,
                                           message='此操作包已处理', changed=False, receipt=previous, sha256=digest))
            lib = fill_library_defaults(read_library_file(LIB_PATH))
            if bundle['baseRevision'] != revision and not repreview:
                _exchange.reports.stale(digest, bundle['operations'], lib)
                return self.send_json(dict(ok=False, error='操作包来源版本与本地不同，请按当前档案重新预览',
                                           currentRevision=revision), 409)
            result = plan_assistant(lib, bundle)
            if previous and result['changed']:
                raise provenance.Conflict('此操作包已处理，请使用最新镜像生成新的操作包')
            check_library(lib)
            if revision != library_revision():
                _exchange.reports.bundle(digest, result['items'], failure='version')
                raise provenance.Conflict('档案已更新，请重新预览')
            result.update(ok=True, baseRevision=revision, sourceRevision=bundle['baseRevision'],
                          protocolVersion=bundle['protocolVersion'])
            if destination is None and _exchange.config.status()['configured']:
                destination = _exchange.config.client().destination
            if not previous:
                _exchange.reports.bundle(digest, result['items'])
            plan = dict(lib=lib, result=result, digest=digest, destination=destination, retry=bool(previous))
            token = provenance.remember_preview(owner, revision, plan)
            if bundle['protocolVersion'] == 1:
                for row in result['items']:
                    if row['state'] == 'created':
                        row.pop('targetWorkId', None)
        return self.send_json(dict(result, type='operation_preview', previewId=token, sha256=digest))

    def handle_assistant(self, action, body):
        if not isinstance(body, dict):
            raise ValueError('需要 JSON 对象')
        if action == 'preview':
            try:
                if 'fileText' in body:
                    if not isinstance(body['fileText'], str):
                        raise ValueError('需要 UTF-8 操作包文件')
                    bundle, digest = exchange_sync.parse_file(body['fileText'].encode('utf-8'))
                else:
                    bundle = body.get('bundle')
                    assistant_exchange.validate_bundle(bundle)
                    digest = hashlib.sha256(exchange_sync.encode(bundle)).hexdigest()
            except (ValueError, TypeError, RecursionError):
                _exchange.reports.event('读取操作包', 'file')
                raise
            _exchange.reports.event('读取操作包')
            return self.preview_assistant(body, bundle, digest)
        with _lock:
            revision = library_revision()
            try:
                plan = provenance.checked_preview(('operation_bundle', LIB_PATH), body, revision, consume=True)
            except provenance.StalePreview as exc:
                if action == 'apply':
                    stale = exc.candidate
                    if stale and not _exchange.ledger.contains(stale['digest']):
                        _exchange.reports.bundle(stale['digest'], stale['result']['items'], failure='version')
                    elif not stale:
                        _exchange.reports.event('确认预览', 'version')
                raise
            if action == 'cancel':
                return self.send_json(dict(ok=True, changed=False))
        _exchange.reports.event('确认预览')
        try:
            result = self.commit_assistant(plan, revision)
        except Exception as exc:
            with _lock:
                if not _exchange.ledger.contains(plan['digest']):
                    code = 'version' if isinstance(exc, provenance.Conflict) else 'local'
                    _exchange.reports.bundle(plan['digest'], plan['result']['items'], failure=code)
            raise
        digest, destination = plan['digest'], plan['destination']
        # 本地提交完成后才联网，通道状态不写入协议回执。
        if not destination or 'exchange' in result:
            return self.send_json(result)
        try:
            client = _exchange.config.client()
            if client.destination != destination:
                raise ValueError('同步配置已更换，请切回原交换目录补传')
            delivery = _exchange.run(client, check=False)
        except (ValueError, OSError) as exc:
            code = 'destination' if '配置已更换' in str(exc) else exchange_reports.sync_failure(exc)
            _exchange.reports.event('上传回执', code, destination=destination, digest=digest, receipt=True)
            error = str(exc) if isinstance(exc, ValueError) else '回执或镜像待补传，请检查磁盘和网络'
            delivery = dict(errors=[error])
        return self.send_json(dict(result, exchange=delivery))

    def commit_assistant(self, plan, revision):
        lib, result = plan['lib'], plan['result']
        digest, destination = plan['digest'], plan['destination']
        images = prepare_cover_downloads(result['items'])
        ledger = _exchange.ledger
        with _lock:
            if revision != library_revision():
                raise provenance.Conflict('下载期间档案已更新，请重新预览')
            ledger.recover(LIB_PATH)
            if not plan['retry'] and ledger.get(digest):
                raise provenance.Conflict('此操作包已处理')
            with bind_import_covers(lib, result, images) as media_keys:
                result['type'] = 'operation_result'
                result['coverSummary'] = {state: sum(row.get('coverStatus') == state for row in result['items'])
                                          for state in ('replaced', 'created', 'filled', 'skipped', 'failed')}
                if result['changed']:
                    check_library(lib)
                    ledger.stage(digest, result, destination, lib)
                    save_library(lib, media_keys=media_keys)
            result['revision'] = library_revision()
            try:
                ledger.record(digest, result, destination)
                ledger.journal.unlink(missing_ok=True)
            except OSError:
                if not result['changed']:
                    raise
                _exchange.reports.bundle(digest, result['items'], receipt=True)
                _exchange.reports.event('保存回执', 'local', digest=digest, receipt=True)
                return dict(result, exchange=dict(errors=['档案已保存，台账待恢复，请检查磁盘后重试同步']))
        return result

    def handle_mirror(self):
        try:
            lib, revision = exchange_snapshot()
            payload = exchange_sync.encode(assistant_exchange.mirror_snapshot(lib, revision))
        except (ValueError, OSError, TypeError, KeyError):
            return self.send_json({'ok': False, 'error': '镜像生成失败，请检查档案，保留上次镜像'}, 409)
        name = f'mirror_snapshot_{exchange_sync.timestamp()}.json'
        self._send(200, payload, extra_headers={'Content-Disposition': f'attachment; filename="{name}"'})

    def handle_export(self, with_covers):
        if not with_covers:
            with _lock:
                lib = load_library()
            payload = json.dumps(lib, ensure_ascii=False, indent=1).encode("utf-8")
            name = f"archive_{datetime.now().strftime('%Y%m%d_%H%M')}.json"
            return self._send(200, payload, "application/json; charset=utf-8",
                              {"Content-Disposition": f'attachment; filename="{quote(name)}"'})
        with tempfile.TemporaryFile() as output:
            with _lock, _media_lock:
                write_backup_zip(output, load_library())
            length = output.tell()
            output.seek(0)
            name = f"archive_with_covers_{datetime.now():%Y%m%d_%H%M}.zip"
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(length))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.end_headers()
            try:
                shutil.copyfileobj(output, self.wfile, ZIP_CHUNK_SIZE)
            except OSError:
                self.close_connection = True

    def handle_import_zip(self, mode):
        remaining = self.request_length(IMPORT_ZIP_LIMIT)
        if remaining <= 0 or mode not in ("merge", "replace"):
            self.close_connection = True
            raise ValueError("ZIP 文件为空或导入方式不正确")
        # 上传阶段不占用档案锁，完整接收后再进入导入事务。
        with tempfile.TemporaryFile() as upload:
            try:
                while remaining:
                    chunk = self.rfile.read(min(ZIP_CHUNK_SIZE, remaining))
                    if not chunk:
                        raise ValueError("ZIP 上传不完整，请重试")
                    upload.write(chunk)
                    remaining -= len(chunk)
            finally:
                if remaining:
                    self.close_connection = True
            upload.seek(0)
            result = import_zip(upload, mode)
        return self.send_json(result)

    def handle_import(self, body):
        data = body.get("data")
        mode = body.get("mode") or "merge"
        if body.get("zip"):
            b64 = body["zip"]
            if isinstance(b64, str) and b64.startswith("data:") and "," in b64:
                b64 = b64.split(",", 1)[1]
            try:
                raw = base64.b64decode(b64, validate=False)
            except (ValueError, TypeError) as e:
                raise ValueError("zip 内容无法解码") from e
            result = import_zip(io.BytesIO(raw), mode)
        else:
            if isinstance(data, str):
                try:
                    data = json.loads(data.lstrip("\ufeff"))
                except ValueError as e:
                    raise ValueError("备份文件不是合法 JSON") from e
            with _lock:
                result = import_library(data, mode)
        return self.send_json(result)

    def handle_clear_data(self, body):
        """清空个人记录（作品 / 系列 / 封面 / 项目内快照），清空前先整包备份到项目外的 娱乐档案_备份。"""
        if (body.get("confirm") or "").strip() != "清空全部":
            return self.send_json({"ok": False, "error": "确认词不正确，未执行"}, 400)
        with _lock, _media_lock:
            result = clear_data()
        return self.send_json({"ok": True, **result})

    def handle_media_organize(self):
        with _lock, _media_lock:
            lib = load_library()
            plan = media_relocation_plan(lib)
            backup = backup_media_layout(plan[0]) if plan[0] else None
            atomic_write_bytes(MEDIA_LAYOUT_PATH, b"categorized\n")
            result = relocate_media(plan)
        return self.send_json({"ok": True, "backup": backup, **result})

    def handle_media_cleanup(self, expected_token=None):
        with _lock, _media_lock:
            try:
                candidates, counts, token = scan_unused_media()
                if expected_token is None:
                    files = [{"kind": kind, "name": name, "bytes": size, "bucket": bucket}
                             for kind, name, size, _, _, _, bucket in candidates]
                    return self.send_json({"ok": True, "files": files, "bytes": sum(f["bytes"] for f in files),
                                           "folder": MEDIA_STAGING_DIR, "token": token, **counts})
                if token != expected_token or not candidates:
                    return self.send_json({"ok": False, "error": "候选素材已变化，请重新检查"}, 409)
                result = stage_unused_media(candidates)
            except (OSError, ValueError) as e:
                return self.send_json({"ok": False, "error": str(e)}, 409)
        return self.send_json({"ok": True, **result})

    def handle_settings(self, body):
        with _lock:
            lib = load_library()
            if "work_detail_layout" in body:
                layout = body["work_detail_layout"]
                if layout not in ("card", "exhibit", "feature"):
                    raise ValueError("作品详情样式无效")
                lib["settings"]["work_detail_layout"] = layout
            if "home_hidden_work_ids" in body:
                hidden_ids = body["home_hidden_work_ids"]
                if not isinstance(hidden_ids, list) or any(not isinstance(work_id, str) for work_id in hidden_ids):
                    raise ValueError("首页隐藏作品必须是字符串 ID 列表")
                existing_ids = {str(work.get("id") or "").strip() for work in lib["works"]
                                if isinstance(work, dict) and str(work.get("id") or "").strip()}
                normalized_ids = []
                seen = set()
                for work_id in hidden_ids:
                    work_id = work_id.strip()
                    if work_id and work_id in existing_ids and work_id not in seen:
                        normalized_ids.append(work_id)
                        seen.add(work_id)
                lib["settings"]["home_hidden_work_ids"] = normalized_ids
            for k in ("proxy", "proxy_port"):
                if k in body:
                    lib["settings"][k] = body[k]
            if "backup_keep" in body:
                lib["settings"]["backup_keep"] = positive_integer(body["backup_keep"], "备份保留数量必须为正整数")
            if "immersive_background_interval" in body:
                try:
                    interval = int(body["immersive_background_interval"])
                except (TypeError, ValueError):
                    raise ValueError("背景切换间隔必须是 3 到 300 秒")
                if not 3 <= interval <= 300:
                    raise ValueError("背景切换间隔必须是 3 到 300 秒")
                lib["settings"]["immersive_background_interval"] = interval
            if "immersive_background_order" in body:
                order = body["immersive_background_order"]
                if order not in ("ordered", "random"):
                    raise ValueError("背景播放方式无效")
                lib["settings"]["immersive_background_order"] = order
            check_settings(lib["settings"])
            save_library(lib, snapshot=False, media_keys=set())
        return self.send_json({"ok": True, "settings": lib["settings"]})

    def handle_restore(self, body):
        """恢复备份：先校验，再确认，再安全快照，最后原子替换 + 回读校验，失败自动回滚。"""
        kind = body.get("kind") or "write"
        name = os.path.basename(str(body.get("name") or ""))
        if (body.get("confirm") or "") != "恢复":
            return self.send_json({"ok": False, "error": "恢复需要明确确认"}, 400)
        fp = resolve_backup(kind, name)
        if not fp:
            return self.send_json({"ok": False, "error": "备份不存在"}, 404)
        if "revisions" in body and body["revisions"] != restore_revisions(fp):
            return self.send_json({"ok": False, "error": "当前档案或所选备份已变化，请重新预览后再恢复"}, 409)
        try:
            lib, stats = load_backup_payload(fp)
        except Exception as e:
            log_event("backup", "restore", "invalid", f"{name}: {e}", logging.WARNING)
            return self.send_json({"ok": False, "error": f"备份不可用，未执行恢复：{e}"}, 400)
        safety = restore_library(lib)
        log_event("backup", "restore", "ok", f"{name} works={stats['works']}")
        return self.send_json({"ok": True, "count": stats["works"], "series": stats["series"],
                               "safety": safety})

    def handle_backup_preview(self, body):
        """恢复前预览：校验备份、给出当前档案与备份的数量差异和风险提示。"""
        kind = body.get("kind") or "write"
        name = os.path.basename(str(body.get("name") or ""))
        fp = resolve_backup(kind, name)
        if not fp:
            return self.send_json({"ok": False, "error": "备份不存在"}, 404)
        revisions = restore_revisions(fp)
        try:
            _, stats = load_backup_payload(fp)
        except Exception as e:
            return self.send_json({"ok": False, "valid": False,
                                   "error": f"这个备份不可用：{e}"}, 400)
        health = library_health()
        current = {"works": health.get("works", 0), "series": health.get("series", 0),
                   "state": health.get("state")}
        warnings = []
        if health.get("state") == "normal" and stats["works"] < current["works"]:
            warnings.append(f"这个备份比当前档案少 {current['works'] - stats['works']} 部作品，恢复会丢掉这些作品")
        if health.get("state") == "normal" and stats["series"] < current["series"]:
            warnings.append(f"系列会从 {current['series']} 个变成 {stats['series']} 个")
        if stats.get("duplicates"):
            warnings.append(f"备份里有 {stats['duplicates']} 条重复 ID，会保留第一条")
        return self.send_json({"ok": True, "valid": True, "name": name, "kind": kind,
                               "stats": stats, "current": current, "warnings": warnings, "revisions": revisions})

    def handle_recover_new_start(self, body):
        """主档案损坏且没有可用备份时，经用户明确确认后另存损坏文件并新建空档案。"""
        if (body.get("confirm") or "") != "新建空档案":
            return self.send_json({"ok": False, "error": "需要明确确认"}, 400)
        health = library_health()
        if health.get("state") != "corrupt":
            return self.send_json({"ok": False, "error": "当前主档案可以正常读取，不需要新建"}, 400)
        return self.send_json({"ok": True, "corruptCopy": recover_new_start()})

    def handle_undo(self, body):
        """撤销最近一次写操作：回退到最近一份写前快照；快照会被移入 undo-used，连续撤销可继续往前退。"""
        snaps = write_snapshots()
        if not snaps:
            return self.send_json({"ok": False, "error": "没有可撤销的操作"}, 400)
        # 撤销也会覆盖主档案。损坏时只允许经过确认的恢复流程。
        health = library_health()
        if health["state"] == "corrupt":
            raise LibraryCorrupt("主档案结构异常", health["reason"])
        newest = os.path.join(BACKUP_DIR, snaps[-1])
        try:
            lib, stats = load_backup_payload(newest)
        except Exception as e:
            log_event("undo", "load", "invalid", f"{snaps[-1]}: {e}", logging.WARNING)
            return self.send_json({"ok": False, "error": f"上一份快照不可用：{e}"}, 400)
        restore_library(lib, undo_snapshot=newest)
        log_event("undo", "apply", "ok", f"{snaps[-1]} works={stats['works']}")
        return self.send_json({"ok": True, "works": stats["works"],
                               "remaining": len(write_snapshots())})


def _port_alive(port):
    s = socket.socket()
    s.settimeout(0.6)
    try:
        s.connect(("127.0.0.1", port))
        return True
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


class UpdateAwareHTTPServer(ThreadingHTTPServer):
    # Drain existing requests before the installer can replace program files.
    daemon_threads = False

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    if os.name == "nt":
        allow_reuse_address = False

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(8)
        return connection, address


@contextmanager
def service_slot(directory):
    directory.mkdir(exist_ok=True)
    with (directory / "service.lock").open("a+b") as stream:
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
        else:
            yield True


def watch_stop_request(httpd, request, done):
    while not done.wait(0.2):
        if request.is_file() and httpd.updater.begin_stop():
            log_event("service", "stop")
            httpd.shutdown()
            return


def main():
    base = update_release.Path(BASE_DIR)
    control = base / ".pea-control"
    if control.is_symlink() or (control.exists() and update_release.linked(control)):
        print("服务状态目录不能是链接。")
        return 1
    ready = None
    with service_slot(control) as acquired:
        if not acquired:
            print("此项目的服务已经启动，请在桌面控制台打开。")
            return 2
        if update_release.restart_in_progress(base):
            print("此项目正在更新，请稍后再启动。")
            return 2
        if PORT and _port_alive(PORT):
            print(f"端口 {PORT} 已被占用。请用桌面控制台自动选择可用地址。")
            return 2
        try:
            httpd = UpdateAwareHTTPServer(("127.0.0.1", PORT), Handler)
        except OSError as e:
            print(f"无法启动本地服务：{e}")
            return 1
        try:
            httpd.updater = update_release.Coordinator(httpd, BASE_DIR, VERSION, LIB_VERSION)
            pending = httpd.updater.prepare_restart()
            if not pending:
                ready = serve_project(httpd, control)
        finally:
            httpd.server_close()
    if pending:
        # 端口和项目启动锁已释放，由新进程重新载入程序和模块。
        child = update_release.apply_update(pending)
        if child is None:
            return 1
        if not os.environ.get("GRDAG_NO_BROWSER"):
            webbrowser.open(f"http://127.0.0.1:{httpd.server_address[1]}")
        return child.wait()
    if ready:
        ready.touch()
        return 75


def serve_project(httpd, control):
    ensure_dirs()
    corrupt_error = ""
    try:
        work_count = len(load_library()["works"])
        ensure_daily_backup()
    except LibraryCorrupt as e:
        # 损坏时不写盘、不退出：起服务让界面显示恢复入口，所有写操作都会被拒绝。
        work_count = None
        corrupt_error = f"{e.reason}：{e.detail}" if e.detail else e.reason
        log_event("startup", "load", "corrupt", corrupt_error, logging.ERROR)
    httpd.archive_ready = work_count is not None and read_version() == VERSION
    # 安装自检期间不发起同步。自检通过后，首屏仍会走正常的启动同步请求。
    if work_count is not None and not os.environ.get("PEA_UPDATE_INSTANCE"):
        _exchange.start(log_event)
    httpd.upscale = UpscaleJobs()
    desktop_instance = os.environ.get("PEA_DESKTOP_INSTANCE", "")
    if not re.fullmatch(r"[a-f0-9]{32}", desktop_instance):
        desktop_instance = ""
    httpd.instance = os.environ.get("PEA_UPDATE_INSTANCE") or desktop_instance or uuid.uuid4().hex
    port = httpd.server_address[1]
    stop_id = uuid.uuid4().hex
    record = control / "service.json"
    request = control / f"stop-{stop_id}"
    update_release.write_json(record, {"project": BASE_DIR, "pid": os.getpid(), "port": port, "version": VERSION,
                                       "instance": httpd.instance, "stop": stop_id, "desktop": desktop_instance})
    print("=" * 52)
    print("  娱乐档案 · 本地服务")
    print(f"  当前版本：{VERSION}（读取自 VERSION 文件）")
    if VERSION == VERSION_UNKNOWN:
        print("  ｜ 注意：没读到有效的版本号，界面会显示「版本未标注」")
        print("  ｜ 请检查根目录 VERSION：应为一行 1.2.3 这样的内容（允许前导 v）")
    print(f"  数据文件：{LIB_PATH}")
    print(f"  封面目录：{COVER_DIR}")
    print(f"  备份目录：{BACKUP_DIR}")
    print(f"  访问地址：http://127.0.0.1:{port}")
    if work_count is None:
        print("  ｜ 主档案损坏，已停止写入保护原文件")
        print(f"  ｜ 原因：{corrupt_error}")
        print("  ｜ 请在网页里选择「从备份恢复」或确认后「新建空档案」")
    else:
        print(f"  作品数量：{work_count}")
    print("  关闭这个窗口 = 停止服务，数据已写盘")
    log_event("startup", "serve", "ok", f"version={VERSION} port={port}")
    print("=" * 52)
    if not os.environ.get("GRDAG_NO_BROWSER"):
        threading.Timer(1.2, lambda: webbrowser.open(f"http://127.0.0.1:{port}")).start()
    done = threading.Event()
    watcher = threading.Thread(target=watch_stop_request, args=(httpd, request, done), daemon=True)
    watcher.start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        done.set()
        watcher.join()
        httpd.server_close()
        httpd.upscale.stop(closing=True)
        _source_health.flush()
        request.unlink(missing_ok=True)
        record.unlink(missing_ok=True)
    return httpd.updater.ready


if __name__ == "__main__":
    raise SystemExit(main() or 0)



