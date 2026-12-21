"""作品、系列、评分与经历。负责数据转换和关系索引，媒体保存与提交由入口提供。"""
import csv
import hashlib
import io
import json
import re
from datetime import datetime

from . import provenance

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
                 "youshu": "优书网", "douban_game": "豆瓣游戏", "qidian": "起点",
                 "fanqie": "番茄", "ciweimao": "刺猬猫"}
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


def record_rating(item, score, reason, *, now_iso):
    previous = item.get("rating")
    if previous is not None and abs(previous - score) < 1e-9:
        return False
    if not isinstance(reason, str):
        raise ValueError("评分理由必须是文本")
    item["rating"] = score
    item["ratingHistory"].append({"at": now_iso(), "score": score, "prev": previous, "reason": reason.strip()})
    return True


def make_experience(date, status, content, *, series=False, images=None, new_id, now_iso):
    if content is None:
        content = ""
    if not isinstance(content, str):
        raise ValueError("经历内容必须是文本")
    record = {"id": new_id("se_" if series else "e_"), "createdAt": now_iso(),
              "date": date, "status": status, "content": content.strip()}
    if images:
        record["imageUrls"] = images
    return record


def add_experience(item, body, *, series, experience_image_urls, make_experience):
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
            if data.get("type") in ("mirror_snapshot", "operation_bundle", "operation_result"):
                raise ValueError("助手交换文件不能作为旧记录导入")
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


def merge_record_group(work, group, *, make_experience, record_rating):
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


def import_records(lib, groups, *, merge_record_group, normalize_work, now_iso, save_library):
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


def normalize_series_links(links, valid_ids=None, *, check_series_links):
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


def normalize_details(item, payload, *, apply_bgm, apply_immersive_background, fill_item_defaults,
        now_iso, save_cover):
    """作品与系列共有的可编辑资料。未提交的字段沿用已有值，空列表可明确清空。"""
    for key in ("originalTitle", "summary"):
        item[key] = (payload.get(key, item.get(key)) or "").strip()
    item["tags"] = [t for t in (payload.get("tags", item.get("tags")) or []) if t]
    creators = payload.get("creators", item.get("creators")) or []
    item["creators"] = [c for c in creators if c and c.get("name")]
    old_origin = provenance.cover_origin(item)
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
    previous_cover = item.get("cover")
    origin = None
    if cover and not str(cover).startswith(("covers/", "/covers/")):
        local = save_cover(cover, referer=payload.get("coverReferer"), proxy=bool(payload.get("coverProxy")))
        if local:
            origin = cover
        cover = local or previous_cover
    item["cover"] = cover or ""
    if origin or (previous_cover and cover != previous_cover):
        provenance.record_cover(item, origin)
    elif previous_cover and old_origin:
        provenance.record_cover(item, old_origin)
    item["createdAt"] = item.get("createdAt") or now_iso()
    item["updatedAt"] = now_iso()
    fill_item_defaults(item)
    return item


def normalize_work(payload, existing=None, *, new_id, normalize_details, normalize_series_links):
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
    normalized = normalize_details(work, payload)
    return provenance.record_edit(existing, normalized, payload)


def normalize_series(payload, existing=None, *, new_id, normalize_details):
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
    protected = provenance.locked_fields(existing) if (draft.get("source") or {}).get("name") == "tmdb" else set()
    for field in ("title", "originalTitle", "year", "summary", "aliases", "tags", "creators"):
        if field in protected:
            continue
        value = draft.get(field)
        current = existing.get(field)
        if isinstance(current, str):
            current = current.strip()
        if value and (overwrite or not current):
            payload[field] = value
    if draft.get("source") and (overwrite or (existing.get("source") or {}).get("name") in (None, "", "manual")):
        payload["source"] = draft["source"]
    if "ratingRef" not in protected and (overwrite or existing.get("ratingRef") in (None, "")):
        apply_source_rating(payload, draft)
    cover = draft.get("coverUrl") or draft.get("cover")
    if "cover" not in protected and cover and (overwrite or not existing.get("cover")):
        payload["cover"] = cover
        payload["coverReferer"] = draft.get("coverReferer")
        payload["coverProxy"] = draft.get("coverProxy", False)
    return payload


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


def work_view(work, *, experience_records):
    v = dict(work)
    if "provenance" in work:
        metadata, warning = provenance.display(work)
        if metadata is None:
            v.pop("provenance")
        else:
            v["provenance"] = metadata
        if warning:
            v["provenanceWarning"] = warning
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
def update_member_order(series, *, added=(), removed=(), now_iso):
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


def related_series(lib, before, after, *, update_member_order):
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


def series_views(lib, series, *, series_view):
    index = series_member_index(lib, (item["id"] for item in series))
    return [series_view(item, lib, index[item["id"]]) for item in series]


def series_view(s, lib, linked_members=None, *, experience_records):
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
