#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
娱乐档案 · 本地服务端
零第三方依赖，仅用 Python 标准库。默认端口 8777。
职责：数据落盘与备份、元数据抓取与聚合、封面本地化。
"""
import base64
import concurrent.futures
import difflib
import functools
import hashlib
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
import tempfile
import threading
import time
import unicodedata
import uuid
import webbrowser
import zipfile
import zlib
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, unquote, urlparse
from urllib.request import Request, build_opener, ProxyHandler

import update_release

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
BACKGROUND_IMAGE_LIMIT = 20 * 1024 * 1024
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
    (re.compile(r"(?i)(deepseek[_-]?key|api[_-]?key|token|password|secret)\s*[=:：]\s*[^\s,;]+"), r"\1=***"),
    (re.compile(r"sk-[A-Za-z0-9_\-]{8,}"), "sk-***"),
    (re.compile(r"(?i)(authorization\s*[:：]\s*)(\S+)"), r"\1***"),
)


def redact(text):
    """日志脱敏：密钥、令牌、Authorization 一律不进日志。"""
    s = str(text if text is not None else "")
    for pattern, repl in _SECRET_PATTERNS:
        s = pattern.sub(repl, s)
    return s


def log_event(module, operation, result="ok", detail="", level=logging.INFO, exc=None):
    """统一日志入口；写日志失败绝不影响业务。"""
    try:
        msg = f"{module} | {operation} | {result}"
        if detail:
            msg += " | " + redact(detail)
        LOG.log(level, msg, exc_info=exc)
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


class LibraryCorrupt(Exception):
    """主档案存在但读不出来/结构不对：拒绝一切写操作，绝不自动覆盖。"""

    def __init__(self, reason, detail=""):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
UA_BGM = f"GRDAG/{VERSION_ASCII} (https://bgm.tv/)"

CATEGORIES = {
    "anime": {"label": "动漫", "bangumi_type": 2, "sources": ["bangumi", "douban", "anilist"]},
    "manga": {"label": "漫画", "bangumi_type": 1, "sources": ["bangumi", "douban"]},
    "game": {"label": "游戏", "bangumi_type": 4, "sources": ["bangumi", "steam"]},
    "novel": {"label": "网文", "bangumi_type": 1, "sources": ["weread", "web"]},
    "book": {"label": "出版书", "bangumi_type": 1, "sources": ["douban", "bangumi", "weread"]},
    "movie": {"label": "影视剧", "bangumi_type": 6, "sources": ["bangumi", "douban", "cinemeta", "bilibili"]},
    "shortdrama": {"label": "短剧", "bangumi_type": 6, "sources": ["hongguo"]},
}

STATUS_ORDER = ["not_started", "planned", "active", "completed", "paused", "dropped"]
STATUS_LABELS = {
    "anime": {"not_started": "未开始", "planned": "想看", "active": "追番中", "completed": "已看完", "paused": "搁置", "dropped": "弃坑"},
    "manga": {"not_started": "未开始", "planned": "想看", "active": "在看", "completed": "已看完", "paused": "搁置", "dropped": "弃坑"},
    "game": {"not_started": "未开始", "planned": "想玩", "active": "在玩", "completed": "已通关", "paused": "搁置", "dropped": "弃坑"},
    "novel": {"not_started": "未开始", "planned": "想读", "active": "在读", "completed": "已读完", "paused": "搁置", "dropped": "弃坑"},
    "book": {"not_started": "未开始", "planned": "想读", "active": "在读", "completed": "已读完", "paused": "搁置", "dropped": "弃坑"},
    "movie": {"not_started": "未开始", "planned": "想看", "active": "在看", "completed": "已看完", "paused": "搁置", "dropped": "弃坑"},
    "shortdrama": {"not_started": "未开始", "planned": "想看", "active": "在追", "completed": "已看完", "paused": "搁置", "dropped": "弃坑"},
}
SOURCE_LABELS = {"bangumi": "Bangumi", "douban": "豆瓣", "weread": "微信读书", "steam": "Steam",
                 "bilibili": "B站", "cinemeta": "Cinemeta", "web": "搜索引擎", "anilist": "AniList",
                 "manual": "手动", "link": "链接解析", "hongguo": "红果", "tmdb": "TMDB",
                 "youshu": "优书网"}
SERIES_KINDS = {"mixed": "跨媒介系列", "single": "单一媒介系列", "bookset": "丛书"}
SERIES_ROLES = {"main": "正传", "sequel": "续作", "side": "外传", "adaptation": "改编",
                "remake": "重制", "port": "移植", "collection": "合集", "dlc": "DLC", "crossover": "联动"}
SERIES_STATUS_LABELS = {"not_started": "未开始", "planned": "计划中", "active": "进行中",
                        "completed": "全系列完成", "paused": "搁置", "dropped": "多数弃坑"}

CATEGORY_ALIASES = {
    **{key: key for key in CATEGORIES},
    "动漫": "anime", "动画": "anime", "番剧": "anime", "番": "anime", "动画片": "anime",
    "漫画": "manga",
    "游戏": "game", "主机游戏": "game", "单机": "game",
    "网文": "novel", "网络小说": "novel", "小说": "novel",
    "出版书": "book", "图书": "book", "书": "book", "书籍": "book",
    "影视剧": "movie", "影视": "movie", "电影": "movie", "电视剧": "movie", "剧集": "movie",
    "电视剧/电影": "movie", "短剧": "shortdrama", "微短剧": "shortdrama",
}
STATUS_ALIASES = {
    "未开始": "not_started", "计划中": "planned", "想看": "planned", "想玩": "planned", "想读": "planned",
    "进行中": "active", "在看": "active", "在读": "active", "在玩": "active", "追番中": "active",
    "追更中": "active", "在追": "active", "正在追": "active", "观看中": "active",
    "已完成": "completed", "已看完": "completed", "已读完": "completed", "已通关": "completed", "完成": "completed",
    "看完": "completed", "读完": "completed", "通关": "completed",
    "搁置": "paused", "暂停": "paused", "弃坑": "dropped", "放弃": "dropped", "弃了": "dropped",
}
CSV_HEAD_ALIASES = {
    "标题": "标题", "名称": "标题", "书名": "标题", "作品": "标题", "作品名": "标题",
    "分类": "分类", "类型": "分类", "类别": "分类",
    "原名": "原名", "原书名": "原名", "原文名": "原名", "日文名": "原名",
    "年份": "年份", "年代": "年份", "年": "年份",
    "评分": "评分", "分数": "评分", "打分": "评分",
    "标签": "标签", "tag": "标签", "tags": "标签",
    "简介": "简介", "描述": "简介", "内容简介": "简介",
    "日期": "经历日期", "时间": "经历日期", "经历日期": "经历日期", "记录日期": "经历日期",
    "状态": "经历状态", "经历状态": "经历状态",
    "内容": "经历内容", "经历": "经历内容", "记录": "经历内容", "备注": "经历内容", "经历内容": "经历内容",
}


def parse_date_loose(value):
    """把 2024-05-01 / 2024/5/1 / 2024年5月1日 / 2024-05 / 2024 统一成 YYYY-MM-DD。"""
    s = str(value or "").strip()
    if not s:
        return ""
    parts = re.fullmatch(r"(\d{4})(?:[-/.](\d{1,2})(?:[-/.](\d{1,2}))?)?", s)
    if not parts:
        parts = re.fullmatch(r"(\d{4})年(?:(\d{1,2})月(?:(\d{1,2})日?)?)?", s)
    try:
        if parts:
            year, month, day = parts.groups()
            return datetime(int(year), int(month or 1), int(day or 1)).date().isoformat()
        if re.match(r"^\d{4}-\d{2}-\d{2}[T ]", s):
            return datetime.fromisoformat(s).date().isoformat()
    except ValueError:
        return ""
    return ""


def record_date(value, title):
    if value is None or not str(value).strip():
        return ""
    date = parse_date_loose(value)
    if not date:
        raise ValueError(f"《{title}》的经历日期无效「{value}」，请修正或留空后重试")
    return date


def status_from_label(label, category):
    t = str(label or "").strip()
    if not t:
        return None
    if t in STATUS_ORDER:
        return t
    for k, v in STATUS_LABELS.get(category, {}).items():
        if v == t:
            return k
    return STATUS_ALIASES.get(t)


def rating_score(value, *, strict=False):
    """统一半分步进。TMDB 初评越界须报错，普通评分沿用上下限。"""
    if isinstance(value, bool):
        raise ValueError("分数格式不正确")
    try:
        number = float(value)
        score = round(number * 2) / 2
    except (TypeError, ValueError, OverflowError) as e:
        raise ValueError("分数格式不正确") from e
    if strict and not 0 <= number <= 10:
        raise ValueError("初始评分超出范围")
    return max(0, min(10, score))


def optional_score(value):
    # 手动录入和旧记录允许只录入资料，跳过缺失或无法识别的初评。
    if value in (None, ""):
        return None
    try:
        return rating_score(value)
    except ValueError:
        return None


def record_rating(item, score, reason):
    previous = item.get("rating")
    if previous is not None and abs(previous - score) < 1e-9:
        return False
    if not isinstance(reason, str):
        raise ValueError("评分理由必须是文本")
    item["rating"] = score
    item["ratingHistory"].append({"at": now_iso(), "score": score, "prev": previous, "reason": reason.strip()})
    return True


def make_experience(date, status, content, *, series=False, images=None):
    if content is None:
        content = ""
    if not isinstance(content, str):
        raise ValueError("经历内容必须是文本")
    record = {"id": new_id("se_" if series else "e_"), "createdAt": now_iso(),
              "date": date, "status": status, "content": content.strip()}
    if images:
        record["imageUrls"] = images
    return record


def add_experience(item, body, *, series):
    status = body.get("status") or ("" if series else "active")
    if status and status not in STATUS_ORDER:
        raise ValueError("状态不合法")
    images = [] if series else experience_image_urls(body.get("imageUrls", []))
    date = record_date(body.get("date"), item.get("name" if series else "title"))
    record = make_experience(date or datetime.now().strftime("%Y-%m-%d"), status, body.get("content"),
                             series=series, images=images)
    if not record["content"] and not images and not date:
        raise ValueError("经历内容不能为空")
    item["experiences"].append(record)
    return {url.lstrip("/") for url in images}


# ---------------------------------------------------------------- CSV / JSON 旧记录
def record_tags(value):
    if value is None:
        return []
    if isinstance(value, str):
        value = re.split(r"[，,、;；]", value)
    if not isinstance(value, list) or not all(isinstance(tag, str) for tag in value):
        raise ValueError("标签必须是文本或文本列表")
    return [tag.strip() for tag in value if tag.strip()]


def record_group(groups, row, rating):
    """同分类、同标题的多行资料取各字段首个有效值，经历保持原始顺序。"""
    key = (row["category"], row["title"])
    if key not in groups:
        groups[key] = {**row, "rating": None, "experiences": [], "userFields": {}}
    group = groups[key]
    for field in ("originalTitle", "year", "tags", "summary"):
        if not group[field]:
            group[field] = row[field]
    if group["rating"] is None:
        group["rating"] = optional_score(rating)
    return group


def add_record_entry(group, date, status, content):
    date = record_date(date, group["title"])
    content = str(content or "").strip()
    if date or content:
        state = status_from_label(status, group["category"]) or "active"
        group["experiences"].append({"date": date, "status": state, "content": content})


def parse_records(text):
    """解析旧记录：CSV（表头宽松）或 JSON 数组。返回分组后的条目列表。"""
    text = (text or "").lstrip("\ufeff").strip()
    if not text:
        return []
    groups = {}
    if text[0] in "[{":
        data = json.loads(text)
        if isinstance(data, dict):
            data = data.get("works") or data.get("items") or [data]
        for item in data:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or item.get("标题") or "").strip()
            if not title:
                continue
            cat = CATEGORY_ALIASES.get(str(item.get("category") or item.get("分类") or "").strip(), "book")
            g = record_group(groups, {
                "category": cat, "title": title,
                "originalTitle": str(item.get("originalTitle") or item.get("原名") or "").strip(),
                "year": str(item.get("year") or item.get("年份") or "").strip(),
                "tags": record_tags(item.get("tags")), "summary": str(item.get("summary") or item.get("简介") or "").strip(),
            }, item.get("rating"))
            uf = item.get("userFields") or {}
            if isinstance(uf, dict):
                for k, v in uf.items():
                    if str(v).strip():
                        g["userFields"].setdefault(str(k), str(v).strip())
            elif isinstance(uf, list):
                for p in uf:
                    if isinstance(p, dict) and str(p.get("key") or "").strip() and str(p.get("value") or "").strip():
                        g["userFields"].setdefault(str(p["key"]).strip(), str(p["value"]).strip())
            for e in (item.get("experiences") or []):
                if not isinstance(e, dict):
                    raise ValueError(f"《{title}》的经历格式不正确")
                add_record_entry(g, e.get("date"), e.get("status"), e.get("content"))
        return list(groups.values())

    reader = csv.reader(io.StringIO(text))
    rows = list(reader)
    if not rows:
        return []
    head = [CSV_HEAD_ALIASES.get(str(c).strip().lower(), str(c).strip().lower()) for c in rows[0]]
    known = {"标题", "分类", "原名", "年份", "评分", "标签", "简介", "经历日期", "经历状态", "经历内容"}
    extra = [i for i, h in enumerate(head) if h not in known]
    for row in rows[1:]:
        rec = {}
        for i, cell in enumerate(row):
            if i >= len(head):
                break
            rec[head[i]] = str(cell).strip()
        extras = {}
        for i in extra:
            if i < len(row) and str(row[i]).strip():
                extras[head[i]] = str(row[i]).strip()
        title = (rec.get("标题") or "").strip()
        if not title:
            continue
        cat = CATEGORY_ALIASES.get((rec.get("分类") or "").strip(), "book")
        g = record_group(groups, {
            "category": cat, "title": title,
            "originalTitle": rec.get("原名") or "",
            "year": rec.get("年份") or "",
            "tags": record_tags(rec.get("标签")),
            "summary": rec.get("简介") or "",
        }, rec.get("评分"))
        for k, v in extras.items():
            g["userFields"].setdefault(k, v)
        add_record_entry(g, rec.get("经历日期"), rec.get("经历状态"), rec.get("经历内容"))
    return list(groups.values())


def merge_record_group(work, group):
    changed = False
    for field in ("originalTitle", "year", "summary", "tags"):
        if not work.get(field) and group[field]:
            work[field] = group[field]
            changed = True
    keys = {field.get("key") for field in work["userFields"]}
    for key, value in group["userFields"].items():
        if key not in keys:
            work["userFields"].append({"key": key, "value": value})
            changed = True
    if work.get("rating") is None and group["rating"] is not None:
        record_rating(work, group["rating"], "导入初评")
        changed = True
    seen = {(e.get("date") or "", (e.get("content") or "").strip(), e.get("status") or "active")
            for e in work["experiences"]}
    added = 0
    for entry in group["experiences"]:
        key = (entry["date"], entry["content"], entry["status"])
        if key not in seen:
            work["experiences"].append(make_experience(**entry))
            seen.add(key)
            added += 1
    return changed or added > 0, added


def import_records(lib, groups):
    """调用方持有档案锁。匹配同名作品时沿用档案中的第一条，整批最多提交一次。"""
    index = {}
    for work in lib["works"]:
        index.setdefault((work.get("category"), work["title"].strip()), work)
    created = updated = added = 0
    for group in groups:
        key = (group["category"], group["title"])
        work = index.get(key)
        is_new = work is None
        if is_new:
            work = normalize_work({"category": group["category"], "title": group["title"],
                                   "source": {"name": "manual", "label": "导入"}})
            lib["works"].append(work)
            index[key] = work
            created += 1
        changed, count = merge_record_group(work, group)
        added += count
        if changed and not is_new:
            updated += 1
            work["updatedAt"] = now_iso()
    if created or updated:
        save_library(lib, media_keys=set())
    return {"ok": True, "created": created, "updated": updated, "experiences": added, "works": len(lib["works"])}


_lock = threading.Lock()
_media_lock = threading.RLock()


# ---------------------------------------------------------------- 基础工具
def now_iso():
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def new_id(prefix):
    return prefix + uuid.uuid4().hex[:10]


def ensure_dirs():
    for d in (DATA_DIR, COVER_DIR, AUDIO_DIR, IMAGE_CACHE_DIR, BACKUP_DIR, DAILY_BACKUP_DIR,
              PRE_RESTORE_DIR, UNDO_USED_DIR, WEB_DIR, LOG_DIR):
        os.makedirs(d, exist_ok=True)


@contextmanager
def atomic_output(path):
    """在同一目录写完并同步临时文件后，再原子替换目标。"""
    temp = tempfile.NamedTemporaryFile(mode="wb", dir=os.path.dirname(path),
                                       prefix=os.path.basename(path) + ".tmp-", delete=False)
    try:
        with temp as output:
            yield output
            output.flush()
            os.fsync(output.fileno())
        os.replace(temp.name, path)
    except Exception:
        try:
            os.remove(temp.name)
        except OSError as e:
            log_event("storage", "remove-temp", "fail", str(e), logging.WARNING)
        raise


def atomic_write_bytes(path, data):
    with atomic_output(path) as output:
        output.write(data)


def file_revision(path):
    info = os.stat(path)
    return f"{info.st_ino}:{info.st_mtime_ns}:{info.st_size}"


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


# ---------------------------------------------------------------- 档案格式
LIB_VERSION = 2


def default_settings():
    return {"proxy": "auto", "proxy_port": "7897", "backup_keep": 30,
            "immersive_background_interval": 12, "immersive_background_order": "ordered",
            "work_detail_layout": "card", "home_hidden_work_ids": []}


def default_library():
    return {"version": LIB_VERSION, "works": [], "series": [], "settings": default_settings()}


def positive_integer(value, error):
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is not int or value < 1:
        raise ValueError(error)
    return value


def library_version(lib):
    """早期档案可以缺版本或用十进制字符串存储版本号。"""
    version = positive_integer(lib.get("version", LIB_VERSION), "档案版本格式不正确")
    if version > LIB_VERSION:
        raise ValueError(f"档案版本 {version} 比当前程序支持的 {LIB_VERSION} 新")
    return version


def check_settings(settings):
    if not isinstance(settings, dict):
        raise ValueError("settings 格式不正确")
    if not isinstance(settings.get("proxy", "auto"), str):
        raise ValueError("proxy 格式不正确")


def check_item_id(ident):
    if not isinstance(ident, str) or not ident or ident != ident.strip():
        raise ValueError("缺少有效 id")


def check_series_links(links):
    if not isinstance(links, list):
        raise ValueError("seriesLinks 不是列表")
    for link in links:
        if not isinstance(link, dict) or not isinstance(link.get("id"), str) or not link["id"].strip():
            raise ValueError("系列关联缺少 id")


def check_score(value):
    if value is not None and (type(value) not in (float, int) or not 0 <= value <= 10):
        raise ValueError("评分必须是 0 到 10 的数字")


def check_library_item(item, collection):
    """检查视图和局部编辑会直接访问的结构，保留缺省字段和无编号的旧经历。"""
    if not isinstance(item, dict):
        raise ValueError("格式不正确")
    check_item_id(item.get("id"))
    check_score(item.get("rating"))
    if not isinstance(item.get("cover", ""), str):
        raise ValueError("cover 必须是文本")
    history = item.get("ratingHistory", [])
    if not isinstance(history, list):
        raise ValueError("ratingHistory 不是列表")
    for record in history:
        if (not isinstance(record, dict) or not isinstance(record.get("at", ""), str)
                or not isinstance(record.get("date", ""), str)):
            raise ValueError("评分记录格式不正确")
    entries = item.get("experiences", [])
    if not isinstance(entries, list):
        raise ValueError("experiences 不是列表")
    for entry in entries:
        if (not isinstance(entry, dict) or not isinstance(entry.get("id", ""), str)
                or not isinstance(entry.get("date", ""), str) or not isinstance(entry.get("createdAt", ""), str)):
            raise ValueError("经历格式不正确")
    if collection == "works":
        if not isinstance(item.get("category", ""), str) or not isinstance(item.get("title", ""), str):
            raise ValueError("作品分类和标题必须是文本")
        check_series_links(item.get("seriesLinks", []))
    else:
        if not isinstance(item.get("kind", ""), str):
            raise ValueError("系列类型必须是文本")
        order = item.get("memberOrder", [])
        if not isinstance(order, list) or not all(isinstance(wid, str) for wid in order):
            raise ValueError("memberOrder 列表格式不正确")


def check_library(lib):
    """只读检查。备份导入另行校验可编辑字段、重复 ID 和素材。"""
    if not isinstance(lib, dict):
        raise ValueError("顶层不是 JSON 对象")
    if not isinstance(lib.get("works"), list):
        raise ValueError("缺少 works 列表")
    if not isinstance(lib.get("series", []), list):
        raise ValueError("series 不是列表")
    library_version(lib)
    check_settings(lib.get("settings", {}))
    for key in ("works", "series"):
        for index, item in enumerate(lib.get(key, []), 1):
            try:
                check_library_item(item, key)
            except ValueError as error:
                raise ValueError(f"{key} 第 {index} 条：{error}") from error


def fill_item_defaults(item):
    item.setdefault("rating", None)
    item.setdefault("ratingHistory", [])
    item.setdefault("experiences", [])


def fill_library_defaults(lib):
    """为已校验的档案补齐缺省值，只在内存中操作。"""
    lib["version"] = library_version(lib)
    settings = lib.setdefault("settings", {})
    for key, value in default_settings().items():
        settings.setdefault(key, value)
    for work in lib["works"]:
        work.setdefault("title", "")
        for key in ("tags", "aliases", "creators", "infobox", "userFields", "seriesLinks"):
            work.setdefault(key, [])
        fill_item_defaults(work)
    for series in lib.setdefault("series", []):
        fill_item_defaults(series)
    return lib


# ---------------------------------------------------------------- 存储层
def library_revision():
    return file_revision(LIB_PATH)


def read_library_file(path):
    """只读解析及结构检查。原始内容用于回读核对和素材引用扫描。"""
    with open(path, "r", encoding="utf-8") as f:
        lib = json.load(f)
    check_library(lib)
    return lib


def load_library():
    """只有首次运行允许创建空档案。已存在的文件读取失败时保留原件。"""
    try:
        return fill_library_defaults(read_library_file(LIB_PATH))
    except FileNotFoundError:
        lib = default_library()
        write_library(lib)
        log_event("storage", "create", "ok", "首次运行，已创建空档案")
        return lib
    except Exception as e:
        detail = f"{type(e).__name__}: {e}"
        reason = "主档案结构异常" if type(e) is ValueError else "主档案无法解析"
        log_event("storage", "load", "corrupt", detail, logging.ERROR)
        raise LibraryCorrupt(reason, detail) from e


def library_health():
    """备份预览和损坏恢复使用的只读体检结果：normal / corrupt / missing。"""
    try:
        lib = read_library_file(LIB_PATH)
        return {"state": "normal", "works": len(lib["works"]), "series": len(lib.get("series", []))}
    except FileNotFoundError:
        return {"state": "missing"}
    except Exception as e:
        return corrupt_library_info(e)


def corrupt_library_info(error):
    try:
        info = os.stat(LIB_PATH)
        size = info.st_size
        mtime = datetime.fromtimestamp(info.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
    except (OSError, OverflowError, ValueError):
        size, mtime = 0, ""
    return {"state": "corrupt", "reason": str(error), "size": size, "mtime": mtime,
            "error_detail": f"{type(error).__name__}: {error}"}


# ---------------------------------------------------------------- 快照命名与保留
def snapshot_time(name):
    """文件名已匹配快照格式。无效的日历日期留给用户手动处理。"""
    stamp = name.partition("_")[2].removesuffix(".json")
    date, _, clock = stamp.partition("_")
    if clock:
        # 秒级和微秒级旧文件名都转成 Python 3.9 可直接解析的 ISO 格式。
        seconds = clock[4:].replace("_", ".")
        stamp = f"{date[:4]}-{date[4:6]}-{date[6:]}T{clock[:2]}:{clock[2:4]}:{seconds}"
    try:
        return datetime.fromisoformat(stamp)
    except ValueError:
        return None


def snapshot_names(folder, pattern):
    with os.scandir(folder) as entries:
        return [entry.name for entry in entries
                if pattern.fullmatch(entry.name) and entry.is_file(follow_symlinks=False)
                and snapshot_time(entry.name) is not None]


def all_write_snapshots():
    return sorted(snapshot_names(BACKUP_DIR, WRITE_SNAPSHOT))


def undo_boundary():
    try:
        return set(Path(UNDO_BOUNDARY).read_text(encoding="utf-8").splitlines())
    except FileNotFoundError:
        return set()


def snapshot_path(folder, prefix):
    """调用方持有档案锁。让写前快照的文件名顺序与提交顺序一致，兼容旧秒级文件名。"""
    stamp = datetime.now()
    pattern = "%Y%m%d_%H%M%S_%f"
    excluded = set()
    if folder == BACKUP_DIR:
        excluded = undo_boundary()
        latest = max(snapshot_names(folder, WRITE_SNAPSHOT), default="")
        if latest:
            stamp = max(stamp, snapshot_time(latest) + timedelta(microseconds=1))
    while True:
        name = f"{prefix}_{stamp.strftime(pattern)}.json"
        path = os.path.join(folder, name)
        if name not in excluded and not os.path.lexists(path):
            return path
        stamp += timedelta(microseconds=1)


def copy_snapshot(folder, prefix, operation):
    # 包括损坏主档案的安全快照，必须逐字节保留原件。
    try:
        ensure_dirs()
        path = snapshot_path(folder, prefix)
        atomic_write_bytes(path, Path(LIB_PATH).read_bytes())
        log_event("backup", operation, "ok", os.path.basename(path))
        return path
    except Exception as e:
        log_event("backup", operation, "fail", f"{type(e).__name__}: {e}", logging.ERROR)
        return None


def snapshot_library(keep, *, defer_cleanup=False):
    path = copy_snapshot(BACKUP_DIR, "library", "snapshot")
    if path and not defer_cleanup:
        cleanup_write_snapshots(keep)
    return path


def snapshot_before_restore(tag="恢复"):
    """恢复和撤销的安全快照独立保留。"""
    return copy_snapshot(PRE_RESTORE_DIR, f"{tag}前", "pre-restore")


def trim_snapshots(folder, names, keep):
    limit = max(1, int(keep))
    for name in names[:-limit]:
        os.remove(os.path.join(folder, name))


def cleanup_write_snapshots(keep):
    try:
        trim_snapshots(BACKUP_DIR, all_write_snapshots(), keep or 30)
    except (OSError, TypeError, ValueError, OverflowError) as e:
        log_event("backup", "cleanup-write", "fail", str(e), logging.WARNING)


@contextmanager
def pending_snapshot(lib, previous):
    """调用方持有档案锁。提交成功后再淘汰旧快照，失败时只清理本次多出的快照。"""
    keep = lib.get("settings", {}).get("backup_keep", 30)
    path = snapshot_library(keep, defer_cleanup=True)
    if not path:
        raise OSError("无法创建写前快照，已取消保存，请检查磁盘空间和备份目录")
    try:
        yield
    except Exception:
        try:
            if library_revision() == previous:
                os.remove(path)
        except OSError as e:
            log_event("backup", "snapshot-rollback", "fail", str(e), logging.WARNING)
        raise
    cleanup_write_snapshots(keep)


def write_library(lib, *, media_keys=None):
    ensure_dirs()
    # 主档案按字段换行，使用标准库的快速编码路径。导出文件单独保留层级缩进。
    raw = json.dumps(lib, ensure_ascii=False, separators=(",\n", ": ")).encode("utf-8")
    atomic_write_bytes(LIB_PATH, raw)
    organize_saved_media(lib, media_keys)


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


def save_library(lib, snapshot=True, *, media_keys=None, staged_media=None):
    ensure_dirs()
    try:
        previous = library_revision()
    except FileNotFoundError:
        previous = None
    with (pending_snapshot(lib, previous) if snapshot and previous else nullcontext()):
        # 写入失败时先撤回本次补入的素材，提交成功后再清理旧快照和读取版本。
        with (staged_media if staged_media is not None else nullcontext()):
            write_library(lib, media_keys=media_keys)
    log_event("storage", "save", "ok", f"works={len(lib.get('works') or [])}")
    ensure_daily_backup()
    try:
        revision = library_revision()
    except OSError as e:
        # 已原子替换成功，缺少版本时前端会重新读取完整档案。
        log_event("storage", "revision", "fail", str(e), logging.WARNING)
        revision = None
    return {"baseRevision": previous, "revision": revision}


# ---------------------------------------------------------------- 自动备份（每日 15 天）
def daily_backup_path(day=None):
    name = (day or datetime.now().strftime("%Y-%m-%d"))
    return os.path.join(DAILY_BACKUP_DIR, f"library_{name}.json")


def cleanup_daily(keep=DAILY_KEEP, *, current=None):
    """时钟回拨时，刚成功写入的当日备份也要留在保留范围内。"""
    try:
        names = snapshot_names(DAILY_BACKUP_DIR, DAILY_SNAPSHOT)
        names.sort(key=lambda name: (name == current, name))
        trim_snapshots(DAILY_BACKUP_DIR, names, keep)
    except Exception as e:
        log_event("backup", "cleanup", "fail", f"{type(e).__name__}: {e}", logging.WARNING)


def ensure_daily_backup(force=False):
    """今天还没有自动备份就补一份；失败时返回 None，并且不触发任何清理。"""
    try:
        if not os.path.exists(LIB_PATH):
            return None
        ensure_dirs()
        dst = daily_backup_path()
        if os.path.exists(dst) and not force:
            return dst
        raw = Path(LIB_PATH).read_bytes()
        check_library(json.loads(raw.decode("utf-8")))
        atomic_write_bytes(dst, raw)
        log_event("backup", "daily", "ok", os.path.basename(dst))
        cleanup_daily(current=os.path.basename(dst))
        return dst
    except Exception as e:
        log_event("backup", "daily", "fail", f"{type(e).__name__}: {e}", logging.WARNING)
        return None


def reset_undo_history():
    # 快照仍按原有规则保留，可手动恢复。按文件名记录边界，兼容系统时钟回拨。
    names = all_write_snapshots()
    if names:
        atomic_write_bytes(UNDO_BOUNDARY, "\n".join(names).encode("utf-8"))


def write_snapshots():
    """只返回上次成功恢复或新建空档案之后可连续撤销的快照。"""
    try:
        names = all_write_snapshots()
        excluded = undo_boundary()
        return [name for name in names if name not in excluded]
    except (OSError, UnicodeError):
        return []


def managed_snapshots():
    """只处理应用生成的四类快照，保留手工文件和素材整理包。"""
    for folder, pattern in ((BACKUP_DIR, WRITE_SNAPSHOT), (DAILY_BACKUP_DIR, DAILY_SNAPSHOT),
                            (PRE_RESTORE_DIR, SAFETY_SNAPSHOT), (UNDO_USED_DIR, WRITE_SNAPSHOT)):
        if media_directory(folder):
            for name in snapshot_names(folder, pattern):
                path = os.path.join(folder, name)
                if media_file_info(path):
                    yield path


# ---------------------------------------------------------------- 备份清单 / 校验
BACKUP_KINDS = {
    "write": (BACKUP_DIR, "写前快照"),
    "daily": (DAILY_BACKUP_DIR, "每日自动备份"),
    "pre-restore": (PRE_RESTORE_DIR, "恢复前安全快照"),
}


def list_backups(limit=60, *, strict=False):
    """只读三类目录和文件属性。首页允许部分目录暂时不可读，手动刷新时报告失败。"""
    items = []
    for kind, (folder, label) in BACKUP_KINDS.items():
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if not entry.name.endswith(".json"):
                        continue
                    try:
                        info = entry.stat()
                    except FileNotFoundError:
                        continue
                    except OSError:
                        if strict:
                            raise
                        continue
                    if stat.S_ISREG(info.st_mode):
                        items.append((info.st_mtime_ns, entry.name, kind, label, info.st_size))
        except FileNotFoundError:
            continue
        except OSError:
            if strict:
                raise
    items.sort(reverse=True)
    return [{"time": datetime.fromtimestamp(mtime / 1e9).strftime("%Y-%m-%d %H:%M:%S"),
             "name": name, "kind": kind, "label": label, "size": size}
            for mtime, name, kind, label, size in items[:limit]]


def resolve_backup(kind, name):
    """把 (类型, 文件名) 还原成磁盘路径；只允许三类目录里的 .json，挡住路径穿越。"""
    folder, _ = BACKUP_KINDS.get(kind or "write", BACKUP_KINDS["write"])
    base = os.path.basename(str(name or ""))
    if not base or not base.endswith(".json"):
        return None
    path = os.path.join(folder, base)
    if not os.path.isfile(path):
        return None
    return path


def check_backup_item(item):
    """校验编辑、排序和统计依赖的字段，兼容缺省字段和旧版单图背景。"""
    def check_list(record, key, element_type):
        values = record.get(key, [])
        if not isinstance(values, list) or not all(isinstance(v, element_type) for v in values):
            raise ValueError(f"{key} 列表格式不正确")
        return values

    def check_text(record, *keys):
        for key in keys:
            if key in record and not isinstance(record[key], str):
                raise ValueError(f"{key} 必须是文本")

    if type(item.get("year")) is int:
        item["year"] = str(item["year"])
    check_text(item, "title", "name", "originalTitle", "category", "kind", "year", "cover",
               "summary", "note", "createdAt", "updatedAt")
    if not isinstance(item.get("source", {}), dict):
        raise ValueError("source 格式不正确")
    for key in ("tags", "aliases", "memberOrder", "immersiveBackgroundUrls"):
        check_list(item, key, str)
    for creator in check_list(item, "creators", dict):
        check_text(creator, "name", "role")
    for key in ("infobox", "userFields"):
        for field in check_list(item, key, dict):
            check_text(field, "key")
    links = item.get("seriesLinks", [])
    check_series_links(links)
    for link in links:
        check_text(link, "role")
    check_score(item.get("rating"))
    for entry in check_list(item, "ratingHistory", dict):
        check_text(entry, "date", "at", "reason")
        check_score(entry.get("score"))
        check_score(entry.get("prev"))
    for entry in check_list(item, "experiences", dict):
        check_text(entry, "id", "date", "createdAt", "content", "status")
        check_list(entry, "imageUrls", str)
    apply_immersive_background(item, item)
    apply_bgm(item, item)


def validate_backup(data, *, merge=False, allow_duplicate_works=False):
    if not isinstance(data, dict) or not isinstance(data.get("works"), list):
        raise ValueError("备份文件缺少 works 列表")
    data["version"] = library_version(data)
    settings = data.get("settings", {})
    check_settings(settings)
    if "backup_keep" in settings:
        settings["backup_keep"] = positive_integer(settings["backup_keep"], "备份保留数量必须为正整数")
    hidden = settings.get("home_hidden_work_ids", [])
    if not isinstance(hidden, list) or not all(isinstance(wid, str) for wid in hidden):
        raise ValueError("首页隐藏作品必须是字符串 ID 列表")
    for key, prefix in (("works", "w_"), ("series", "s_")):
        items = data.get(key, [])
        if not isinstance(items, list):
            raise ValueError(f"备份 {key} 必须是列表")
        seen = set()
        for index, item in enumerate(items, 1):
            label = f"{key} 第 {index} 条"
            if not isinstance(item, dict):
                raise ValueError(f"{label} 格式不正确")
            if merge and item.get("id") in (None, ""):
                item["id"] = new_id(prefix)
            ident = item.get("id")
            try:
                check_item_id(ident)
                if ident in seen and not (key == "works" and allow_duplicate_works):
                    raise ValueError(f"id 重复：{ident}")
                seen.add(ident)
                check_backup_item(item)
            except ValueError as e:
                raise ValueError(f"{label}：{e}") from e
    # Python 的 JSON 解析器允许 NaN 和 Infinity，浏览器读取档案时会拒绝它们。
    json.dumps(data, allow_nan=False)


def load_backup_payload(path):
    """读取并校验备份文件，返回 (标准化档案, 统计)。不合法抛 ValueError。"""
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    validate_backup(data, allow_duplicate_works=True)
    lib = fill_library_defaults(data)
    seen, kept, dup = set(), [], 0
    for w in lib["works"]:
        wid = str(w.get("id") or "").strip()
        if wid in seen:
            dup += 1
            continue
        seen.add(wid)
        kept.append(w)
    lib["works"] = kept
    stats = {
        "works": len(kept),
        "series": len(lib.get("series") or []),
        "rated": sum(1 for w in kept if w.get("rating") is not None),
        "duplicates": dup,
        "latest": max((str((w.get("updatedAt") or w.get("createdAt") or "")) for w in kept), default=""),
    }
    return lib, stats


def restore_revisions(path):
    try:
        main = library_revision()
    except FileNotFoundError:
        main = None
    return {"library": main, "backup": file_revision(path)}


def verify_saved_library(expected):
    if read_library_file(LIB_PATH) != expected:
        raise ValueError("写入后回读的档案与预期内容不一致")


def restore_library(lib, *, undo_snapshot=None):
    """调用方持有档案锁。回读成功后才更新撤销历史，最后整理素材。"""
    tag = "撤销" if undo_snapshot else "恢复"
    safety = snapshot_before_restore(tag)
    if not safety:
        raise OSError(f"未能创建{tag}前安全快照，已取消{tag}")
    try:
        write_library(lib, media_keys=set())
    except Exception as e:
        raise OSError(f"{tag}写入失败：{e}") from e
    try:
        verify_saved_library(lib)
        if undo_snapshot:
            target = os.path.join(UNDO_USED_DIR, os.path.basename(undo_snapshot))
            if os.path.lexists(target):
                target = snapshot_path(UNDO_USED_DIR, "library")
            os.replace(undo_snapshot, target)
        else:
            reset_undo_history()
    except Exception as e:
        try:
            atomic_write_bytes(LIB_PATH, Path(safety).read_bytes())
        except OSError as rollback_error:
            log_event("backup", tag, "rollback-fail", str(rollback_error), logging.CRITICAL)
            raise OSError(f"{tag}失败，回滚也失败，请手动使用安全快照 {os.path.basename(safety)}") from rollback_error
        raise OSError(f"{tag}失败，已回滚到{tag}前状态：{e}") from e
    organize_saved_media(lib, None)
    return os.path.basename(safety)


def recover_new_start():
    """调用方已确认主档案损坏并持有档案锁。另存原件后再重建。"""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    corrupt_copy = os.path.join(DATA_DIR, f"library.corrupt-{stamp}.json")
    if os.path.lexists(corrupt_copy):
        corrupt_copy = os.path.join(DATA_DIR, f"library.corrupt-{stamp}-{uuid.uuid4().hex}.json")
    try:
        os.replace(LIB_PATH, corrupt_copy)
    except Exception as e:
        log_event("storage", "recover", "fail", f"{type(e).__name__}: {e}", logging.ERROR)
        raise OSError(f"无法移动损坏文件，操作已取消：{e}") from e
    try:
        lib = default_library()
        write_library(lib, media_keys=set())
        verify_saved_library(lib)
        reset_undo_history()
    except Exception as e:
        try:
            os.replace(corrupt_copy, LIB_PATH)
        except OSError as rollback_error:
            log_event("storage", "recover", "rollback-fail", str(rollback_error), logging.CRITICAL)
            raise OSError(f"新建和还原均失败，原件保存在 {corrupt_copy}") from rollback_error
        raise OSError(f"新建空档案失败，已还原：{e}") from e
    log_event("storage", "recover", "ok", f"损坏文件已保留为 {os.path.basename(corrupt_copy)}")
    return os.path.basename(corrupt_copy)


# ---------------------------------------------------------------- 备份导出与导入
def write_backup_zip(output, lib, *, all_files=False, snapshots=()):
    archived_media = {}
    with zipfile.ZipFile(output, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("library.json", json.dumps(lib, ensure_ascii=False, indent=1),
                         compress_type=zipfile.ZIP_DEFLATED)
        if all_files:
            # 清空时只移走实际写入 ZIP 的素材。同名文件按程序读取时的目录顺序取第一份。
            for kind in MEDIA_ROOTS:
                paths = {}
                for _, name, path, _ in iter_media(kind):
                    if kind == "audio" and not re.fullmatch(MANAGED_MEDIA[kind], name):
                        continue
                    paths.setdefault(name, path)
                for name, path in sorted(paths.items()):
                    archive.write(path, kind + "/" + name)
                archived_media[kind] = list(paths.values())
        else:
            add_images_to_zip(archive, lib)
            add_audio_to_zip(archive, lib)
        for path in snapshots:
            archive.write(path, os.path.relpath(path, BASE_DIR), compress_type=zipfile.ZIP_DEFLATED)
    return archived_media


def import_zip(source, mode):
    try:
        with zipfile.ZipFile(source) as archive:
            candidates = [info for info in archive.infolist()
                          if info.filename.replace("\\", "/").split("/")[-1] == "library.json"]
            if not candidates:
                raise ValueError("zip 里没有 library.json")
            entry = min(candidates, key=lambda info: info.filename.replace("\\", "/").count("/"))
            data = json.loads(archive.read(entry).decode("utf-8-sig"))
            with _lock:
                return import_library(data, mode, archive)
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError) as e:
        raise ValueError(f"zip 读取失败：{e}") from e


def merge_backup(lib, data, mode):
    """在内存中合并已校验的备份，保留本机密钥。"""
    for key in ("works", "series"):
        incoming = data.get(key, [])
        if mode == "replace":
            lib[key] = incoming
        else:
            existing = {item["id"]: item for item in lib[key]}
            existing.update((item["id"], item) for item in incoming)
            lib[key] = list(existing.values())
    lib["settings"].update({k: v for k, v in data.get("settings", {}).items() if k != "deepseek_key"})
    return fill_library_defaults(lib)


@contextmanager
def import_media(archive, counts):
    """持有素材锁直到主档案提交。读包或写入中断时，只回收此次新建的文件。"""
    added = []
    with _media_lock:
        try:
            for kind, name, info in backup_media(archive):
                path = restore_media_entry(archive, info, kind, name)
                if path:
                    added.append(path)
                    counts[kind] += 1
            yield
        except Exception:
            for path in added:
                try:
                    os.remove(path)
                except OSError as e:
                    log_event("backup", "import-rollback", "fail", str(e), logging.ERROR)
            raise


def import_library(data, mode, archive=None):
    """调用方持有档案锁。校验、合并完成后才开始写入。"""
    if mode not in ("merge", "replace"):
        raise ValueError("导入方式不正确")
    validate_backup(data, merge=mode == "merge")
    lib = merge_backup(load_library(), data, mode)
    counts = {"covers": 0, "audio": 0}
    staged_media = import_media(archive, counts) if archive is not None else None
    save_library(lib, staged_media=staged_media)
    return {"ok": True, "count": len(lib["works"]), **counts}


def backup_media(archive):
    for info in archive.infolist():
        *folders, name = info.filename.replace("\\", "/").split("/")
        if not name:
            continue
        if "audio" in folders:
            if not re.fullmatch(r"[a-f0-9]{64}\.mp3", name) or info.file_size > AUDIO_LIMIT:
                raise ValueError("备份音频文件名或大小不合法")
            yield "audio", name, info
        elif "covers" in folders and info.file_size:
            yield "covers", name, info


def restore_media_entry(archive, info, kind, name):
    """已有同名素材也读到结尾，确保压缩包的 CRC 和音频校验仍生效。"""
    if not media_filename(name):
        raise ValueError("素材文件名不合法")
    existing = find_media(kind, name)
    path = os.path.join(MEDIA_ROOTS[kind], name)
    if not existing and os.path.lexists(path):
        raise ValueError("素材位置已被占用")
    with archive.open(info) as source:
        digest = None
        if kind == "audio":
            if not is_mp3_stream(source, info.file_size):
                raise ValueError("备份音频校验失败")
            source.seek(0)
            digest = hashlib.sha256()
        with (nullcontext() if existing else atomic_output(path)) as output:
            while chunk := source.read(ZIP_CHUNK_SIZE):
                if digest is not None:
                    digest.update(chunk)
                if output is not None:
                    output.write(chunk)
            if digest is not None and digest.hexdigest() + ".mp3" != name:
                raise ValueError("备份音频校验失败")
    return None if existing else path


def clear_data():
    """调用方按顺序持有档案锁和素材锁。完整备份成功后再暂存待清空的文件。"""
    lib = load_library()
    ensure_dirs()
    os.makedirs(SIBLING_BACKUP_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    name = f"清空前全量备份_{stamp}.zip"
    path = os.path.join(SIBLING_BACKUP_DIR, name)
    snapshots = list(managed_snapshots())
    with atomic_output(path) as output:
        archived_media = write_backup_zip(output, lib, all_files=True, snapshots=snapshots)
    cleared = {"works": len(lib.get("works") or []), "series": len(lib.get("series") or []),
               "covers": 0, "audio": 0, "backups": len(snapshots)}
    newlib = default_library()
    for k in ("proxy", "proxy_port", "backup_keep", "immersive_background_interval", "immersive_background_order", "work_detail_layout"):
        if k in lib.get("settings", {}):
            newlib["settings"][k] = lib["settings"][k]
    files = list(snapshots)
    if media_file_info(UNDO_BOUNDARY):
        files.append(UNDO_BOUNDARY)
    for kind, media in archived_media.items():
        files.extend(media)
        cleared[kind] = len(media)
    # 先在同一磁盘暂存。若任何文件被占用或主档案提交失败，原路退回已移动的文件。
    staging = tempfile.mkdtemp(prefix=".clear-", dir=DATA_DIR)
    moved = []
    try:
        for source in files:
            staged = os.path.join(staging, os.path.relpath(source, BASE_DIR))
            os.makedirs(os.path.dirname(staged), exist_ok=True)
            os.rename(source, staged)
            moved.append((source, staged))
        write_library(newlib, media_keys=set())
    except Exception as error:
        failed = 0
        for source, staged in reversed(moved):
            try:
                os.rename(staged, source)
            except OSError as rollback_error:
                failed += 1
                log_event("storage", "clear", "rollback-fail", str(rollback_error), logging.ERROR)
        if failed:
            raise OSError(f"清空失败，{failed} 个文件待还原，请检查 {staging}。完整备份保存在 {path}") from error
        shutil.rmtree(staging, ignore_errors=True)
        raise
    try:
        shutil.rmtree(staging)
    except OSError as error:
        log_event("storage", "clear", "cleanup-fail", str(error), logging.WARNING)
        return {"backup": name, "backup_path": path, "cleared": cleared, "staging": staging}
    return {"backup": name, "backup_path": path, "cleared": cleared}


# ---------------------------------------------------------------- 网络层
_proxy_cache = {"at": 0.0, "value": None, "source": None}
_proxy_lock = threading.Lock()
_proxy_settings_lock = threading.Lock()
_proxy_settings_revision = None
_proxy_settings = None
PROXY_CACHE_TTL = 600
PROXY_NEGATIVE_TTL = 30
PROXY_PORTS = ["7897", "7890", "10808", "1080", "8888", "10809", "2080", "8118"]
IMAGE_HOST_SUFFIXES = (
    "bgm.tv", "doubanio.com", "douban.com", "steamstatic.com",
    "steamcdn-a.akamaihd.net", "hdslb.com", "biliimg.com", "qq.com",
    "hongguoduanju.com", "douyinpic.com", "byteimg.com", "metahub.space",
    "tmdb.org", "themoviedb.org", "kuangxiangit.com", "ciweimao.com",
)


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
    if os.environ.get("GRDAG_SKIP_PROXY_DETECT"):
        return _proxy_cache["value"]
    try:
        config, port = proxy_settings()
    except LibraryCorrupt:
        return _proxy_cache["value"]
    value, source = proxy_state(config, port)
    if source in ("manual", "direct") or (not force and source != "auto:pending"):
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


SEARCH_TIMEOUT = 10
_search_workers = concurrent.futures.ThreadPoolExecutor(max_workers=24, thread_name_prefix="search")
_search_context = threading.local()


class SearchBatch:
    """一次全站搜索共享截止时间和相同的上游查询，重搜时可以立即重试失败的来源。"""
    def __init__(self):
        self.deadline = time.monotonic() + SEARCH_TIMEOUT
        self.requests = {}
        self.lock = threading.Lock()

    def run(self, fn, keyword, category):
        _search_context.batch = self
        try:
            if time.monotonic() >= self.deadline:
                raise TimeoutError()
            return fn(keyword, category)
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
        return resp.status, resp.read(), resp.geturl(), round(time.time() - t0, 2)


def http_json(url, headers=None, proxy=None, timeout=12, data=None, method=None):
    status, body, final, elapsed = http_get(url, headers=headers, proxy=proxy, timeout=timeout, data=data, method=method)
    return json.loads(body.decode("utf-8", "ignore"))


def image_proxy_url(url):
    """把远程图片换成同源代理地址，避免浏览器直连墙外的图片站。"""
    url = (url or "").strip()
    if not url:
        return ""
    return "/api/img?url=" + quote(url, safe="")


def _is_image_url_allowed(url):
    try:
        u = urlparse(url)
    except Exception:
        return False
    if u.scheme not in ("http", "https") or not u.hostname:
        return False
    host = u.hostname.lower()
    return any(host == s or host.endswith("." + s) for s in IMAGE_HOST_SUFFIXES)


def _image_ext(body, url):
    if body[:4] == b"\x89PNG":
        return ".png"
    if body[:4] == b"RIFF":
        return ".webp"
    if body[:2] == b"\xff\xd8":
        return ".jpg"
    if body[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    ext = os.path.splitext(urlparse(url).path)[1].lower()
    return ext if ext in (".jpg", ".jpeg", ".png", ".webp", ".gif") else ".jpg"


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


def _download_image(url, referer=None, timeout=10, want_proxy=False):
    """下载图片。Bangumi 图片直连必超时，有代理时只走代理，不再白等一轮直连。"""
    host = (urlparse(url).hostname or "").lower()
    is_bgm = host.endswith("bgm.tv")
    proxy_url = None
    if want_proxy or is_bgm:
        try:
            proxy_url = resolve_proxy()
        except Exception:
            proxy_url = None
    attempts = []
    if proxy_url:
        attempts.append(proxy_url)
        if not is_bgm:
            attempts.append(None)
    else:
        attempts.append(None)
    for idx, px in enumerate(attempts):
        try:
            headers = {"Referer": referer} if referer else None
            t = timeout if idx == 0 else min(5, timeout)
            status, body, final, _ = http_get(url, headers=headers, proxy=px, timeout=t)
            if status == 200 and len(body) >= 800:
                return body
        except Exception:
            continue
    return None


def _cached_image_path(url):
    key = hashlib.sha1(url.encode("utf-8")).hexdigest()[:20]
    for ext in (".jpg", ".png", ".webp", ".gif"):
        path = os.path.join(IMAGE_CACHE_DIR, key + ext)
        if os.path.exists(path):
            return path
    return None


def cache_remote_image(url):
    """下载并缓存远程预览图，返回本地文件路径；失败返回 None。"""
    if not _is_image_url_allowed(url):
        return None
    try:
        ensure_dirs()
    except Exception:
        return None
    cached = _cached_image_path(url)
    if cached:
        return cached
    body = _download_image(url, referer="https://bgm.tv/" if "bgm.tv" in url else None,
                           timeout=8, want_proxy=True)
    if not body:
        return None
    ext = _image_ext(body, url)
    key = hashlib.sha1(url.encode("utf-8")).hexdigest()[:20]
    dst = os.path.join(IMAGE_CACHE_DIR, key + ext)
    tmp = dst + "." + uuid.uuid4().hex[:6] + ".tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(body)
        os.replace(tmp, dst)
    except Exception:
        try:
            os.remove(tmp)
        except Exception:
            pass
        return None
    return dst


def save_cover(url, referer=None, proxy=False, timeout=10):
    if not url:
        return None
    url = url.strip()
    if url.startswith("/covers/") or url.startswith("covers/"):
        return url
    candidates = [url]
    host = (urlparse(url).hostname or "").lower()
    if host in ("image.tmdb.org", "media.themoviedb.org") and "/t/p/original/" in url:
        # original 偶发超时/被 CDN 拒绝时，回退到同图 w500；不改变其他来源的图片规则。
        candidates.append(url.replace("/t/p/original/", "/t/p/w500/", 1))
    body = None
    for candidate in candidates:
        body = _download_image(candidate, referer=referer, timeout=timeout, want_proxy=proxy)
        if body:
            url = candidate
            break
    if not body:
        return None
    ext = _image_ext(body, url)
    name = hashlib.sha1(url.encode("utf-8")).hexdigest()[:16] + ext
    ensure_dirs()
    try:
        store_media("covers", name, body, replace=True)
    except Exception:
        return None
    return "covers/" + name


# ---------------------------------------------------------------- 源：Bangumi
CREATOR_KEYS = [
    ("导演", ["导演", "监督"]), ("编剧", ["编剧", "脚本", "系列构成"]),
    ("作者", ["作者", "原作", "原著"]), ("制作", ["製作", "制作", "出品", "出品方", "动画制作"]),
    ("发行", ["发行", "发行商", "出版商"]), ("开发商", ["开发", "开发商"]),
    ("出版社", ["出版社"]), ("主演", ["主演"]), ("音乐", ["音乐"]),
]


def _creators_from_infobox(infobox):
    out = []
    for role, keys in CREATOR_KEYS:
        for item in infobox:
            if item.get("key") in keys and item.get("value"):
                out.append({"role": role, "name": to_text(item["value"])})
                break
    return out


def _infobox_pairs(infobox):
    pairs = []
    for item in infobox or []:
        k = item.get("key")
        v = item.get("value")
        if not k or v in (None, "", []):
            continue
        pairs.append({"key": str(k), "value": to_text(v)})
    return pairs


def _bangumi_fetch_type(keyword, t):
    """查 Bangumi 某一 type 的搜索结果；请求失败时直接抛出，由调用方决定降级。"""
    url = ("https://api.bgm.tv/search/subject/" + quote(keyword) +
           f"?type={t}&responseGroup=large&max_results=10")
    j = search_json(url, headers={"User-Agent": UA_BGM}, proxy=resolve_proxy(), timeout=8)
    return j.get("list") or []


_TITLE_STRIP_RE = re.compile(
    r"[\s\u3000…·・:：;；,，.。!！?？/\\|'\"“”‘’()（）\[\]【】<>《》+＋~～*＊#＃&＆%％\-—–_]+")


def _norm_title(text):
    """标题标准化：全半角统一、去空白和标点，只留可比较的字词。"""
    s = unicodedata.normalize("NFKC", str(text or "")).strip().lower()
    return _TITLE_STRIP_RE.sub("", s)


def _query_year(keyword):
    m = re.search(r"(19\d{2}|20\d{2})", keyword or "")
    return m.group(1) if m else ""


def _valid_year(value):
    y = str(value or "")
    return y if re.fullmatch(r"(19|20)\d{2}", y) else ""


def _bangumi_rank(items, keyword):
    """按标题相关度排序；标题优先级高于资料完整度，完全并列时保留原始顺序。"""
    nk = _norm_title(keyword)
    qy = _query_year(keyword)
    ranked = []
    for idx, it in enumerate(items):
        nt = _norm_title(it.get("title"))
        ratio = difflib.SequenceMatcher(None, nk, nt).ratio() if (nk and nt) else 0.0
        if nt and nt == nk:
            tier = 0                      # 标准化后完全一致
        elif nk and nk in nt:
            tier = 1                      # 标题包含搜索词
        elif nt and len(nt) >= 2 and nt in nk:
            tier = 2                      # 搜索词包含标题
        elif ratio >= 0.5:
            tier = 3                      # 模糊匹配
        else:
            tier = 4
        year_pen = 0
        if qy:
            iy = _valid_year(it.get("year"))
            year_pen = 0 if iy == qy else (1 if iy else 0.5)
        # 搜索接口不返回简介 / infobox，这里只能用封面和有效年份判断资料完整度
        comp_pen = (0 if it.get("cover") else 1) + (0 if _valid_year(it.get("year")) else 1)
        ranked.append(((tier, round(1 - ratio, 3), year_pen, comp_pen, idx), it))
    ranked.sort(key=lambda pair: pair[0])
    return [it for _, it in ranked]


def bangumi_search(keyword, category):
    bt = CATEGORIES.get(category, {}).get("bangumi_type", 1)
    # 影视剧同时查 type=6（三次元）和 type=2（动画），其余分类保持单 type 行为
    types = [6, 2] if category == "movie" else [bt]
    out, seen = [], set()
    ok_count, errors = 0, []
    for t in types:
        try:
            items = _bangumi_fetch_type(keyword, t)
            ok_count += 1
        except Exception as e:
            errors.append(e)
            continue
        for it in items:
            sid = it.get("id")
            if sid is None or sid in seen:
                continue
            seen.add(sid)
            imgs = it.get("images") or {}
            pic = imgs.get("common") or imgs.get("medium") or imgs.get("small") or imgs.get("large")
            out.append({
                "title": it.get("name_cn") or it.get("name") or "",
                "subtitle": it.get("name") if (it.get("name_cn") and it.get("name") != it.get("name_cn")) else "",
                "year": (it.get("air_date") or "")[:4],
                "cover": image_proxy_url(pic),
                "meta": (it.get("name") or "") + (" · " + it.get("air_date") if it.get("air_date") else ""),
                "ref": {"source": "bangumi", "id": sid, "url": f"https://bgm.tv/subject/{sid}"},
            })
    # 一组失败、另一组成立（哪怕为空）时照常返回；两组都失败才抛错，交给现有错误处理
    if ok_count == 0 and errors:
        raise errors[0]
    if category == "movie":
        out = _bangumi_rank(out, keyword)
    return out[:10]


def bangumi_draft(ref):
    sid = ref.get("id")
    detail = http_json(f"https://api.bgm.tv/v0/subjects/{sid}", headers={"User-Agent": UA_BGM},
                       proxy=resolve_proxy(), timeout=8)
    infobox = _infobox_pairs(detail.get("infobox"))
    rating = detail.get("rating") or {}
    tags = [t.get("name") for t in (detail.get("tags") or [])[:10] if t.get("name")]
    imgs = detail.get("images") or {}
    pic = imgs.get("common") or imgs.get("medium") or imgs.get("large")
    date = detail.get("date") or ""
    creators = _creators_from_infobox(detail.get("infobox") or [])
    return {
        "title": detail.get("name_cn") or detail.get("name") or "",
        "originalTitle": detail.get("name") or "",
        "aliases": [detail.get("name")] if detail.get("name") else [],
        "year": date[:4],
        "coverUrl": pic,
        "previewUrl": image_proxy_url(pic),
        "coverProxy": True,
        "coverReferer": "https://bgm.tv/",
        "summary": strip_html(detail.get("summary")),
        "tags": tags,
        "creators": creators,
        "infobox": infobox,
        "ratingRef": rating.get("score"),
        "ratingMeta": {"rank": rating.get("rank"), "total": rating.get("total")},
        "source": {"name": "bangumi", "label": "Bangumi", "url": f"https://bgm.tv/subject/{sid}", "id": str(sid)},
        "extra": {"platform": detail.get("platform"), "eps": detail.get("eps"), "volumes": detail.get("volumes"),
                  "date": date},
    }


# ---------------------------------------------------------------- 源：Cinemeta
CINEMETA_BASE = "https://v3-cinemeta.strem.io"
CINEMETA_IMAGE_BASE = "https://images.metahub.space"
CINEMETA_ID_RE = re.compile(r"tt\d{5,}")


def _cinemeta_get_json(url, timeout=12):
    """优先走当前代理，代理失败时再直连；两者都失败才抛错。"""
    proxy = resolve_proxy()
    try:
        return http_json(url, proxy=proxy, timeout=timeout)
    except Exception:
        if proxy:
            return http_json(url, proxy=None, timeout=timeout)
        raise


def _cinemeta_year(value):
    m = re.search(r"(19|20)\d{2}", str(value or ""))
    return m.group(0) if m else ""


def _cinemeta_list(value):
    if isinstance(value, list):
        return [str(x).strip() for x in value if str(x).strip()]
    if value is None:
        return []
    text = str(value).strip()
    return [text] if text else []


def _cinemeta_search_type(kind, keyword, timeout=12):
    url = (f"{CINEMETA_BASE}/catalog/{kind}/top/search="
           + quote(keyword, safe="") + ".json")
    j = _cinemeta_get_json(url, timeout=timeout)
    return j.get("metas") or []


def _cinemeta_rank(items, keyword, counts=None):
    """本地相关性排序：精确标题 > 标题包含搜索词 > 搜索词包含标题 > 模糊 > 其他。

    Cinemeta 只有英文标题，中文查询通常无法做标题相似度，因此额外用“单一类型强命中”
    作为同档内的加权：某一类型只返回 1 条、另一类型返回多条时，优先那 1 条。
    例如中文搜《绝命毒师》时，series 只有 Breaking Bad，movie 却有多条无关结果。
    """
    qn = _norm_title(keyword)
    qy = _query_year(keyword)
    counts = counts or {}
    ranked = []
    for idx, it in enumerate(items):
        nt = _norm_title(it.get("title"))
        ratio = difflib.SequenceMatcher(None, qn, nt).ratio() if qn and nt else 0
        if nt and qn and nt == qn:
            tier = 0
        elif nt and qn and qn in nt:
            tier = 1
        elif nt and qn and nt in qn:
            tier = 2
        elif ratio >= 0.5:
            tier = 3
        else:
            tier = 4
        kind = (it.get("ref") or {}).get("kind")
        other = "series" if kind == "movie" else "movie"
        type_pen = 0
        if kind and counts.get(kind) == 1 and counts.get(other, 0) > 1:
            type_pen = 0
        elif other and counts.get(other) == 1 and counts.get(kind, 0) > 1:
            type_pen = 0.5
        year_pen = 0
        if qy:
            iy = _valid_year(it.get("year"))
            year_pen = 0 if iy == qy else (1 if iy else 0.5)
        ranked.append(((tier, type_pen, round(1 - ratio, 3), year_pen, idx), it))
    ranked.sort(key=lambda pair: pair[0])
    return [it for _, it in ranked]


def cinemeta_search(keyword, category):
    """Cinemeta 影视搜索：影视剧分类同时查 movie 和 series，保留真实 IMDb ID。"""
    if category != "movie":
        return []
    out, seen, errors = [], set(), []
    counts = {}
    ok_count = 0
    for kind in ("movie", "series"):
        try:
            metas = _cinemeta_search_type(kind, keyword)
            ok_count += 1
            counts[kind] = len(metas)
        except Exception as e:
            errors.append(e)
            continue
        for it in metas:
            tt = str(it.get("imdb_id") or it.get("id") or "").strip()
            if not CINEMETA_ID_RE.fullmatch(tt):
                continue
            if it.get("type") and it.get("type") != kind:
                continue
            title = str(it.get("name") or "").strip()
            if not title or tt in seen:
                continue
            seen.add(tt)
            year = _cinemeta_year(it.get("releaseInfo") or it.get("year"))
            poster = it.get("poster") or f"{CINEMETA_IMAGE_BASE}/poster/small/{tt}/img"
            out.append({
                "title": title,
                "subtitle": "",
                "year": year,
                "cover": image_proxy_url(poster),
                "meta": ("电影" if kind == "movie" else "剧集") + (f" · {year}" if year else ""),
                "ref": {"source": "cinemeta", "id": tt, "kind": kind, "title": title,
                        "year": year, "poster": poster},
            })
    # 一组失败、另一组有结果时照常返回；两组都失败才抛错，交给 /api/search 的现有错误处理。
    if ok_count == 0 and errors:
        raise errors[0]
    return _cinemeta_rank(out, keyword, counts)[:20]


def _cinemeta_poster(tt, timeout=8):
    """下载并校验 Cinemeta 海报；original 失败时回退 large。返回实际尺寸。"""
    for label in ("original", "large"):
        url = f"{CINEMETA_IMAGE_BASE}/poster/{label}/{tt}/img"
        body = _download_image(url, referer=f"{CINEMETA_BASE}/", timeout=timeout, want_proxy=False)
        if not body:
            body = _download_image(url, referer=f"{CINEMETA_BASE}/", timeout=timeout, want_proxy=True)
        if not body:
            continue
        size = _image_size(body)
        if size:
            return {"url": url, "width": size[0], "height": size[1], "quality": label}
    return None


def cinemeta_draft(ref):
    tt = str(ref.get("id") or ref.get("imdb_id") or "").strip()
    if not CINEMETA_ID_RE.fullmatch(tt):
        raise ValueError("无效的 IMDb ID")
    kind = ref.get("kind") or ref.get("type") or "movie"
    if kind not in ("movie", "series"):
        kind = "movie"
    try:
        j = _cinemeta_get_json(f"{CINEMETA_BASE}/meta/{kind}/{tt}.json")
    except Exception:
        if kind != "movie":
            raise
        j = _cinemeta_get_json(f"{CINEMETA_BASE}/meta/series/{tt}.json")
        kind = "series"
    meta = j.get("meta") or {}
    if not meta:
        raise RuntimeError("Cinemeta 未返回详情")
    title = str(meta.get("name") or ref.get("title") or "").strip()
    if not title:
        raise RuntimeError("Cinemeta 详情缺少标题")

    genres = _cinemeta_list(meta.get("genres") or meta.get("genre"))
    directors = _cinemeta_list(meta.get("director"))
    writers = _cinemeta_list(meta.get("writer"))
    cast = _cinemeta_list(meta.get("cast"))
    creators = []
    if directors:
        creators.append({"role": "导演", "name": "、".join(directors[:8])})
    if writers:
        creators.append({"role": "编剧", "name": "、".join(writers[:8])})
    if cast:
        creators.append({"role": "主演", "name": "、".join(cast[:8])})

    infobox = []

    def add_info(key, value):
        value = to_text(value).strip() if value not in (None, "", []) else ""
        if value:
            infobox.append({"key": key, "value": value})

    add_info("条目类型", "电影" if kind == "movie" else "剧集")
    if genres:
        add_info("类型", "、".join(genres))
    add_info("国家/地区", meta.get("country"))
    add_info("时长", meta.get("runtime"))
    add_info("上映/首播", str(meta.get("released") or "")[:10] or meta.get("releaseInfo"))
    add_info("状态", meta.get("status"))
    add_info("IMDb 评分", meta.get("imdbRating"))
    add_info("获奖", meta.get("awards"))
    add_info("IMDb ID", tt)
    add_info("TMDB ID", meta.get("moviedb_id"))
    add_info("TVDB ID", meta.get("tvdb_id"))

    rating = None
    if meta.get("imdbRating") not in (None, ""):
        try:
            rating = round(float(meta.get("imdbRating")), 1)
        except Exception:
            rating = None

    poster = _cinemeta_poster(tt)
    poster_url = poster["url"] if poster else f"{CINEMETA_IMAGE_BASE}/poster/original/{tt}/img"
    draft = {
        "title": title,
        "originalTitle": "",
        "aliases": [],
        "year": _cinemeta_year(meta.get("year") or meta.get("releaseInfo") or meta.get("released")),
        "coverUrl": poster_url,
        "previewUrl": image_proxy_url(poster_url),
        "coverProxy": True,
        "coverReferer": f"{CINEMETA_BASE}/",
        "summary": strip_html(meta.get("description") or ""),
        "tags": genres,
        "creators": creators,
        "infobox": infobox,
        "ratingRef": rating,
        "ratingMeta": {"source": "IMDb"},
        "source": {"name": "cinemeta", "label": "Cinemeta",
                   "url": f"https://www.imdb.com/title/{tt}/", "id": tt},
        "extra": {"type": kind, "status": meta.get("status"),
                  "videos": len(meta.get("videos") or [])},
    }
    if poster:
        draft["coverWidth"] = poster["width"]
        draft["coverHeight"] = poster["height"]
        draft["coverNote"] = (f"Cinemeta {poster['quality']} {poster['width']}×{poster['height']}"
                              + ("（original 回退）" if poster["quality"] != "original" else ""))
    else:
        draft["coverNote"] = "Cinemeta 封面下载校验失败，保留 original 地址"
    return draft


# ---------------------------------------------------------------- 源：豆瓣
DOUBAN_POSTER_MIN_WIDTH = 300


def _douban_large_poster(pic, timeout=8):
    """豆瓣电影海报：s_ratio_poster 换成 l_ratio_poster，并验证真实像素。

    只做这一处 URL 规格替换，不访问详情页；失败/不是图片/宽度不足都返回 None。
    """
    pic = (pic or "").strip()
    if "s_ratio_poster" not in pic:
        return None
    large = pic.replace("s_ratio_poster", "l_ratio_poster")
    try:
        status, body, _, _ = http_get(
            large, headers={"Referer": "https://movie.douban.com/", "Accept": "image/*"}, timeout=timeout)
        if status != 200 or not body or len(body) < 2000:
            return None
        size = _image_size(body)
        if not size or size[0] < DOUBAN_POSTER_MIN_WIDTH:
            return None
        return {"url": large, "width": size[0], "height": size[1]}
    except Exception:
        return None


def douban_search(keyword, category):
    kind = "book" if category in ("book", "novel") else "movie"
    base = "https://book.douban.com" if kind == "book" else "https://movie.douban.com"
    url = base + "/j/subject_suggest?q=" + quote(keyword)
    raw = search_json(url, headers={"Referer": base + "/"})
    out = []
    for it in (raw or [])[:12]:
        title = it.get("title") or ""
        if not title:
            continue
        out.append({
            "title": title,
            "subtitle": it.get("sub_title") or "",
            "year": it.get("year") or "",
            "cover": it.get("pic") or it.get("img"),
            "meta": " · ".join([x for x in [it.get("author_name"), it.get("year")] if x]),
            "ref": {"source": "douban", "kind": kind, "url": it.get("url"), "id": str(it.get("id") or ""),
                    "title": title, "year": it.get("year") or "", "subtitle": it.get("sub_title") or "",
                    "cover": it.get("pic") or it.get("img") or ""},
        })
    return out


def douban_draft(ref):
    url = ref.get("url")
    detail_infobox, summary, rating, votes, creators = [], "", None, None, []
    if ref.get("kind") == "book" and url:
        try:
            status, body, final, _ = http_get(url, headers={"Referer": "https://book.douban.com/"})
            txt = body.decode("utf-8", "ignore")
            m = re.search(r'property="v:average"[^>]*>\s*([\d.]+)', txt)
            if not m:
                m = re.search(r'v:average\s*">\s*([\d.]+)', txt)
            rating = float(m.group(1)) if m else None
            mv = re.search(r'property="v:votes"[^>]*>\s*(\d+)', txt) or re.search(r'v:votes\s*">\s*(\d+)', txt)
            votes = int(mv.group(1)) if mv else None
            intro = re.search(r'<div class="intro">(.*?)</div>', txt, re.S)
            summary = strip_html(intro.group(1)) if intro else ""
            info = re.search(r'<div id="info">(.*?)</div>', txt, re.S)
            if info:
                for line in re.split(r"<br\s*/?>", info.group(1)):
                    plain = strip_html(line)
                    if ":" in plain or "：" in plain:
                        k, v = re.split(r"[：:]", plain, 1)
                        k, v = k.strip(), v.strip()
                        if k and v:
                            detail_infobox.append({"key": k, "value": v})
                            if k in ("作者", "译者"):
                                creators.append({"role": k, "name": v})
        except Exception:
            pass
    title = ref.get("title") or ""
    pic = ref.get("cover") or ""
    is_book = ref.get("kind") == "book"
    large = None
    if pic and not is_book:
        # 电影海报只把 s_ratio_poster 换成 l_ratio_poster，验证不过就保留原图。
        large = _douban_large_poster(pic)
    if pic and "/view/subject/s/" in pic:
        pic_large = pic.replace("/view/subject/s/", "/view/subject/l/")
    else:
        pic_large = (large or {}).get("url") or pic
    draft = {
        "title": title,
        "originalTitle": ref.get("subtitle") or "",
        "year": ref.get("year") or "",
        "coverUrl": pic_large,
        "coverReferer": "https://book.douban.com/" if ref.get("kind") == "book" else "https://movie.douban.com/",
        "summary": summary,
        "tags": [],
        "creators": creators,
        "infobox": detail_infobox,
        "ratingRef": rating,
        "ratingMeta": {"votes": votes},
        "source": {"name": "douban", "label": "豆瓣", "url": url or "", "id": ref.get("id")},
    }
    if large:
        draft["coverWidth"] = large["width"]
        draft["coverHeight"] = large["height"]
        draft["coverNote"] = f"高清海报 {large['width']}×{large['height']}"
    return draft


# ---------------------------------------------------------------- 源：微信读书
WEREAD_COVER_MIN_WIDTH = 300


def _weread_cover_key(cover_url):
    """从 s_ 封面名推出对应 t8_ 封面的键，例如 s_yuewen_834464.jpg -> yuewen_834464。"""
    try:
        base = os.path.basename(urlparse(cover_url or "").path)
        stem = os.path.splitext(base)[0]
        return stem[2:] if stem.startswith("s_") else stem
    except Exception:
        return ""


def _verify_weread_cover(url, timeout=8):
    """下载并确认返回的确是图片，且宽度达到 WEREAD_COVER_MIN_WIDTH。"""
    try:
        status, body, _, _ = http_get(
            url, headers={"Referer": "https://weread.qq.com/", "Accept": "image/*"}, timeout=timeout)
        if status != 200 or not body or len(body) < 2000:
            return None
        size = _image_size(body)
        if not size or size[0] < WEREAD_COVER_MIN_WIDTH:
            return None
        return {"url": url, "width": size[0], "height": size[1]}
    except Exception:
        return None


def _weread_large_cover(deep_link, small_cover="", timeout=8):
    """从 book-detail 页提取 t8_ 大封面并校验；任何失败都返回 None，不影响草稿。"""
    link = (deep_link or "").strip()
    try:
        u = urlparse(link)
        if u.scheme not in ("http", "https"):
            return None
        if (u.hostname or "").lower() not in ("weread.qq.com", "www.weread.qq.com"):
            return None
        if "/book-detail" not in (u.path or ""):
            return None
        status, body, _, _ = http_get(link, headers={"Referer": "https://weread.qq.com/"}, timeout=timeout)
        if status != 200 or not body:
            return None
        html = body.decode("utf-8", "ignore")
        html = html.replace("\\/", "/").replace("\\u002F", "/").replace("\\u002f", "/")
        found = []
        for m in re.finditer(r"https?://[^\"'<>\\\s)]+?/t8_[^\"'<>\\\s)]+?\.(?:jpg|jpeg|png|webp)", html, re.I):
            cand = _html.unescape(m.group(0))
            if cand not in found:
                found.append(cand)
        if not found:
            return None
        key = _weread_cover_key(small_cover).lower()
        if key:
            for cand in found:
                base = os.path.basename(urlparse(cand).path).lower()
                if base.startswith("t8_" + key):
                    return _verify_weread_cover(cand, timeout=timeout)
            # 有 s_ 基准名但对不上 t8_，宁可退回缩略图，也不拿别的图冒充封面。
            return None
        if len(found) == 1:
            return _verify_weread_cover(found[0], timeout=timeout)
    except Exception:
        return None
    return None


def weread_search(keyword, category):
    url = "https://weread.qq.com/web/search/global?keyword=" + quote(keyword)
    j = search_json(url, headers={"Referer": "https://weread.qq.com/"})
    out = []
    for b in (j.get("books") or [])[:12]:
        info = b.get("bookInfo") or {}
        cover = info.get("cover") or ""
        placeholder = (not cover) or ("logo_url" in cover) or ("assets/" in cover)
        out.append({
            "title": clean_weread_title(info.get("title") or ""),
            "subtitle": "",
            "year": "",
            "cover": "" if placeholder else cover,
            "meta": " · ".join([x for x in [info.get("author"), f"推荐值 {round((info.get('newRating') or 0)/100,1)}"
                                            if info.get("newRating") else ""] if x]),
            "ref": {"source": "weread", "book": info},
            "coverMissing": placeholder,
        })
    return out


def clean_weread_title(t):
    t = re.sub(r"（[^）]*）$", "", t or "").strip()
    t = re.sub(r"\([^)]*\)$", "", t).strip()
    return t


def weread_draft(ref):
    info = ref.get("book") or {}
    cover = info.get("cover") or ""
    placeholder = (not cover) or ("logo_url" in cover) or ("assets/" in cover)
    if placeholder:
        cover = ""
    # 搜索接口给的是 s_ 缩略图（约 70px 宽）。详情页里存在同名 t8_ 大图，
    # 抓不到/校验不过就静默回退到 s_，绝不因为封面失败影响资料导入。
    large = None
    if cover:
        large = _weread_large_cover(info.get("deepLink") or "", cover)
    if large:
        cover = large["url"]
    rating = round((info.get("newRating") or 0) / 100, 1) if info.get("newRating") else None
    infobox = []
    for k, label in [("author", "作者"), ("publisher", "出版社"), ("newRatingCount", "评价人数")]:
        v = info.get(k)
        if v not in (None, "", 0):
            infobox.append({"key": label, "value": str(v)})
    if info.get("finished") in (0, 1):
        infobox.append({"key": "连载状态", "value": "已完结" if info.get("finished") == 1 else "连载中"})
    draft = {
        "title": clean_weread_title(info.get("title") or ""),
        "originalTitle": info.get("title") or "",
        "year": "",
        "coverUrl": cover,
        "coverReferer": "https://weread.qq.com/",
        "summary": strip_html(info.get("intro")),
        "tags": [],
        "creators": [{"role": "作者", "name": info.get("author")}] if info.get("author") else [],
        "infobox": infobox,
        "ratingRef": rating,
        "ratingMeta": {"votes": info.get("newRatingCount")},
        "source": {"name": "weread", "label": "微信读书", "url": info.get("deepLink") or "", "id": str(info.get("bookId") or "")},
    }
    if large:
        draft["coverWidth"] = large["width"]
        draft["coverHeight"] = large["height"]
        draft["coverNote"] = f"高清封面 {large['width']}×{large['height']}"
    elif cover:
        draft["coverNote"] = "微信读书缩略图（详情页高清图未取到）"
    return draft


# ---------------------------------------------------------------- 源：Steam
def _steam_get_json(url, timeout=8):
    """优先走当前代理（若已配置/探测到），代理失败再直连；两者都失败才抛错。"""
    proxy = resolve_proxy()
    try:
        return http_json(url, proxy=proxy, timeout=timeout)
    except Exception:
        if proxy:
            return http_json(url, proxy=None, timeout=timeout)
        raise


def steam_search(keyword, category):
    url = ("https://store.steampowered.com/api/storesearch/?term=" + quote(keyword) + "&l=schinese&cc=CN")
    j = _steam_get_json(url, timeout=6)
    out = []
    for it in (j.get("items") or [])[:10]:
        out.append({
            "title": it.get("name") or "",
            "subtitle": "",
            "year": "",
            "cover": it.get("tiny_image"),
            "meta": f"appid {it.get('id')}" + (" · metacritic " + str(it["metascore"]) if it.get("metascore") else ""),
            "ref": {"source": "steam", "id": it.get("id"), "title": it.get("name") or "",
                    "cover": it.get("tiny_image") or ""},
        })
    return out


def steam_draft(ref):
    appid = ref.get("id")
    data = {}
    try:
        j = _steam_get_json(f"https://store.steampowered.com/api/appdetails?appids={appid}&l=schinese&cc=CN", timeout=15)
        data = (j.get(str(appid)) or {}).get("data") or {}
    except Exception:
        data = {}
    infobox = []
    for label, key in [("开发商", "developers"), ("发行商", "publishers")]:
        if data.get(key):
            infobox.append({"key": label, "value": "、".join(data[key])})
    if data.get("genres"):
        infobox.append({"key": "官方分类", "value": "、".join(g.get("description", "") for g in data["genres"])})
    if (data.get("release_date") or {}).get("date"):
        infobox.append({"key": "发行日期", "value": data["release_date"]["date"]})
    if data.get("price_overview"):
        infobox.append({"key": "价格", "value": data["price_overview"].get("final_formatted", "")})
    if (data.get("metacritic") or {}).get("score"):
        infobox.append({"key": "Metacritic", "value": str(data["metacritic"]["score"])})
    creators = []
    if data.get("developers"):
        creators.append({"role": "开发商", "name": "、".join(data["developers"])})
    if data.get("publishers"):
        creators.append({"role": "发行商", "name": "、".join(data["publishers"])})
    year = ""
    m = re.search(r"(\d{4})", (data.get("release_date") or {}).get("date", ""))
    if m:
        year = m.group(1)
    return {
        "title": data.get("name") or ref.get("title") or "",
        "originalTitle": "",
        "year": year,
        "coverUrl": (f"https://cdn.cloudflare.steamstatic.com/steam/apps/{appid}/library_600x900.jpg"
                     if data else (ref.get("cover") or f"https://cdn.cloudflare.steamstatic.com/steam/apps/{appid}/header.jpg")),
        "coverReferer": "https://store.steampowered.com/",
        "summary": strip_html(data.get("detailed_description") or data.get("short_description")),
        "tags": [g.get("description") for g in (data.get("genres") or [])],
        "creators": creators,
        "infobox": infobox,
        "ratingRef": None,
        "ratingMeta": {},
        "source": {"name": "steam", "label": "Steam", "url": f"https://store.steampowered.com/app/{appid}", "id": str(appid)},
    }


# ---------------------------------------------------------------- 源：B站影视
def bilibili_search(keyword, category):
    st = "media_ft" if category == "movie" else "media_bangumi"
    url = ("https://api.bilibili.com/x/web-interface/search/type?search_type=" + st +
           "&keyword=" + quote(keyword) + "&page=1")
    j = http_json(url, headers={"Referer": "https://www.bilibili.com/"})
    res = ((j.get("data") or {}).get("result") or [])
    out = []
    for it in res[:10]:
        out.append({
            "title": strip_html(it.get("title") or ""),
            "subtitle": "",
            "year": str(it.get("pubtime") or "")[:4],
            "cover": (it.get("cover") or "").replace("http://", "https://"),
            "meta": (it.get("styles") or "") if isinstance(it.get("styles"), str) else "",
            "ref": {"source": "bilibili", "id": it.get("season_id") or it.get("aid"),
                    "url": it.get("url") or ""},
        })
    return out


def bilibili_draft(ref):
    md = {}
    if ref.get("id"):
        try:
            url = f"https://api.bilibili.com/pgc/view/web/season?season_id={ref['id']}"
            j = http_json(url, headers={"Referer": "https://www.bilibili.com/"})
            md = (j.get("result") or {})
        except Exception:
            md = {}
    infobox = []
    if md.get("publish"):
        infobox.append({"key": "开播", "value": {"time": str(md.get("publish", {}).get("pub_time", ""))}.get("time", "")})
    if md.get("areas"):
        infobox.append({"key": "地区", "value": "、".join(a.get("name", "") for a in md["areas"])})
    if md.get("styles"):
        infobox.append({"key": "风格", "value": md["styles"]})
    if md.get("evaluate"):
        infobox.append({"key": "简介", "value": strip_html(md["evaluate"])[:400]})
    return {
        "title": md.get("title") or ref.get("title") or "",
        "originalTitle": "",
        "year": str((md.get("publish") or {}).get("pub_time") or "")[:4],
        "coverUrl": md.get("cover") or ref.get("cover"),
        "coverReferer": "https://www.bilibili.com/",
        "summary": strip_html(md.get("evaluate") or ""),
        "tags": [],
        "creators": [],
        "infobox": [p for p in infobox if p.get("value")],
        "ratingRef": (md.get("rating") or {}).get("score"),
        "ratingMeta": {"votes": (md.get("rating") or {}).get("count")},
        "source": {"name": "bilibili", "label": "B站", "url": ref.get("url") or "", "id": str(ref.get("id") or "")},
    }


# ---------------------------------------------------------------- 源：AniList（动漫兜底）
def _anilist_post_json(payload, timeout=8):
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    proxy = resolve_proxy()
    try:
        return http_json("https://graphql.anilist.co", headers=headers, proxy=proxy, data=payload, method="POST", timeout=timeout)
    except Exception:
        if proxy:
            return http_json("https://graphql.anilist.co", headers=headers, proxy=None, data=payload, method="POST", timeout=timeout)
        raise


def anilist_search(keyword, category):
    q = 'query($s:String){Page(perPage:8){media(search:$s,type:ANIME){id title{romaji native} startDate{year} coverImage{large} averageScore}}}'
    payload = json.dumps({"query": q, "variables": {"s": keyword}}).encode("utf-8")
    try:
        j = _anilist_post_json(payload, timeout=6)
    except Exception:
        return []
    media = ((j.get("data") or {}).get("Page") or {}).get("media") or []
    out = []
    for m in media:
        out.append({
            "title": (m.get("title") or {}).get("romaji") or "",
            "subtitle": (m.get("title") or {}).get("native") or "",
            "year": str(((m.get("startDate") or {}).get("year")) or ""),
            "cover": (m.get("coverImage") or {}).get("large"),
            "meta": f"均分 {m.get('averageScore')}" if m.get("averageScore") else "",
            "ref": {"source": "anilist", "id": m.get("id")},
        })
    return out


def anilist_draft(ref):
    q = 'query($id:Int){Media(id:$id,type:ANIME){id title{romaji native} startDate{year month day} coverImage{large} averageScore description(asHtml:false) genres studios(isMain:true){nodes{name}} staff(perPage:4){nodes{name{full} primaryOccupations}}}}'
    payload = json.dumps({"query": q, "variables": {"id": ref.get("id")}}).encode("utf-8")
    j = _anilist_post_json(payload, timeout=10)
    m = (j.get("data") or {}).get("Media") or {}
    studios = [n.get("name") for n in ((m.get("studios") or {}).get("nodes") or [])]
    return {
        "title": (m.get("title") or {}).get("native") or "",
        "originalTitle": (m.get("title") or {}).get("romaji") or "",
        "year": str(((m.get("startDate") or {}).get("year")) or ""),
        "coverUrl": (m.get("coverImage") or {}).get("large"),
        "coverReferer": "https://anilist.co/",
        "summary": strip_html(m.get("description") or ""),
        "tags": m.get("genres") or [],
        "creators": [{"role": "制作", "name": "、".join(studios)}] if studios else [],
        "infobox": [{"key": "制作公司", "value": "、".join(studios)}] if studios else [],
        "ratingRef": round((m.get("averageScore") or 0) / 10, 1) if m.get("averageScore") else None,
        "ratingMeta": {},
        "source": {"name": "anilist", "label": "AniList", "url": f"https://anilist.co/anime/{m.get('id')}"},
    }


# ---------------------------------------------------------------- 链接解析
def _unescape_js(s):
    try:
        return json.loads('"' + s + '"')
    except Exception:
        return (s.replace("\\u003c", "<").replace("\\u003e", ">").replace("\\n", "\n")
                 .replace("\\/", "/").replace("\\\"", '"'))


def parse_qidian(book_id):
    url = f"https://m.qidian.com/book/{book_id}"
    status, body, final, _ = http_get(url)
    txt = body.decode("utf-8", "ignore")
    if status != 200 or len(txt) < 10000:
        raise RuntimeError("起点页面未能解析（可能被风控拦截）")

    def grab(pattern, default=""):
        m = re.search(pattern, txt, re.S)
        return _unescape_js(m.group(1)) if m else default

    name = grab(r'"bookName":"((?:[^"\\]|\\.)*)"')
    author = grab(r'"authorName":"((?:[^"\\]|\\.)*)"')
    desc = strip_html(grab(r'"desc":"((?:[^"\\]|\\.)*)"'))
    cover = ""
    mc = re.search(r'(https://bookcover\.yuewen\.com/qdbimg/[^"\s]+)', txt)
    if mc:
        cover = mc.group(1)
    # 起点页里有三类标签：bookTag（一级分类标签）、TagName 列表（编辑标签）、
    # 以及角色标签和推荐位里的 tagName。只取前两类，后两类会串味。
    book_tag = ""
    mt = re.search(r'"bookTag":\{[^}]*?"tagName":"((?:[^"\\]|\\.)*)"', txt)
    if mt:
        book_tag = _unescape_js(mt.group(1))
    edit_tags = []
    for t in re.findall(r'"TagName":"((?:[^"\\]|\\.)*)"', txt):
        t = _unescape_js(t)
        if t and t not in edit_tags:
            edit_tags.append(t)
    tags = ([book_tag] if book_tag else []) + [t for t in edit_tags if t != book_tag]
    tags = tags[:10]
    window = txt
    serial = ""
    msn = re.search(r'"actionStatus":"((?:[^"\\]|\\.)*)"', window)
    if msn:
        serial = _unescape_js(msn.group(1))
    words = ""
    mw = re.search(r'"wordsCnt":(\d+)', window)
    if mw:
        words = f"{int(mw.group(1)) / 10000:.1f} 万字"
    cat = ""
    mcat = re.search(r'"chanName":"((?:[^"\\]|\\.)*)"', window)
    if mcat:
        cat = _unescape_js(mcat.group(1))
    sub = ""
    msub = re.search(r'"subCateName":"((?:[^"\\]|\\.)*)"', window)
    if msub:
        sub = _unescape_js(msub.group(1))
    infobox = []
    if cat:
        infobox.append({"key": "分类", "value": f"{cat} · {sub}" if sub else cat})
    if author:
        infobox.append({"key": "作者", "value": author})
    if serial:
        infobox.append({"key": "连载状态", "value": serial})
    if words:
        infobox.append({"key": "字数", "value": words})
    return {
        "title": name, "originalTitle": "", "year": "", "coverUrl": cover,
        "coverReferer": "https://book.qidian.com/", "summary": desc, "tags": tags,
        "creators": [{"role": "作者", "name": author}] if author else [],
        "infobox": infobox, "ratingRef": None, "ratingMeta": {},
        "source": {"name": "qidian", "label": "起点", "url": url, "id": str(book_id)},
    }


def _fanqie_decode_image_url(value):
    """还原番茄页面里的 HTML 实体和 JSON 转义斜杠。"""
    if not isinstance(value, str):
        return ""
    value = _html.unescape(value).strip()
    return value.replace("\\u002F", "/").replace("\\u002f", "/").replace("\\/", "/")


def _fanqie_cover_candidates(txt, title):
    """按可信度收集番茄书籍封面；排除详情页里的作者头像。"""
    candidates = []

    def add(url):
        url = _fanqie_decode_image_url(url)
        if not url.startswith(("http://", "https://")):
            return
        if "-novel-sign" not in url and "p3-reading-sign" not in url:
            return
        if url not in candidates:
            candidates.append(url)

    # 1) JSON-LD 的 image 与书名直接关联，是主封面最可靠的来源。
    for raw in re.findall(r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
                          txt, re.S | re.I):
        try:
            data = json.loads(_html.unescape(raw).strip())
        except Exception:
            continue
        stack = [data]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                if node.get("@type") in ("NewsArticle", "Book", "CreativeWork") and node.get("image"):
                    headline = str(node.get("headline") or node.get("name") or "")
                    title_key = re.sub(r"\s+", "", title or "")
                    if not title_key or title_key in re.sub(r"\s+", "", headline):
                        images = node["image"]
                        if isinstance(images, str):
                            add(images)
                        elif isinstance(images, list):
                            for image in images:
                                add(image if isinstance(image, str) else (image or {}).get("url"))
                        elif isinstance(images, dict):
                            add(images.get("url") or images.get("contentUrl"))
                stack.extend(node.values())
            elif isinstance(node, list):
                stack.extend(node)

    # 2) 页面 img 标签：保留 p9 主封面，排除 author-img / alt 含「作者」的头像。
    author_urls = set()
    for tag in re.findall(r'<img\b[^>]*>', txt, re.S | re.I):
        src = re.search(r'\bsrc=["\']([^"\']+)["\']', tag, re.I)
        alt = re.search(r'\balt=["\']([^"\']*)["\']', tag, re.I)
        cls = re.search(r'\bclass=["\']([^"\']*)["\']', tag, re.I)
        if not src:
            continue
        src = _fanqie_decode_image_url(src.group(1))
        alt = _html.unescape(alt.group(1)) if alt else ""
        cls = _html.unescape(cls.group(1)) if cls else ""
        if "作者" in alt or "author-img" in cls:
            author_urls.add(src)
            continue
        add(src)

    # 3) 兜底：只接受能明确排除作者头像的 p3 候选。
    for raw in re.findall(r'https://p3-reading-sign[^"\'\s<>\\]+', txt, re.I):
        url = _fanqie_decode_image_url(raw)
        if url not in author_urls:
            add(url)
    for raw in re.findall(r'https://p\d+-novel-sign[^"\'\s<>\\]+', txt, re.I):
        add(raw)
    for raw in re.findall(r'https://p\d+-reading-sign[^"\'\s<>\\]+', txt, re.I):
        url = _fanqie_decode_image_url(raw)
        if url not in author_urls:
            add(url)

    return candidates


def _pick_fanqie_cover(txt, title):
    """下载并校验番茄封面候选，优先书封，失败再回退。"""
    candidates = _fanqie_cover_candidates(txt, title)
    if not candidates:
        return ""
    candidates.sort(key=lambda u: (
        0 if re.search(r"/p9-novel-sign", u) else (1 if "-novel-sign" in u else 2),
        0 if "x-signature=" in u else 1,
        0 if "novel-pic" in u else 1,
    ))
    for url in candidates:
        try:
            body = _download_image(url, referer="https://fanqienovel.com/", timeout=10)
            if not body:
                continue
            size = _image_size(body)
            if not size:
                continue
            width, height = size
            if width < 150 or height < 200:
                continue
            return url
        except Exception:
            continue
    return ""


def parse_fanqie(book_id):
    url = f"https://fanqienovel.com/page/{book_id}"
    status, body, final, _ = http_get(url, headers={"Referer": "https://fanqienovel.com/"})
    txt = body.decode("utf-8", "ignore")
    if status != 200 or len(txt) < 10000:
        raise RuntimeError("番茄页面未能解析")
    title = ""
    mt = re.search(r'<title>(.*?)</title>', txt, re.S)
    if mt:
        title = re.split(r"[_\|]", strip_html(mt.group(1)))[0].replace("完整版在线免费阅读", "").strip()
    author = ""
    ma = re.search(r'"author":"((?:[^"\\]|\\.)*)"', txt)
    if ma:
        author = _unescape_js(ma.group(1))
    desc = ""
    md = re.search(r'"abstract":"((?:[^"\\]|\\.)*)"', txt)
    if md:
        desc = strip_html(_unescape_js(md.group(1)))
    cover = ""
    try:
        cover = _pick_fanqie_cover(txt, title)
    except Exception:
        cover = ""
    words = ""
    mw = re.search(r'"wordNumber":(\d+)', txt)
    if mw:
        words = mw.group(1)
    infobox = []
    if author:
        infobox.append({"key": "作者", "value": author})
    if words:
        infobox.append({"key": "字数", "value": f"{int(words)/10000:.1f} 万字" if words.isdigit() else words})
    return {
        "title": title, "originalTitle": "", "year": "", "coverUrl": cover,
        "coverReferer": "https://fanqienovel.com/", "summary": desc, "tags": [],
        "creators": [{"role": "作者", "name": author}] if author else [],
        "infobox": infobox, "ratingRef": None, "ratingMeta": {},
        "source": {"name": "fanqie", "label": "番茄", "url": url, "id": str(book_id)},
    }


def parse_ciweimao(book_id):
    url = f"https://www.ciweimao.com/book/{book_id}"
    status, body, final, _ = http_get(url)
    txt = body.decode("utf-8", "ignore")
    if status != 200 or len(txt) < 5000:
        raise RuntimeError("刺猬猫页面未能解析")
    og = dict(re.findall(r'<meta property="([^"]+)" content="([^"]*)"', txt))
    infobox = []
    if og.get("og:novel:category"):
        infobox.append({"key": "分类", "value": og["og:novel:category"]})
    if og.get("og:novel:author"):
        infobox.append({"key": "作者", "value": og["og:novel:author"]})
    return {
        "title": og.get("og:novel:book_name") or "",
        "originalTitle": "",
        "year": "",
        "coverUrl": og.get("og:image") or "",
        "coverReferer": "https://www.ciweimao.com/",
        "summary": strip_html(og.get("og:description") or ""),
        "tags": [],
        "creators": [{"role": "作者", "name": og.get("og:novel:author")}] if og.get("og:novel:author") else [],
        "infobox": infobox, "ratingRef": None, "ratingMeta": {},
        "source": {"name": "ciweimao", "label": "刺猬猫", "url": url, "id": str(book_id)},
    }


def parse_douban_link(url):
    m = re.search(r"/subject/(\d+)", url)
    if not m:
        raise RuntimeError("不是有效的豆瓣条目链接")
    kind = "book" if "book.douban.com" in url else "movie"
    if kind == "movie":
        raise RuntimeError("豆瓣影视详情页有反爬保护，无法解析；请在影视剧分类里用 Bangumi 或 B站源搜索")
    ref = {"source": "douban", "kind": "book", "url": f"https://book.douban.com/subject/{m.group(1)}/",
           "id": m.group(1), "title": "", "year": "", "cover": ""}
    # 用 suggest 兜底拿标题与封面
    try:
        status, body, final, _ = http_get(ref["url"], headers={"Referer": "https://book.douban.com/"})
        txt = body.decode("utf-8", "ignore")
        mt = re.search(r'<span property="v:itemreviewed">(.*?)</span>', txt, re.S)
        if mt:
            ref["title"] = strip_html(mt.group(1))
        mp = re.search(r'<img[^>]+src="([^"]+)"[^>]*rel="v:photo"', txt)
        if mp:
            ref["cover"] = mp.group(1)
        my = re.search(r'出版年:</span>\s*(?:<a[^>]*>)?([^<]+)', txt)
        if my:
            ref["year"] = my.group(1).strip()[:4]
    except Exception:
        pass
    draft = douban_draft(ref)
    if not draft.get("title"):
        raise RuntimeError("豆瓣条目解析失败，请手动填写")
    return draft


def parse_bangumi_link(url):
    m = re.search(r"/subject/(\d+)", url)
    if not m:
        raise RuntimeError("不是有效的 Bangumi 条目链接")
    return bangumi_draft({"id": m.group(1)})


def parse_steam_link(url):
    m = re.search(r"/app/(\d+)", url)
    if not m:
        raise RuntimeError("不是有效的 Steam 链接")
    return steam_draft({"id": m.group(1)})


def parse_link(url, category=None):
    url = (url or "").strip()
    if not url.startswith("http"):
        raise RuntimeError("请输入以 http 开头的链接")
    if "qidian.com" in url:
        m = re.search(r"/book/(\d+)", url) or re.search(r"bookid=(\d+)", url) or re.search(r"/(\d{6,})", url)
        if not m:
            raise RuntimeError("没找到起点书籍 ID")
        return parse_qidian(m.group(1))
    if "fanqienovel.com" in url:
        m = re.search(r"/page/(\d+)", url) or re.search(r"item_id=(\d+)", url) or re.search(r"book_id=(\d+)", url)
        if not m:
            raise RuntimeError("没找到番茄书籍 ID")
        return parse_fanqie(m.group(1))
    if "ciweimao.com" in url:
        m = re.search(r"/book/(\d+)", url)
        if not m:
            raise RuntimeError("没找到刺猬猫书籍 ID")
        return parse_ciweimao(m.group(1))
    if "douban.com" in url:
        return parse_douban_link(url)
    if "bgm.tv" in url or "bangumi.tv" in url:
        return parse_bangumi_link(url)
    if "steampowered.com" in url:
        return parse_steam_link(url)
    if "hongguoduanju.com" in url:
        return parse_hongguo_link(url)
    raise RuntimeError("暂不支持这个站点的链接（支持：起点 / 番茄 / 刺猬猫 / 豆瓣图书 / Bangumi / Steam / 红果搜索页）")


# ---------------------------------------------------------------- 搜索引擎桥接（网文兜底）
def bing_ids(keyword, site, pattern):
    q = keyword + " site:" + site
    url = "https://cn.bing.com/search?q=" + quote(q)
    try:
        status, body, final, _ = http_get(url)
    except Exception:
        return []
    txt = body.decode("utf-8", "ignore")
    ids = list(dict.fromkeys(re.findall(pattern, txt)))
    return ids[:3]


def web_search(keyword, category):
    """先用必应定位起点/番茄官方页，再直接解析成成品草稿。"""
    drafts, errs = [], []
    for site, pattern, parser in [
        ("qidian.com", r"qidian\.com/book/(\d{6,})", parse_qidian),
        ("fanqienovel.com", r"fanqienovel\.com/page/(\d{8,})", parse_fanqie),
    ]:
        for bid in bing_ids(keyword, site, pattern):
            try:
                d = parser(bid)
                if d.get("title"):
                    d["_ready"] = True
                    drafts.append({
                        "title": d["title"], "subtitle": d.get("originalTitle") or "",
                        "year": d.get("year") or "", "cover": d.get("coverUrl"),
                        "meta": "来自 " + d["source"]["label"] + " 官方页", "draft": d,
                    })
            except Exception as e:
                errs.append(str(e))
    return drafts


# ---------------------------------------------------------------- 红果短剧
HG_HEADERS = {"Referer": "https://hongguoduanju.com/", "Accept": "application/json, text/plain, */*"}


def _hg_draft(vd, it):
    try:
        date = datetime.fromtimestamp(int(vd.get("create_time"))).strftime("%Y-%m-%d")
    except Exception:
        date = ""
    tags = [c.get("name") for c in (vd.get("category_list") or []) if c.get("name")]
    cast = []
    for c in (vd.get("celebrities") or []):
        name = (c.get("nickname") or "").strip()
        if not name:
            continue
        role = (c.get("sub_title") or "").replace("饰", "").strip()
        cast.append({"role": "主演", "name": f"{name}（饰 {role}）" if role else name})
    infobox = []
    if vd.get("episode_cnt"):
        infobox.append({"key": "集数", "value": f"全 {vd['episode_cnt']} 集"})
    if date:
        infobox.append({"key": "上线日期", "value": date})
    for key, val in (("热度", (vd.get("hot_score_data") or {}).get("text")),
                     ("收藏", vd.get("favorite_text")), ("点赞", vd.get("like_text"))):
        if val:
            infobox.append({"key": key, "value": str(val)})
    return {
        "title": (vd.get("series_title") or it.get("name") or "").strip(),
        "originalTitle": "",
        "aliases": [],
        "year": date[:4],
        "tags": tags[:8],
        "summary": vd.get("series_intro") or "",
        "creators": cast,
        "infobox": infobox,
        "coverUrl": vd.get("series_cover") or "",
        "coverReferer": "https://hongguoduanju.com/",
        "source": {"name": "hongguo", "label": "红果"},
    }


def hongguo_search(keyword, category=None):
    url = "https://hongguoduanju.com/api/search/result?aid=8662&query=" + quote(keyword)
    j = http_json(url, headers=HG_HEADERS, timeout=20)
    out = []
    for it in (j.get("searchList") or []):
        vd = it.get("video_data") or {}
        if not vd.get("series_id"):
            continue
        draft = _hg_draft(vd, it)
        if not draft["title"]:
            continue
        meta = " · ".join([x for x in ["红果短剧", vd.get("episode_right_text") or "",
                                       (vd.get("hot_score_data") or {}).get("text") or ""] if x])
        out.append({
            "title": draft["title"],
            "subtitle": "",
            "year": draft["year"],
            "cover": draft["coverUrl"],
            "meta": meta,
            "draft": draft,
            "ref": {"source": "hongguo", "id": str(vd.get("series_id")), "title": draft["title"]},
        })
    return out[:10]


def hongguo_draft(ref):
    ref = ref or {}
    sid = str(ref.get("id") or "")
    title = (ref.get("title") or "").strip()
    if not title:
        raise RuntimeError("红果条目缺少标题，请用剧名重新搜索")
    for it in hongguo_search(title):
        if not sid or str((it.get("ref") or {}).get("id")) == sid:
            return it["draft"]
    raise RuntimeError("红果没找到这部剧")


def parse_hongguo_link(url):
    m = re.search(r"/search/([^/?#]+)", url)
    kw = ""
    if m:
        kw = unquote(m.group(1))
    else:
        q = parse_qs(urlparse(url).query)
        kw = (q.get("keyword") or q.get("q") or [""])[0]
    if not kw.strip():
        raise RuntimeError("红果只认「搜索结果页链接」或剧名搜索；/s/ 分享短链里没有剧名")
    items = hongguo_search(kw.strip())
    if not items:
        raise RuntimeError("红果没搜到这部剧，换个剧名试试")
    return items[0]["draft"]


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
        parsed = urlparse(value)
        valid = (parsed.scheme.lower() in ("http", "https") and parsed.netloc and parsed.hostname
                 and not parsed.username and not parsed.password and parsed.port != 0)
    except ValueError:
        valid = False
    if not valid or re.search(r"[\s\x00-\x1f\x7f]", value):
        raise ValueError("沉浸背景请填写完整的 HTTP 或 HTTPS 图片链接")
    return value


def download_background_image(url):
    """有界下载用户明确添加的图片直链，沿用现有代理设置。"""
    try:
        proxy = resolve_proxy()
    except Exception:
        proxy = None
    proxies = [proxy, None] if proxy else [None]
    for px in proxies:
        try:
            opener = build_opener(ProxyHandler({"http": px, "https": px} if px else {}))
            parsed = urlparse(url)
            request = Request(url, headers={"User-Agent": UA, "Accept": "image/*",
                                           "Referer": f"{parsed.scheme}://{parsed.netloc}/"})
            with opener.open(request, timeout=15) as response:
                if response.status != 200:
                    continue
                declared = response.headers.get("Content-Length", "")
                if declared.isdigit() and int(declared) > BACKGROUND_IMAGE_LIMIT:
                    raise ValueError("沉浸图片不能超过 20 MB")
                raw = response.read(BACKGROUND_IMAGE_LIMIT + 1)
                if len(raw) > BACKGROUND_IMAGE_LIMIT:
                    raise ValueError("沉浸图片不能超过 20 MB")
                return raw
        except (HTTPError, URLError, OSError):
            continue
    raise ValueError("图片下载失败，请确认是可访问的图片直链后重试")


def save_immersive_image(value):
    url = validate_immersive_background(value)
    if not url or url.startswith("/covers/"):
        raise ValueError("请填写完整的 HTTP 或 HTTPS 图片直链")
    raw = download_background_image(url)
    if not raw or len(raw) > BACKGROUND_IMAGE_LIMIT:
        raise ValueError("沉浸图片为空或超过 20 MB")
    size = _image_size(raw)
    if not size:
        raise ValueError("链接没有返回有效的 PNG、JPEG、WebP 或 GIF 图片")
    name = "background_" + hashlib.sha256(raw).hexdigest() + _image_ext(raw, url)
    with _lock:
        load_library()  # 下载期间档案损坏时也不能继续写入资源。
        ensure_dirs()
        store_media("covers", name, raw, touch=True)
    return {"url": "/covers/" + name, "width": size[0], "height": size[1], "bytes": len(raw)}


def save_uploaded_immersive_image(raw):
    """Validate and save a locally selected or pasted image without trusting its filename or MIME type."""
    if not raw or len(raw) > BACKGROUND_IMAGE_LIMIT:
        raise ValueError("沉浸图片为空或超过 20 MB")
    size = _image_size(raw)
    if not size:
        raise ValueError("文件不是有效的 PNG、JPEG、WebP 或 GIF 图片")
    name = "background_" + hashlib.sha256(raw).hexdigest() + _image_ext(raw, "")
    with _lock:
        load_library()
        ensure_dirs()
        store_media("covers", name, raw, touch=True)
    return {"url": "/covers/" + name, "width": size[0], "height": size[1], "bytes": len(raw)}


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
    ext = _image_ext(raw, "")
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
    ext = _image_ext(raw, "")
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
    if _image_size(result) != (width, target) or _image_ext(result, "") != "." + fmt:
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
            self.state = dict(phase="preparing", active=True, message="正在检查组件…", done=0, total=0, issues=[])
            self.thread = threading.Thread(target=self.run, args=(operation, body), name="upscale")
            self.thread.start()

    def run(self, operation, body):
        try:
            rows = []
            if operation == "start":
                catalog, inventory = upscale_inventory()
                group = next(g for g in catalog["groups"] if g["id"] == body["group"])
                if group["token"] != body["token"]:
                    raise ValueError("这组图片已有变化，请刷新后重新选择")
                rows = [r for r in inventory.values() if r["group"] == body["group"] and r["displayHeight"] < body["height"]]
                if not rows:
                    raise ValueError("这组没有低于目标高度的图片")
            self.check()
            component = prepare_upscale_component(body.get("folder"), operation == "install",
                                                  lambda msg: self.publish(message=msg), self.check)
            if operation != "start" or not self.tested:
                self.publish(message="正在用测试图检测显卡和成图尺寸…")
                self.tested = False
                probe_upscale(component, self.check)
                self.tested = True
            if operation == "start":
                message = self.batch(component, rows, body["height"])
            else:
                message = "组件就绪，显卡试跑和尺寸校验已通过。"
            self.publish(phase="finished", active=False, message=message)
        except UpscaleCancelled:
            self.publish(phase="cancelled", active=False, message="本批已取消，档案保留原图。")
        except Exception as exc:
            log_event("upscale", operation, "fail", str(exc), logging.WARNING)
            self.publish(phase="failed", active=False, message=str(exc))

    def batch(self, component, rows, height):
        prepared, issues = [], []
        with tempfile.TemporaryDirectory(prefix="pea-upscale-") as temp:
            root = Path(temp)
            for i, row in enumerate(rows):
                self.check()
                self.publish(phase="running", total=len(rows), done=i, message=f"正在处理 {row['title']}")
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
                except (OSError, ValueError) as exc:
                    issues.append(f"{row['title']}（{row['width']} × {row['height']}） · {exc}")
                    self.publish(issues=list(issues))
            with self.lock:
                self.check()
                self.state.update(phase="committing", done=len(rows), message="正在保存并更新轮播绑定…")
            saved, bindings = commit_upscale(prepared)
        skipped = len(prepared) - saved
        return f"已高清化 {saved} 张，更新 {bindings} 处绑定。绑定变更跳过 {skipped} 张，失败 {len(issues)} 张。"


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


def apply_source_rating(target, incoming):
    """来源分数和统计信息成对更新，避免新评分沿用旧来源的人数。"""
    score = incoming.get("ratingRef")
    if score in (None, "") or isinstance(score, bool):
        return
    try:
        score = float(score)
    except (TypeError, ValueError, OverflowError):
        return
    if not 0 <= score <= 10:
        return
    target["ratingRef"] = score
    meta = incoming.get("ratingMeta")
    target["ratingMeta"] = dict(meta) if isinstance(meta, dict) else {}


def bookmark_rating_meta(source, obj, infobox):
    meta = obj.get("ratingMeta")
    total = meta.get("total") if isinstance(meta, dict) else None
    listed = next((item["value"] for item in infobox if item["key"] == "评分人数"), None)
    for value in (total, listed):
        number = re.fullmatch(r"([0-9]{1,15})(?:\.0+)?", str(value).strip())
        if number:
            return {"source": source, "total": int(number[1])}
    return {"source": source}


def normalize_series_links(links, valid_ids=None):
    """同一系列只保留首次出现的关联，与读取旧档案时的成员索引一致。"""
    check_series_links(links)
    result = []
    seen = set()
    for link in links:
        sid = link["id"]
        if sid in seen or (valid_ids is not None and sid not in valid_ids):
            continue
        seen.add(sid)
        role = link.get("role")
        if not isinstance(role, str) or role not in SERIES_ROLES:
            role = "main"
        result.append({**link, "role": role, "required": bool(link.get("required", True))})
    return result


def normalize_details(item, payload):
    """作品与系列共有的可编辑资料。未提交的字段沿用已有值，空列表可明确清空。"""
    for key in ("originalTitle", "summary"):
        item[key] = (payload.get(key, item.get(key)) or "").strip()
    item["tags"] = [t for t in (payload.get("tags", item.get("tags")) or []) if t]
    creators = payload.get("creators", item.get("creators")) or []
    item["creators"] = [c for c in creators if c and c.get("name")]
    item["source"] = payload.get("source") or item.get("source") or {"name": "manual", "label": "手动"}
    for key in ("infobox", "userFields"):
        fields = payload.get(key, item.get(key)) or []
        item[key] = [p for p in fields if p.get("key") and p.get("value") not in (None, "")]
    apply_immersive_background(item, payload)
    apply_bgm(item, payload)
    cover = payload.get("cover")
    if cover is None:
        cover = payload.get("coverUrl")
    if cover is None:
        cover = item.get("cover")
    if cover and not str(cover).startswith(("covers/", "/covers/")):
        local = save_cover(cover, referer=payload.get("coverReferer"), proxy=bool(payload.get("coverProxy")))
        cover = local or item.get("cover")
    item["cover"] = cover or ""
    item["createdAt"] = item.get("createdAt") or now_iso()
    item["updatedAt"] = now_iso()
    fill_item_defaults(item)
    return item


def normalize_work(payload, existing=None):
    work = dict(existing or {})
    work["id"] = work.get("id") or new_id("w_")
    category = payload.get("category") or work.get("category") or "book"
    work["category"] = category if category in CATEGORIES else "book"
    work["title"] = (payload.get("title") or work.get("title") or "").strip()
    work["aliases"] = [a for a in (payload.get("aliases", work.get("aliases")) or []) if a]
    work["year"] = str(payload.get("year", work.get("year")) or "").strip()
    apply_source_rating(work, payload)
    links = payload.get("seriesLinks")
    if links is None:
        links = work.get("seriesLinks") or []
    work["seriesLinks"] = normalize_series_links(links)
    return normalize_details(work, payload)


def normalize_series(payload, existing=None):
    series = dict(existing or {})
    series["id"] = series.get("id") or new_id("s_")
    series["name"] = (payload.get("name") or series.get("name") or "").strip()
    kind = payload.get("kind") or series.get("kind") or "mixed"
    series["kind"] = kind if kind in SERIES_KINDS else "mixed"
    series["note"] = (payload.get("note", series.get("note")) or "").strip()
    order = payload.get("memberOrder", series.get("memberOrder"))
    if isinstance(order, list):
        ids = (str(wid or "").strip() for wid in order)
        series["memberOrder"] = list(dict.fromkeys(wid for wid in ids if wid))
    return normalize_details(series, payload)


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
    """只接受 TMDB 的 movie/tv 数字 ID 详情页，返回规范化地址。"""
    raw = str(url or "").strip()
    if not raw:
        raise ValueError("缺少 TMDB 来源地址")
    if len(raw) > 500:
        raise ValueError("TMDB 来源地址过长")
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


def _tmdb_work_identity(work):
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


def merge_infobox(existing, incoming, *, overwrite):
    """保留自填字段、扩展属性和原有顺序，按键补入或更新来源资料。"""
    result = [dict(item) for item in existing or [] if isinstance(item, dict) and item.get("key")]
    positions = {str(item["key"]).strip(): i for i, item in enumerate(result)}
    for field in incoming:
        key = field["key"]
        if key not in positions:
            positions[key] = len(result)
            result.append(dict(field))
        else:
            previous = result[positions[key]]
            if overwrite or previous.get("value") in (None, ""):
                previous.update(field)
    return result


def merge_work_details(existing, draft, *, overwrite):
    """来源资料只更新描述字段。个人评分、经历、系列、自填字段由原作品提供。"""
    payload = dict(existing)
    for field in ("title", "originalTitle", "year", "summary", "aliases", "tags", "creators"):
        value = draft.get(field)
        current = existing.get(field)
        if isinstance(current, str):
            current = current.strip()
        if value and (overwrite or not current):
            payload[field] = value
    if draft.get("source") and (overwrite or (existing.get("source") or {}).get("name") in (None, "", "manual")):
        payload["source"] = draft["source"]
    if overwrite or existing.get("ratingRef") in (None, ""):
        apply_source_rating(payload, draft)
    cover = draft.get("coverUrl") or draft.get("cover")
    if cover and (overwrite or not existing.get("cover")):
        payload["cover"] = cover
        payload["coverReferer"] = draft.get("coverReferer")
        payload["coverProxy"] = draft.get("coverProxy", False)
    return payload


def _tmdb_update_work(work, draft, *, overwrite):
    existing = dict(work)
    if overwrite and _tmdb_work_identity(existing) != _tmdb_work_identity(draft):
        existing.pop("ratingRef", None)
        existing.pop("ratingMeta", None)
    payload = merge_work_details(existing, {**draft, "coverProxy": True}, overwrite=overwrite)
    payload["category"] = "movie"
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


def import_tmdb_work(raw, target_id=None, overrides=None, rating=None, first_experience=None, mode="merge",
                     confirmed_change=None):
    """校验并保存 TMDB 资料；mode=merge 只补空，mode=overwrite 覆盖 TMDB 字段。"""
    mode = str(mode or "merge").strip().lower()
    if mode not in TMDB_IMPORT_MODES:
        raise ValueError("导入方式不正确")
    draft = validate_tmdb_payload(raw)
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
        if existing:
            merged = _tmdb_update_work(existing, draft, overwrite=mode == "overwrite")
            # 旧版新增表单总会提交空背景和空音乐。仅在明确指定编辑目标时允许解绑。
            if isinstance(overrides, dict):
                if target or draft.get("immersiveBackgroundUrls"):
                    apply_immersive_background(merged, overrides)
                if target or draft.get("bgm"):
                    apply_bgm(merged, overrides)
            works = lib.get("works") or []
            for i, w in enumerate(works):
                if str(w.get("id")) == str(existing.get("id")):
                    works[i] = merged
                    break
            save_library(lib, media_keys=changed_media_keys(lib, existing, merged))
            return "updated", merged
        experience = _tmdb_first_experience(first_experience) if first_experience else None
        score = rating_score(rating, strict=True) if rating not in (None, "") else None
        work = normalize_work(draft)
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


def experience_order(entry):
    return (entry.get("date") or "", entry.get("createdAt") or "")


def effective_experience(work):
    """日期和添加时间相同时，取入库顺序靠后的记录。"""
    return max(reversed(work.get("experiences") or []), key=experience_order, default=None)


def experience_status(entry):
    status = entry.get("status") if entry else None
    return status if status in STATUS_ORDER else "not_started"


def effective_status(work):
    return experience_status(effective_experience(work))


def experience_records(item):
    """按原始存储顺序为缺少编号的旧经历生成稳定标识，只在编辑时写入。"""
    records = []
    seen = set()
    for index, entry in enumerate(item.get("experiences") or []):
        ident = entry.get("id")
        if not ident or ident in seen:
            raw = json.dumps([item.get("id"), index, entry], sort_keys=True, ensure_ascii=False)
            ident = "legacy_" + hashlib.sha256(raw.encode()).hexdigest()[:24]
            entry = dict(entry, id=ident)
        seen.add(ident)
        records.append(entry)
    return records


def cover_url(item):
    cover = item.get("cover") or ""
    return "/" + cover.lstrip("/") if cover else ""


def work_view(work):
    v = dict(work)
    records = sorted(experience_records(work), key=experience_order)
    current = records[-1] if records else None
    v["experiences"] = records
    v["status"] = experience_status(current)
    v["statusLabel"] = STATUS_LABELS.get(work.get("category"), {}).get(v["status"], v["status"])
    v["coverUrl"] = cover_url(work)
    v["currentExperienceId"] = current["id"] if current else None
    v["lastExperienceAt"] = (current.get("date") or "") if current else ""
    links = work.get("seriesLinks") or []
    v["seriesLinks"] = links
    v["primarySeriesId"] = links[0]["id"] if links else None
    return v


# ---------------------------------------------------------------- 系列
def update_member_order(series, *, added=(), removed=()):
    """只维护已自定义的顺序。没有顺序的系列由视图按年份和标题排序。"""
    order = series.get("memberOrder")
    if order is None:
        return
    kept = [wid for wid in order if wid not in removed]
    ordered = set(kept)
    kept.extend(wid for wid in dict.fromkeys(added) if wid not in ordered)
    if kept != order:
        series["memberOrder"] = kept
        series["updatedAt"] = now_iso()


def related_series(lib, before, after):
    """从作品端增删关联时，旧系列和新系列都要参与保存与刷新。"""
    old = {link["id"] for link in before.get("seriesLinks", [])}
    new = {link["id"] for link in after.get("seriesLinks", [])}
    affected = old | new
    items = [s for s in lib["series"] if s["id"] in affected]
    for series in items:
        if series["id"] not in new:
            update_member_order(series, removed={before["id"]})
        elif series["id"] not in old:
            update_member_order(series, added=[after["id"]])
    return items


def series_member_index(lib, series_ids):
    """一次扫描构建系列成员索引，避免批量生成视图时重复遍历全库。"""
    members = {sid: [] for sid in series_ids}
    if not members:
        return members
    for work in lib.get("works", []):
        seen = set()
        for link in work.get("seriesLinks") or []:
            sid = link.get("id")
            if sid not in members or sid in seen:
                continue
            # 旧档案的重复关联沿用第一条角色和必选标记。
            seen.add(sid)
            members[sid].append((work, link))
    return members


def series_views(lib, series):
    index = series_member_index(lib, (item["id"] for item in series))
    return [series_view(item, lib, index[item["id"]]) for item in series]


def series_view(s, lib, linked_members=None):
    """系列视图：成员、分类分布、平均分、进度都由成员实时算出。"""
    members = []
    if linked_members is None:
        linked_members = series_member_index(lib, [s["id"]])[s["id"]]
    for w, link in linked_members:
        current = effective_experience(w)
        st = experience_status(current)
        cat = w.get("category") or "book"
        members.append({
            "id": w["id"], "title": w.get("title") or "", "category": cat,
            "year": str(w.get("year") or ""), "status": st,
            "statusLabel": STATUS_LABELS.get(cat, {}).get(st, st),
            "rating": w.get("rating"),
            "coverUrl": cover_url(w),
            "role": link.get("role") or "main", "required": bool(link.get("required", True)),
            "lastExperienceAt": (current.get("date") or "") if current else "",
        })
    order_index = {wid: idx for idx, wid in enumerate(dict.fromkeys(s.get("memberOrder") or []))}
    members.sort(key=lambda m: (order_index.get(m["id"], len(order_index)), m["year"] or "9999", m["title"]))
    total = len(members)
    cnt = {}
    for m in members:
        cnt[m["status"]] = cnt.get(m["status"], 0) + 1
    completed, active = cnt.get("completed", 0), cnt.get("active", 0)
    dropped, paused = cnt.get("dropped", 0), cnt.get("paused", 0)
    if not total:
        base = "not_started"
    elif completed == total:
        base = "completed"
    elif active:
        base = "active"
    elif paused:
        base = "paused"
    elif dropped and dropped >= max(1, total // 2):
        base = "dropped"
    else:
        base = "planned"
    mix = {}
    for m in members:
        mix[m["category"]] = mix.get(m["category"], 0) + 1
    rated = [m["rating"] for m in members if m["rating"] is not None]
    years = sorted({m["year"] for m in members if m.get("year")})
    v = dict(s)
    v["coverUrl"] = cover_url(s)
    v["kindLabel"] = SERIES_KINDS.get(s.get("kind"), "")
    v["members"] = members
    v["memberCount"] = total
    v["catMix"] = [{"key": k, "label": CATEGORIES.get(k, {}).get("label", k), "count": n}
                   for k, n in sorted(mix.items(), key=lambda kv: -kv[1])]
    v["baseStatus"] = base
    v["baseStatusLabel"] = SERIES_STATUS_LABELS.get(base, "未开始")
    v["progress"] = f"{completed}/{total}" if total else "0/0"
    v["completedCount"] = completed
    v["activeCount"] = active
    v["droppedCount"] = dropped
    v["avgRating"] = round(sum(rated) / len(rated), 2) if rated else None
    v["ratedCount"] = len(rated)
    v["yearRange"] = (years[0] if len(years) == 1 else f"{years[0]} – {years[-1]}") if years else ""
    v["experiences"] = sorted(experience_records(s), key=experience_order)
    return v


# ---------------------------------------------------------------- HTTP 层
class Handler(BaseHTTPRequestHandler):
    # HTTP Server 头只能放 ASCII：版本号缺失时用 unversioned，避免中文写进响应头。
    server_version = "GRDAG/" + VERSION_ASCII
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def end_headers(self):
        coordinator = getattr(self.server, "updater", None)
        if coordinator and (coordinator.ready or coordinator.stopping):
            self.close_connection = True
            self.send_header("Connection", "close")
        super().end_headers()

    # --- 输出工具
    def _send(self, code, body, ctype="application/json; charset=utf-8", extra_headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if self.command == "HEAD":
            return
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def send_json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def read_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {}
        raw = self.rfile.read(n)
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

    def serve_file(self, path):
        if not os.path.exists(path):
            self._send(404, "not found", "text/plain; charset=utf-8")
            return
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        with open(path, "rb") as f:
            self._send(200, f.read(), ctype)

    def serve_image(self, url):
        preview = url.path == "/api/img"
        if preview:
            source = parse_qs(url.query).get("url", [""])[0]
            path = cache_remote_image(source)
        else:
            name = unquote(url.path.removeprefix("/covers/"))

        # 普通封面和预览按来源网址命名，原址可以换图。只有按内容命名的原图可长期复用。
        immutable = not preview and re.fullmatch(r"background_[a-f0-9]{64}\.(?:png|jpe?g|webp|gif)", name)
        cache = "private, max-age=31536000, immutable" if immutable else "private, no-cache"
        validators = self.headers.get("If-None-Match", "").split(",")
        body = None
        # 读取期间避免素材整理移动文件；发送响应前释放锁，慢连接不会阻塞写入。
        with _media_lock:
            if not preview:
                path = find_media("covers", name)
            if path:
                with open(path, "rb") as image:
                    info = os.fstat(image.fileno())
                    tag = f'"{info.st_ino:x}-{info.st_mtime_ns:x}-{info.st_size:x}"'
                    matched = any(value.strip().removeprefix("W/") in ("*", tag) for value in validators)
                    if not matched and self.command != "HEAD":
                        body = image.read()
        if not path:
            if preview:
                return self._send(502, "image unavailable", "text/plain; charset=utf-8")
            return self._send(404, "not found", "text/plain; charset=utf-8")
        self.send_response(304 if matched else 200)
        self.send_header("Cache-Control", cache)
        self.send_header("ETag", "W/" + tag)
        if not matched:
            self.send_header("Content-Type", mimetypes.guess_type(path)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(info.st_size))
        self.end_headers()
        if body is not None:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    def serve_audio(self, url, head=False):
        if not re.fullmatch(r"/audio/[a-f0-9]{64}\.mp3", url):
            return self._send(404, "not found", "text/plain")
        with _media_lock:
            path = find_media("audio", url.rsplit("/", 1)[-1])
            stream = open(path, "rb") if path else None
        if stream is None:
            return self._send(404, "not found", "text/plain")
        with stream:
            return self.send_audio(stream, head)

    def send_audio(self, audio, head):
        size = os.fstat(audio.fileno()).st_size
        start, end, code = 0, size - 1, 200
        requested = self.headers.get("Range")
        if requested:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", requested)
            if not match or not any(match.groups()):
                return self._send(416, b"", extra_headers={"Content-Range": f"bytes */{size}"})
            left, right = match.groups()
            if left:
                start, end = int(left), min(int(right), end) if right else end
            else:
                start = max(0, size - int(right))
            if start > end or start >= size:
                return self._send(416, b"", extra_headers={"Content-Range": f"bytes */{size}"})
            code = 206
        self.send_response(code)
        self.send_header("Content-Type", "audio/mpeg")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "private, max-age=31536000, immutable")
        self.send_header("X-Content-Type-Options", "nosniff")
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if not head:
            try:
                audio.seek(start)
                remaining = end - start + 1
                while remaining:
                    chunk = audio.read(min(65536, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    def do_HEAD(self):
        url = urlparse(self.path)
        if url.path.startswith("/covers/") or url.path == "/api/img":
            return self.serve_image(url)
        return self.serve_audio(url.path, head=True)

    def handle_audio_upload(self):
        self.close_connection = True
        load_library()  # 主档案损坏时，资源写入同样停止。
        length = int(self.headers.get("Content-Length") or 0)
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

    # --- 路由
    def do_GET(self):
        u = urlparse(self.path)
        p = u.path
        qs = parse_qs(u.query)
        try:
            if p == "/api/update/health":
                return self.send_json({"version": VERSION, "instance": getattr(self.server, "instance", ""),
                                       "upscale": hasattr(self.server, "upscale")})
            if p == "/api/upscale/catalog":
                catalog, _ = upscale_inventory()
                return self.send_json({"ok": True, **catalog})
            if p == "/api/upscale/status":
                return self.send_json({"ok": True, **self.server.upscale.status()})
            if p == "/api/update/status":
                coordinator = getattr(self.server, "updater", None)
                state = coordinator.status() if coordinator else update_release.update_state(update_release.state_dir(Path(BASE_DIR)))
                return self.send_json({"ok": True, **state})
            if p == "/api/update/check":
                coordinator = getattr(self.server, "updater", None)
                if not coordinator:
                    return self.send_json({"ok": False, "error": "请用启动脚本启动项目后再检查"}, 503)
                try:
                    return self.send_json({"ok": True, **coordinator.check(read_version())})
                except update_release.UpdateError as e:
                    return self.send_json({"ok": False, "error": str(e)}, 503)
            if p in ("/", "/index.html"):
                return self.serve_file(os.path.join(WEB_DIR, "index.html"))
            if p.startswith("/covers/") or p == "/api/img":
                return self.serve_image(u)
            if p.startswith("/audio/"):
                return self.serve_audio(p)
            if p.startswith("/static/"):
                return self.serve_file(os.path.join(WEB_DIR, os.path.basename(p)))
            if p == "/api/bootstrap":
                file_version = read_version() or VERSION_UNKNOWN
                common = {
                    # version 是本次运行加载的版本；versionFile 是磁盘上 VERSION 的当前内容。
                    # 两者不一致说明项目文件已同步但旧进程还在跑，界面会提示重启。
                    "version": VERSION,
                    "versionFile": file_version,
                    "versionStale": file_version != VERSION,
                    "seriesKinds": SERIES_KINDS,
                    "seriesRoles": SERIES_ROLES,
                    "proxyActive": None, "proxySource": None,
                    "categories": [{"key": k, "label": v["label"], "sources": v["sources"],
                                    "statuses": STATUS_LABELS[k]} for k, v in CATEGORIES.items()],
                    "sourceLabels": SOURCE_LABELS,
                }
                try:
                    with _lock:
                        lib = load_library()
                        revision = library_revision()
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
            if p == "/api/export":
                return self.handle_export(bool(qs.get("covers", ["0"])[0] in ("1", "true")))
            if p == "/api/template.csv":
                return self.handle_template()
            if p == "/api/backups":
                with _lock:
                    backups = list_backups(strict=True)
                return self.send_json({"ok": True, "backups": backups})
            if p == "/api/media-cleanup":
                return self.handle_media_cleanup()
            self._send(404, json.dumps({"ok": False, "error": "not found"}), "application/json")
        except LibraryCorrupt as e:
            log_event("http", "GET " + p, "corrupt", f"{e.reason} {e.detail}", logging.ERROR)
            self.send_json({"ok": False, "dataState": "corrupt",
                            "error": f"主档案损坏，已停止写入以保护原文件：{e.reason}"}, 409)
        except Exception as e:
            log_event("http", "GET " + p, "fail", f"{type(e).__name__}: {e}", logging.ERROR, exc=True)
            self.send_json({"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)

    def do_POST(self):
        u = urlparse(self.path)
        p = u.path
        try:
            coordinator = getattr(self.server, "updater", None)
            if coordinator and (coordinator.ready or coordinator.stopping):
                self.close_connection = True
                return self.send_json({"ok": False, "error": "服务正在关闭，请稍后重试"}, 503)
            if p.startswith("/api/upscale/") or p == "/api/update/install":
                origin = f"http://127.0.0.1:{self.server.server_address[1]}"
                if (self.headers.get("Origin") != origin or self.headers.get("Host") != origin[7:] or
                        self.headers.get("Content-Type", "").split(";")[0] != "application/json"):
                    return self.send_json({"ok": False, "error": "请从本机控制台或设置页发起操作"}, 403)
            if p.startswith("/api/upscale/"):
                operation = p.removeprefix("/api/upscale/")
                body = self.read_body()
                if not isinstance(body, dict):
                    raise ValueError("操作参数无效")
                if operation == "cancel":
                    self.server.upscale.stop()
                elif operation in ("install", "detect", "start"):
                    self.server.upscale.start(operation, body)
                else:
                    return self.send_json({"ok": False, "error": "未知高清化操作"}, 404)
                return self.send_json({"ok": True, **self.server.upscale.status()}, 202)
            if p == "/api/update/install":
                if not coordinator:
                    return self.send_json({"ok": False, "error": "更新服务尚未启动"}, 503)
                body = self.read_body()
                try:
                    return self.send_json({"ok": True, "job": coordinator.start(body, read_version())}, 202)
                except update_release.UpdateError as e:
                    return self.send_json({"ok": False, "error": str(e)}, 409)
            if p == "/api/audio":
                return self.handle_audio_upload()
            if p == "/api/import" and self.headers.get_content_type() == "application/zip":
                return self.handle_import_zip(self.headers.get("X-Import-Mode", "merge"))
            if p == "/api/backgrounds/local":
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0 or length > BACKGROUND_IMAGE_LIMIT:
                    return self.send_json({"ok": False, "error": "沉浸图片为空或超过 20 MB"}, 400)
                with _lock:
                    load_library()
                raw = self.rfile.read(length)
                if len(raw) != length:
                    return self.send_json({"ok": False, "error": "图片上传不完整，请重试"}, 400)
                return self.send_json({"ok": True, "image": save_uploaded_immersive_image(raw)})
            body = self.read_body()
            if p == "/api/backgrounds":
                with _lock:
                    load_library()
                return self.send_json({"ok": True, "image": save_immersive_image(body.get("url"))})
            if p == "/api/search":
                return self.handle_search(body)
            if p == "/api/search/all":
                return self.handle_search_all(body)
            if p == "/api/resolve":
                return self.handle_resolve(body)
            if p == "/api/tmdb/preview":
                return self.handle_tmdb_preview(body)
            if p == "/api/tmdb/import":
                return self.handle_tmdb_import(body)
            if p == "/api/youshu/preview":
                return self.handle_youshu_preview(body)
            if p == "/api/link":
                cat = body.get("category")
                draft = parse_link(body.get("url") or "", cat)
                draft["_ready"] = True
                return self.send_json({"ok": True, "draft": draft})
            if p == "/api/web-import":
                return self.handle_web_import(body)
            if p == "/api/works":
                return self.handle_create(body)
            if p == "/api/import-records":
                return self.handle_import_records(body)
            if p == "/api/import":
                return self.handle_import(body)
            if p == "/api/clear-data":
                return self.handle_clear_data(body)
            if p == "/api/settings":
                return self.handle_settings(body)
            if p == "/api/media-cleanup/stage":
                if not isinstance(body, dict) or not re.fullmatch(r"[0-9a-f]{64}", str(body.get("token") or "")):
                    return self.send_json({"ok": False, "error": "请先检查闲置素材"}, 400)
                return self.handle_media_cleanup(body["token"])
            if p == "/api/media-organize":
                if self.headers.get("Content-Type", "").split(";")[0] != "application/json" or body != {"organize": True}:
                    return self.send_json({"ok": False, "error": "请从设置页启动素材整理"}, 400)
                return self.handle_media_organize()
            if p == "/api/backups/restore":
                with _lock:
                    return self.handle_restore(body)
            if p == "/api/backups/preview":
                with _lock:
                    return self.handle_backup_preview(body)
            if p == "/api/recover/new-start":
                with _lock:
                    return self.handle_recover_new_start(body)
            if p == "/api/undo":
                with _lock:
                    return self.handle_undo(body)
            if p == "/api/proxy/check":
                val = resolve_proxy(force=not body.get("useCache"))
                state = "连通" if val else "未探测到可用代理"
                if not val and proxy_state(*proxy_settings())[1] == "direct":
                    state = "直连"
                return self.send_json({"ok": True, "proxy": val, "state": state})
            m = re.fullmatch(r"/api/(works|series)/([^/]+)/(rating|experience)", p)
            if m:
                return self.handle_record_action(*map(unquote, m.groups()), body)
            m = re.match(r"^/api/works/([^/]+)/series$", p)
            if m:
                return self.handle_work_series(m.group(1), body)
            m = re.match(r"^/api/works/([^/]+)/refill$", p)
            if m:
                return self.handle_work_refill(m.group(1), body)
            if p == "/api/series":
                return self.handle_series_create(body)
            m = re.match(r"^/api/series/([^/]+)/members$", p)
            if m:
                return self.handle_series_members(m.group(1), body)
            self._send(404, json.dumps({"ok": False, "error": "not found"}), "application/json")
        except LibraryCorrupt as e:
            log_event("http", "POST " + p, "corrupt", f"{e.reason} {e.detail}", logging.ERROR)
            self.send_json({"ok": False, "dataState": "corrupt",
                            "error": f"主档案损坏，已停止写入以保护原文件：{e.reason}"}, 409)
        except ValueError as e:
            self.send_json({"ok": False, "error": str(e)}, 400)
        except Exception as e:
            log_event("http", "POST " + p, "fail", f"{type(e).__name__}: {e}", logging.ERROR, exc=True)
            self.send_json({"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)

    def do_PATCH(self):
        coordinator = getattr(self.server, "updater", None)
        if coordinator and (coordinator.ready or coordinator.stopping):
            self.close_connection = True
            return self.send_json({"ok": False, "error": "服务正在关闭，请稍后重试"}, 503)
        u = urlparse(self.path)
        body = self.read_body()
        try:
            return self._patch(u, body)
        except LibraryCorrupt as e:
            log_event("http", "PATCH " + u.path, "corrupt", f"{e.reason} {e.detail}", logging.ERROR)
            self.send_json({"ok": False, "dataState": "corrupt",
                            "error": f"主档案损坏，已停止写入以保护原文件：{e.reason}"}, 409)
        except ValueError as e:
            self.send_json({"ok": False, "error": str(e)}, 400)
        except Exception as e:
            log_event("http", "PATCH " + u.path, "fail", f"{type(e).__name__}: {e}", logging.ERROR, exc=True)
            self.send_json({"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)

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
        changes = {k: v for k, v in body.items() if k not in ("id", "createdAt", "ratingRef", "ratingMeta")}
        apply_source_rating(changes, body)
        # 封面下载可能耗时，放在锁外面，避免保存封面时把评分/经历等写入一起堵住
        work = normalize_work({**existing, **changes}, existing=dict(existing))
        with _lock:
            lib = load_library()
            for i, w in enumerate(lib["works"]):
                if w["id"] == wid:
                    # 下载封面期间可能有评分/经历写入，基于最新记录再归一化一次，
                    # 此时封面已是本地路径，不会再发起网络请求。
                    merged = {**w, **changes}
                    if work.get("cover") != existing.get("cover"):
                        merged["cover"] = work["cover"]
                    else:
                        merged["cover"] = w.get("cover") or ""
                    final = normalize_work(merged, existing=dict(w))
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

    def do_DELETE(self):
        coordinator = getattr(self.server, "updater", None)
        if coordinator and (coordinator.ready or coordinator.stopping):
            self.close_connection = True
            return self.send_json({"ok": False, "error": "服务正在关闭，请稍后重试"}, 503)
        u = urlparse(self.path)
        try:
            return self._delete(u)
        except LibraryCorrupt as e:
            log_event("http", "DELETE " + u.path, "corrupt", f"{e.reason} {e.detail}", logging.ERROR)
            self.send_json({"ok": False, "dataState": "corrupt",
                            "error": f"主档案损坏，已停止写入以保护原文件：{e.reason}"}, 409)
        except Exception as e:
            log_event("http", "DELETE " + u.path, "fail", f"{type(e).__name__}: {e}", logging.ERROR, exc=True)
            self.send_json({"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)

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
    def handle_search(self, body):
        category = body.get("category") or "book"
        source = body.get("source") or "douban"
        kw = (body.get("keyword") or "").strip()
        if not kw:
            return self.send_json({"ok": False, "error": "请输入关键词"}, 400)
        fn = {"bangumi": bangumi_search, "douban": douban_search, "weread": weread_search,
              "steam": steam_search, "bilibili": bilibili_search, "cinemeta": cinemeta_search,
              "anilist": anilist_search, "web": web_search, "hongguo": hongguo_search}.get(source)
        if not fn:
            return self.send_json({"ok": False, "error": "未知来源"}, 400)
        try:
            items = fn(kw, category) or []
        except HTTPError as e:
            return self.send_json({"ok": False, "error": f"来源请求失败 HTTP {e.code}，稍后再试"}, 200)
        except URLError as e:
            return self.send_json({"ok": False, "error": f"网络不可达：{e.reason}（Bangumi 需代理，可在设置里检查）"}, 200)
        except Exception as e:
            return self.send_json({"ok": False, "error": f"{type(e).__name__}: {e}"}, 200)
        return self.send_json({"ok": True, "items": items, "source": source})

    def handle_search_all(self, body):
        kw = (body.get("keyword") or "").strip()
        if not kw:
            return self.send_json({"ok": False, "error": "请输入关键词"}, 400)
        cat_filter = body.get("categories")
        cat_keys = list(CATEGORIES)
        if isinstance(cat_filter, list) and cat_filter:
            cat_keys = [cat for cat in CATEGORIES if cat in cat_filter]
        search_fns = {
            "bangumi": bangumi_search, "douban": douban_search, "weread": weread_search,
            "steam": steam_search, "bilibili": bilibili_search, "cinemeta": cinemeta_search,
            "anilist": anilist_search, "web": web_search, "hongguo": hongguo_search,
        }
        tasks = []
        for cat in cat_keys:
            for src in CATEGORIES[cat].get("sources") or []:
                fn = search_fns.get(src)
                if fn:
                    tasks.append((cat, src, fn))

        batch = SearchBatch()
        futures = {_search_workers.submit(batch.run, fn, kw, cat): (cat, src) for cat, src, fn in tasks}
        pending = set(futures)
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
            batch.deadline = 0
            for future in pending:
                future.cancel()

    @staticmethod
    def search_results(kw, futures, pending, final):
        items, errors = [], []
        cat_rank = {k: idx for idx, k in enumerate(CATEGORIES.keys())}
        q_norm = _norm_title(kw)

        timeouts = 0
        for fut, (cat, src) in futures.items():
            if fut in pending and not final:
                continue
            cat_label = CATEGORIES.get(cat, {}).get("label", cat)
            src_label = SOURCE_LABELS.get(src, src)
            try:
                if fut in pending:
                    raise TimeoutError()
                raw_items = fut.result() or []
            except TimeoutError:
                timeouts += 1
                errors.append({"category": cat, "categoryLabel": cat_label, "source": src,
                               "sourceLabel": src_label, "error": "响应超时"})
                continue
            except HTTPError as e:
                errors.append({"category": cat, "categoryLabel": cat_label, "source": src,
                               "sourceLabel": src_label, "error": f"HTTP {e.code}"})
                continue
            except URLError as e:
                hint = "（需检查代理）" if src in ("bangumi", "steam", "anilist") else ""
                errors.append({"category": cat, "categoryLabel": cat_label, "source": src,
                               "sourceLabel": src_label, "error": f"网络不可达{hint}：{e.reason}"})
                continue
            except Exception as e:
                errors.append({"category": cat, "categoryLabel": cat_label, "source": src,
                               "sourceLabel": src_label, "error": f"{type(e).__name__}: {e}"})
                continue

            for it in raw_items[:6]:
                if not isinstance(it, dict) or not (it.get("title") or "").strip():
                    continue
                row = dict(it)
                row["category"] = cat
                row["categoryLabel"] = cat_label
                row["source"] = src
                row["sourceLabel"] = src_label
                items.append(row)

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
            src_list = CATEGORIES.get(it["category"], {}).get("sources") or []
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
              "anilist": anilist_draft, "hongguo": hongguo_draft}.get(source)
        if not fn:
            return self.send_json({"ok": False, "error": "未知来源"}, 400)
        try:
            draft = fn(ref)
        except Exception as e:
            return self.send_json({"ok": False, "error": f"{type(e).__name__}: {e}"}, 200)
        draft["_ready"] = True
        return self.send_json({"ok": True, "draft": draft})

    def handle_tmdb_preview(self, body):
        """只校验并返回预览，不写作品库。"""
        target_id = body.get("targetId")
        if target_id is not None and not isinstance(target_id, (str, int)):
            return self.send_json({"ok": False, "error": "targetId 不合法"}, 400)
        try:
            draft = validate_tmdb_payload(body.get("json"))
            with _lock:
                lib = load_library()
                preview = _tmdb_preview_response(lib, draft, str(target_id) if target_id else None)
            preview["ok"] = True
            return self.send_json(preview)
        except ValueError as e:
            return self.send_json({"ok": False, "error": str(e)}, 400)
        except Exception as e:
            return self.send_json({"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)

    def handle_tmdb_import(self, body):
        """确认后保存：同 TMDB 身份更新已有作品，否则新建；不按标题合并。"""
        target_id = body.get("targetId")
        if target_id is not None and not isinstance(target_id, (str, int)):
            return self.send_json({"ok": False, "error": "targetId 不合法"}, 400)
        try:
            action, work = import_tmdb_work(
                body.get("json"),
                target_id=str(target_id) if target_id else None,
                overrides=body.get("overrides"),
                rating=body.get("rating"),
                first_experience=body.get("firstExperience"),
                mode=body.get("mode") or "merge",
                confirmed_change=body.get("confirmedChange"),
            )
        except ValueError as e:
            return self.send_json({"ok": False, "error": str(e)}, 400)
        except Exception as e:
            return self.send_json({"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)
        return self.send_json({"ok": True, "action": action, "work": work_view(work)})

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
        except Exception as e:
            return self.send_json({"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)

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
            draft = parse_link(raw, category)
        except RuntimeError as e:
            return self.send_json({"ok": False, "error": str(e)}, 400)
        except Exception as e:
            return self.send_json({"ok": False, "error": f"{type(e).__name__}: {e}"}, 500)
        draft["_ready"] = True
        return self.send_json({"ok": True, "kind": "url", "sourceLabel": "链接解析",
                               "draft": draft, "warnings": []})

    def handle_create(self, body):
        draft = body.get("draft") or body
        category = body.get("category") or draft.get("category")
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
    def handle_work_refill(self, wid, body):
        draft = body.get("draft") or {}
        if not isinstance(draft, dict) or not draft:
            return self.send_json({"ok": False, "error": "没有拿到新条目数据"}, 400)
        with _lock:
            lib = load_library()
            for i, w in enumerate(lib["works"]):
                if w["id"] != wid:
                    continue
                merged = merge_work_details(w, draft, overwrite=True)
                if draft.get("infobox"):
                    merged["infobox"] = draft["infobox"]
                lib["works"][i] = normalize_work(merged, existing=dict(w))
                save_library(lib, media_keys=changed_media_keys(lib, w, lib["works"][i]))
                return self.send_json({
                    "ok": True, "work": work_view(lib["works"][i]),
                    "kept": {"rating": lib["works"][i].get("rating"),
                             "experiences": len(lib["works"][i].get("experiences") or []),
                             "userFields": len(lib["works"][i].get("userFields") or [])},
                })
        return self.send_json({"ok": False, "error": "not found"}, 404)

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
        remaining = int(self.headers.get("Content-Length") or 0)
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
            ready = serve_project(httpd, control)
        finally:
            httpd.server_close()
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
    httpd.updater = update_release.Coordinator(httpd, BASE_DIR, VERSION, LIB_VERSION)
    httpd.upscale = UpscaleJobs()
    httpd.instance = os.environ.get("PEA_UPDATE_INSTANCE") or uuid.uuid4().hex
    port = httpd.server_address[1]
    stop_id = uuid.uuid4().hex
    record = control / "service.json"
    request = control / f"stop-{stop_id}"
    update_release.write_json(record, {"project": BASE_DIR, "pid": os.getpid(), "port": port, "version": VERSION,
                                       "instance": httpd.instance, "stop": stop_id})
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
        request.unlink(missing_ok=True)
        record.unlink(missing_ok=True)
    return httpd.updater.ready


if __name__ == "__main__":
    raise SystemExit(main() or 0)



