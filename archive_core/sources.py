"""在线资料源的搜索、结果排序、链接解析及草稿转换。网络和代理操作由入口传入。"""
import difflib
import html as _html
import json
import os
import re
import time
import unicodedata
from datetime import datetime, timedelta
from urllib.parse import parse_qs, quote, unquote, urlparse

from .catalog import parse_date_loose
from .source_health import note


def _search_rows(rows, *, channel=None):
    """明确的 [] 才是合法空结果，缺键或错误结构不能清零连续失败。"""
    if rows is None:
        note("unknown", channel=channel)
        return []
    if not isinstance(rows, list):
        note("failed", "parse_changed", channel=channel)
        return []
    valid = [row for row in rows if isinstance(row, dict)]
    if len(valid) != len(rows):
        note("partial" if valid else "failed", "parse_changed", channel=channel)
    elif channel:
        note("ok" if valid else "empty", channel=channel)
    return valid


def _restricted(error):
    # 权限、限流等明确拒绝不适合通过其它连接重复请求。
    return getattr(error, "code", None) in (401, 403, 429)


# ---------------------------------------------------------------- 源：Bangumi
CREATOR_KEYS = [
    ("导演", ["导演", "监督"]), ("编剧", ["编剧", "脚本", "系列构成"]),
    ("作者", ["作者", "原作", "原著"]), ("制作", ["製作", "制作", "出品", "出品方", "动画制作"]),
    ("发行", ["发行", "发行商", "出版商"]), ("开发商", ["开发", "开发商"]),
    ("出版社", ["出版社"]), ("主演", ["主演"]), ("音乐", ["音乐"]),
]


def _creators_from_infobox(infobox, *, to_text):
    out = []
    for role, keys in CREATOR_KEYS:
        for item in infobox:
            if item.get("key") in keys and item.get("value"):
                out.append({"role": role, "name": to_text(item["value"])})
                break
    return out


def _infobox_pairs(infobox, *, to_text):
    pairs = []
    for item in infobox or []:
        k = item.get("key")
        v = item.get("value")
        if not k or v in (None, "", []):
            continue
        pairs.append({"key": str(k), "value": to_text(v)})
    return pairs


_BANGUMI_CHANNELS = {1: "book", 2: "anime", 4: "game", 6: "movie"}


def _bangumi_fetch_type(keyword, t, *, ua_bgm, resolve_proxy, search_json):
    """查 Bangumi 某一 type 的搜索结果；请求失败时直接抛出，由调用方决定降级。"""
    url = ("https://api.bgm.tv/search/subject/" + quote(keyword) +
           f"?type={t}&responseGroup=large&max_results=30")
    j = search_json(url, headers={"User-Agent": ua_bgm}, proxy=resolve_proxy(), timeout=8)
    channel = _BANGUMI_CHANNELS.get(t)
    if isinstance(j, dict) and "list" not in j and j.get("results") == 0:
        return _search_rows([], channel=channel)
    return _search_rows(j.get("list") if isinstance(j, dict) else j, channel=channel)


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


def _source_category(item, channel, requested):
    """只采用类型字段，不用作品标题、简介或关键词猜媒介。渠道不是细类证据。"""
    labels = set()
    for field in ("type", "subtype", "category", "genre", "genres", "platform"):
        value = item.get(field)
        for tag in value if isinstance(value, list) else [value]:
            if isinstance(tag, str):
                labels.add(tag.strip().lower())
    animation = bool(labels & {"anime", "animation", "动画", "动漫", "动画电影", "动画剧集"})
    comic = bool(labels & {"manga", "comic", "comics", "漫画"})
    if channel == "movie":
        if comic or labels & {"book", "图书", "celebrity", "person", "人物"}:
            return None, ""
        if animation:
            return "anime", "动画"
        if labels & {"真人", "真人剧", "真人电影", "live_action", "live-action"}:
            return (None, "") if requested == "anime" else ("movie", "")
        return "movie", "影视候选，动画类型未确认" if requested == "anime" else ""
    if channel == "book":
        if animation or labels & {"movie", "tv", "电影", "电视剧", "author", "人物"}:
            return None, ""
        if comic:
            return "manga", "漫画"
        if requested == "manga" and labels & {"小说", "轻小说", "novel", "light novel"}:
            return None, ""
        return "book", "图书候选，漫画类型未确认" if requested == "manga" else ""
    return channel, ""


def bangumi_search(keyword, category, *, categories, _bangumi_fetch_type, image_proxy_url):
    bt = categories.get(category, {}).get("bangumi_type", 1)
    # 影视剧同时查 type=6（三次元）和 type=2（动画），其余分类保持单 type 行为
    types = [6, 2] if category == "movie" else [bt]
    allowed_types = {str(code): _BANGUMI_CHANNELS.get(code, category) for code in types}
    out, seen = [], set()
    ok_count, errors = 0, []
    for t in types:
        try:
            items = _bangumi_fetch_type(keyword, t)
            ok_count += 1
        except Exception as e:
            note("failed", e, channel=_BANGUMI_CHANNELS.get(t))
            errors.append(e)
            if _restricted(e):
                break
            continue
        for it in items:
            if not isinstance(it, dict):
                continue
            # 影视单源仍允许动画，其他入口拒绝与查询类别明确冲突的条目。
            subject_type = str(it.get("type") or t)
            if subject_type not in allowed_types:
                continue
            channel = allowed_types[subject_type]
            target, hint = _source_category(it, channel, category) if channel == "book" else (channel, "")
            sid = it.get("id")
            if not target or sid is None or str(sid) in seen:
                continue
            seen.add(str(sid))
            imgs = it.get("images") or {}
            pic = imgs.get("common") or imgs.get("medium") or imgs.get("small") or imgs.get("large")
            out.append({
                "title": it.get("name_cn") or it.get("name") or "",
                "subtitle": it.get("name") if (it.get("name_cn") and it.get("name") != it.get("name_cn")) else "",
                "year": (it.get("air_date") or "")[:4],
                "cover": image_proxy_url(pic),
                "aggregateCategory": target,
                "meta": " · ".join(str(v) for v in (hint, it.get("name"), it.get("air_date")) if v),
                "ref": {"source": "bangumi", "id": sid, "url": f"https://bgm.tv/subject/{sid}"},
            })
    # 一组失败、另一组成立（哪怕为空）时照常返回；两组都失败才抛错，交给现有错误处理
    if ok_count == 0 and errors:
        raise errors[0]
    if category == "movie":
        out = _bangumi_rank(out, keyword)
    return out[:50]


def bangumi_draft(ref, *, ua_bgm, _creators_from_infobox, _infobox_pairs, http_json, image_proxy_url,
        resolve_proxy, strip_html):
    sid = ref.get("id")
    detail = http_json(f"https://api.bgm.tv/v0/subjects/{sid}", headers={"User-Agent": ua_bgm},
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


def _cinemeta_get_json(url, timeout=12, *, http_json, resolve_proxy):
    """优先走当前代理，代理失败时再直连；两者都失败才抛错。"""
    proxy = resolve_proxy()
    try:
        return http_json(url, proxy=proxy, timeout=timeout)
    except Exception as exc:
        if proxy and not _restricted(exc):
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


def _cinemeta_search_type(kind, keyword, timeout=12, *, _cinemeta_get_json):
    url = (f"{CINEMETA_BASE}/catalog/{kind}/top/search="
           + quote(keyword, safe="") + ".json")
    j = _cinemeta_get_json(url, timeout=timeout)
    return _search_rows(j.get("metas") if isinstance(j, dict) else j, channel=kind)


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


def cinemeta_search(keyword, category, *, _cinemeta_search_type, image_proxy_url):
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
            note("failed", e, channel=kind)
            errors.append(e)
            if _restricted(e):
                break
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


def _cinemeta_poster(tt, timeout=8, *, _download_image, _image_size):
    """下载并校验 Cinemeta 海报；original 失败时回退 large。返回实际尺寸。"""
    for label in ("original", "large"):
        url = f"{CINEMETA_IMAGE_BASE}/poster/{label}/{tt}/img"
        for proxy in (False, True):
            try:
                body = _download_image(url, referer=f"{CINEMETA_BASE}/", timeout=timeout, want_proxy=proxy)
            except ValueError:
                body = None
            if body:
                break
        if not body:
            continue
        size = _image_size(body)
        if size:
            return {"url": url, "width": size[0], "height": size[1], "quality": label}
    return None


def cinemeta_draft(ref, *, _cinemeta_get_json, _cinemeta_poster, image_proxy_url, strip_html, to_text):
    tt = str(ref.get("id") or ref.get("imdb_id") or "").strip()
    if not CINEMETA_ID_RE.fullmatch(tt):
        raise ValueError("无效的 IMDb ID")
    kind = ref.get("kind") or ref.get("type") or "movie"
    if kind not in ("movie", "series"):
        kind = "movie"
    try:
        j = _cinemeta_get_json(f"{CINEMETA_BASE}/meta/{kind}/{tt}.json")
    except Exception as exc:
        if kind != "movie" or _restricted(exc):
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


def _douban_large_poster(pic, timeout=8, *, _image_size, http_get):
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


def douban_search(keyword, category, *, search_json):
    kind = "book" if category in ("book", "novel", "manga") else "movie"
    base = "https://book.douban.com" if kind == "book" else "https://movie.douban.com"
    url = base + "/j/subject_suggest?q=" + quote(keyword)
    raw = search_json(url, headers={"Referer": base + "/"})
    out = []
    rows = _search_rows(raw)[:50]
    if rows and not any(isinstance(it.get("title"), str) and it["title"].strip() for it in rows):
        note("unknown")
        return []
    for it in rows:
        title = it.get("title")
        target, hint = _source_category(it, kind, category)
        if not isinstance(title, str) or not title.strip() or not target:
            continue
        out.append({
            "title": title,
            "aggregateCategory": target,
            "subtitle": it.get("sub_title") or "",
            "year": it.get("year") or "",
            "cover": it.get("pic") or it.get("img"),
            "meta": " · ".join(str(v) for v in (hint, it.get("author_name"), it.get("year")) if v),
            "ref": {"source": "douban", "kind": kind, "url": it.get("url"), "id": str(it.get("id") or ""),
                    "title": title, "year": it.get("year") or "", "subtitle": it.get("sub_title") or "",
                    "cover": it.get("pic") or it.get("img") or ""},
        })
    return out


def douban_draft(ref, *, _douban_large_poster, http_get, strip_html):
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
            if not (detail_infobox or summary or rating is not None or votes is not None):
                note("unknown")
        except Exception as exc:
            note("partial", exc)
    title = ref.get("title") or ""
    pic = ref.get("cover") or ""
    is_book = ref.get("kind") == "book"
    large = None
    if pic and not is_book:
        # 电影海报只把 s_ratio_poster 换成 l_ratio_poster，验证不过就保留原图。
        large = _douban_large_poster(pic)
        if "s_ratio_poster" in pic:
            note("ok" if large else "partial", operation="image")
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


def _verify_weread_cover(url, timeout=8, *, _image_size, http_get):
    """下载并确认返回的确是图片，且宽度达到 WEREAD_COVER_MIN_WIDTH。"""
    try:
        status, body, _, _ = http_get(
            url, headers={"Referer": "https://weread.qq.com/", "Accept": "image/*"}, timeout=timeout)
        if status != 200 or not body or len(body) < 2000:
            note("partial", operation="image")
            return None
        size = _image_size(body)
        if not size or size[0] < WEREAD_COVER_MIN_WIDTH:
            note("partial", operation="image")
            return None
        note("ok", operation="image")
        return {"url": url, "width": size[0], "height": size[1]}
    except Exception as exc:
        note("partial", exc, operation="image")
        return None


def _weread_large_cover(deep_link, small_cover="", timeout=8, *, _verify_weread_cover, _weread_cover_key,
        http_get):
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
        try:
            status, body, _, _ = http_get(link, headers={"Referer": "https://weread.qq.com/"}, timeout=timeout)
        except Exception as exc:
            note("partial", exc, operation="image")
            return None
        if status != 200 or not body:
            note("partial", operation="image")
            return None
        html = body.decode("utf-8", "ignore")
        html = html.replace("\\/", "/").replace("\\u002F", "/").replace("\\u002f", "/")
        found = []
        for m in re.finditer(r"https?://[^\"'<>\\\s)]+?/t8_[^\"'<>\\\s)]+?\.(?:jpg|jpeg|png|webp)", html, re.I):
            cand = _html.unescape(m.group(0))
            if cand not in found:
                found.append(cand)
        if not found:
            note("partial", operation="image")
            return None
        key = _weread_cover_key(small_cover).lower()
        if key:
            for cand in found:
                base = os.path.basename(urlparse(cand).path).lower()
                if base.startswith("t8_" + key):
                    return _verify_weread_cover(cand, timeout=timeout)
            # 有 s_ 基准名但对不上 t8_，宁可退回缩略图，也不拿别的图冒充封面。
            note("partial", operation="image")
            return None
        if len(found) == 1:
            return _verify_weread_cover(found[0], timeout=timeout)
        note("partial", operation="image")
    except Exception:
        return None
    return None


def _valid_isbn(value):
    """只认校验位正确的 ISBN-10、ISBN-13，不用平台内部编号替代。"""
    text = re.sub(r"[\s-]", "", str(value or "")).upper()
    if re.fullmatch(r"97[89][0-9]{10}", text):
        return sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(text)) % 10 == 0
    if re.fullmatch(r"[0-9]{9}[0-9X]", text) and len(set(text)) > 1:
        return sum((10 - i) * (10 if d == "X" else int(d)) for i, d in enumerate(text)) % 11 == 0
    return False


def _weread_evidence(info):
    """仅采信明确资料，标题、bookId、是否完结都不能推断出版形态。"""
    evidence = set()
    publisher = info.get("publisher")
    if isinstance(publisher, str):
        name = re.sub(r"\s+", "", publisher).lower()
        if (name not in {"未知", "暂无", "无", "不详", "未知出版社", "出版社不详", "暂缺", "未提供",
                         "null", "unknown", "none", "n/a", "na", "undefined"} and any(c.isalpha() for c in name)):
            evidence.add("publisher")
    if any(_valid_isbn(info.get(key)) for key in ("isbn", "ISBN", "isbn13", "isbn10")):
        evidence.add("isbn")
    for key in ("category", "categoryName", "categories"):
        raw = info.get(key)
        for item in raw if isinstance(raw, list) else [raw]:
            if isinstance(item, dict):
                item = item.get("name") or item.get("categoryName")
            if isinstance(item, str) and set(re.split(r"[\s/·>|,，、:：-]+", item)) & {
                    "网文", "网络小说", "网络文学", "网络原创小说", "男生网文", "女生网文"}:
                evidence.add("novel")
    return evidence


def weread_search(keyword, category, *, search_json):
    url = "https://weread.qq.com/web/search/global?keyword=" + quote(keyword)
    j = search_json(url, headers={"Referer": "https://weread.qq.com/"})
    out, by_id = [], {}
    for b in _search_rows(j.get("books"))[:12]:
        info = b.get("bookInfo")
        if not isinstance(info, dict) or not isinstance(info.get("title"), str) or not info["title"].strip():
            note("unknown")
            continue
        # 批内共用同一原始响应，不修改 bookInfo。仅相同 ID 的记录合并证据。
        book_id = str(info.get("bookId") or "").strip()
        evidence = _weread_evidence(info)
        if book_id and book_id in by_id:
            by_id[book_id].update(evidence)
            continue
        if book_id:
            by_id[book_id] = evidence
        out.append((info, evidence))

    results = []
    for info, evidence in out:
        reason = "publisher" if "publisher" in evidence else "isbn" if "isbn" in evidence else "unknown"
        if "novel" in evidence:
            reason = "novel" if reason == "unknown" else "conflict"
        hint = {"unknown": "分类待确认", "conflict": "分类依据冲突"}.get(reason)
        cover = info.get("cover") or ""
        placeholder = (not cover) or ("logo_url" in cover) or ("assets/" in cover)
        results.append({
            # 未知或冲突只借 book 通道去重；手选分类不由建议改写。
            "aggregateCategory": "novel" if reason == "novel" else "book",
            "categoryEvidence": reason,
            "categoryNeedsChoice": bool(hint),
            "title": clean_weread_title(info.get("title") or ""),
            "subtitle": "",
            "year": "",
            "cover": "" if placeholder else cover,
            "meta": " · ".join([x for x in [hint, info.get("author"), f"推荐值 {round((info.get('newRating') or 0)/100,1)}"
                                            if info.get("newRating") else ""] if x]),
            "ref": {"source": "weread", "book": info},
            "coverMissing": placeholder,
        })
    return results


def clean_weread_title(t):
    t = re.sub(r"（[^）]*）$", "", t or "").strip()
    t = re.sub(r"\([^)]*\)$", "", t).strip()
    return t


def weread_draft(ref, *, _weread_large_cover, strip_html):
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
def _steam_get_json(url, timeout=8, *, http_json, resolve_proxy):
    """优先走当前代理（若已配置/探测到），代理失败再直连；两者都失败才抛错。"""
    proxy = resolve_proxy()
    try:
        return http_json(url, proxy=proxy, timeout=timeout)
    except Exception as exc:
        if proxy and not _restricted(exc):
            return http_json(url, proxy=None, timeout=timeout)
        raise


def steam_search(keyword, category, *, _steam_get_json):
    url = ("https://store.steampowered.com/api/storesearch/?term=" + quote(keyword) + "&l=schinese&cc=CN")
    j = _steam_get_json(url, timeout=6)
    out = []
    for it in _search_rows(j.get("items"))[:10]:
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


def steam_draft(ref, *, _steam_get_json, strip_html):
    appid = ref.get("id")
    data = {}
    try:
        j = _steam_get_json(f"https://store.steampowered.com/api/appdetails?appids={appid}&l=schinese&cc=CN", timeout=15)
        data = (j.get(str(appid)) or {}).get("data") or {}
        if not data:
            note("unknown")
    except Exception as exc:
        note("partial", exc)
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
def _bilibili_year(value):
    """时间戳按北京时间换年。保留明确的文本日期，忽略占位值和不明确的短数字串。"""
    text = str(value or "").strip()
    # 先识别紧凑日期，以免错误的闰日等被解释为 1970 年附近的时间戳。
    if re.fullmatch(r"(?:18|19|20)[0-9]{6}|2100[0-9]{4}", text):
        text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
    epoch = datetime(1970, 1, 1, 8)
    # 1969 / 1972 年附近的短时间戳只接收明确的整数。
    seconds = r"-?[1-9][0-9]{7,9}" if type(value) is int else r"-?[1-9][0-9]{8,9}"
    millis = r"-?[1-9][0-9]{10,12}" if type(value) is int else r"-?[1-9][0-9]{11,12}"
    if re.fullmatch(seconds, text):
        year = str((epoch + timedelta(seconds=int(text))).year)
    elif re.fullmatch(millis, text):
        year = str((epoch + timedelta(milliseconds=int(text))).year)
    else:
        # Python 3.9 / 3.10 的 fromisoformat 只接受数值时区。
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        year = parse_date_loose(text)[:4]
    return year if "1800" <= year <= "2100" else ""


def bilibili_search(keyword, category, *, http_json, strip_html):
    st = "media_ft" if category == "movie" else "media_bangumi"
    url = ("https://api.bilibili.com/x/web-interface/search/type?search_type=" + st +
           "&keyword=" + quote(keyword) + "&page=1")
    j = http_json(url, headers={"Referer": "https://www.bilibili.com/"})
    res = _search_rows((j.get("data") or {}).get("result"))
    out = []
    for it in res[:10]:
        out.append({
            "title": strip_html(it.get("title") or ""),
            "subtitle": "",
            "year": _bilibili_year(it.get("pubtime")),
            "cover": (it.get("cover") or "").replace("http://", "https://"),
            "meta": (it.get("styles") or "") if isinstance(it.get("styles"), str) else "",
            "ref": {"source": "bilibili", "id": it.get("season_id") or it.get("aid"),
                    "url": it.get("url") or ""},
        })
    return out


def bilibili_draft(ref, *, http_json, strip_html):
    md = {}
    if ref.get("id"):
        try:
            url = f"https://api.bilibili.com/pgc/view/web/season?season_id={ref['id']}"
            j = http_json(url, headers={"Referer": "https://www.bilibili.com/"})
            md = (j.get("result") or {})
            if not md:
                note("unknown")
        except Exception as exc:
            note("partial", exc)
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
        "year": _bilibili_year((md.get("publish") or {}).get("pub_time")),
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
def _anilist_post_json(payload, timeout=8, *, http_json, resolve_proxy):
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    proxy = resolve_proxy()
    try:
        return http_json("https://graphql.anilist.co", headers=headers, proxy=proxy, data=payload, method="POST", timeout=timeout)
    except Exception as exc:
        if proxy and not _restricted(exc):
            return http_json("https://graphql.anilist.co", headers=headers, proxy=None, data=payload, method="POST", timeout=timeout)
        raise


def anilist_search(keyword, category, *, _anilist_post_json):
    q = 'query($s:String){Page(perPage:8){media(search:$s,type:ANIME){id title{romaji native} startDate{year} coverImage{large} averageScore}}}'
    payload = json.dumps({"query": q, "variables": {"s": keyword}}).encode("utf-8")
    try:
        j = _anilist_post_json(payload, timeout=6)
    except Exception as exc:
        note("failed", exc)
        return []
    media = _search_rows(((j.get("data") or {}).get("Page") or {}).get("media"))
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


def anilist_draft(ref, *, _anilist_post_json, strip_html):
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


def parse_qidian(book_id, *, http_get, strip_html):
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


def _pick_fanqie_cover(txt, title, *, _download_image, _image_size):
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


def parse_fanqie(book_id, *, _pick_fanqie_cover, http_get, strip_html):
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


def parse_ciweimao(book_id, *, http_get, strip_html):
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


def parse_douban_link(url, *, douban_draft, http_get, strip_html):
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


def parse_bangumi_link(url, *, bangumi_draft):
    m = re.search(r"/subject/(\d+)", url)
    if not m:
        raise RuntimeError("不是有效的 Bangumi 条目链接")
    return bangumi_draft({"id": m.group(1)})


def parse_steam_link(url, *, steam_draft):
    m = re.search(r"/app/(\d+)", url)
    if not m:
        raise RuntimeError("不是有效的 Steam 链接")
    return steam_draft({"id": m.group(1)})


def parse_link(url, category=None, *, parse_bangumi_link, parse_ciweimao, parse_douban_link, parse_fanqie,
        parse_hongguo_link, parse_qidian, parse_steam_link):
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
def bing_ids(keyword, site, pattern, *, http_get):
    q = keyword + " site:" + site
    url = "https://cn.bing.com/search?q=" + quote(q)
    try:
        status, body, final, _ = http_get(url)
    except Exception as exc:
        note("failed", exc, source="bing")
        note("failed", exc)
        if _restricted(exc):
            raise
        return []
    txt = body.decode("utf-8", "ignore")
    ids = list(dict.fromkeys(re.findall(pattern, txt)))
    note("ok" if ids else "unknown", source="bing")
    return ids[:3]


def web_search(keyword, category, *, bing_ids, parse_fanqie, parse_qidian):
    """先用必应定位起点/番茄官方页，再直接解析成成品草稿。"""
    drafts = []
    for provider, site, pattern, parser in [
        ("qidian", "qidian.com", r"qidian\.com/book/(\d{6,})", parse_qidian),
        ("fanqie", "fanqienovel.com", r"fanqienovel\.com/page/(\d{8,})", parse_fanqie),
    ]:
        try:
            ids = bing_ids(keyword, site, pattern)
        except Exception as exc:
            if not _restricted(exc) or not drafts:
                raise
            note("partial", exc)
            return drafts
        for bid in ids:
            try:
                d = parser(bid)
                if d.get("title"):
                    d["_ready"] = True
                    drafts.append({
                        "title": d["title"], "subtitle": d.get("originalTitle") or "",
                        "year": d.get("year") or "", "cover": d.get("coverUrl"),
                        "meta": "来自 " + d["source"]["label"] + " 官方页", "draft": d,
                    })
                    note("ok", source=provider, operation="detail")
                else:
                    note("unknown", source=provider, operation="detail")
            except Exception as exc:
                note("failed", exc, source=provider, operation="detail")
                note("partial" if drafts else "failed", exc)
                if _restricted(exc):
                    break
    note("ok" if drafts else "unknown")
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


def hongguo_search(keyword, category=None, *, http_json):
    url = "https://hongguoduanju.com/api/search/result?aid=8662&query=" + quote(keyword)
    j = http_json(url, headers=HG_HEADERS, timeout=20)
    out = []
    for it in _search_rows(j.get("searchList")):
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


def hongguo_draft(ref, *, hongguo_search):
    ref = ref or {}
    sid = str(ref.get("id") or "")
    title = (ref.get("title") or "").strip()
    if not title:
        raise RuntimeError("红果条目缺少标题，请用剧名重新搜索")
    for it in hongguo_search(title):
        if not sid or str((it.get("ref") or {}).get("id")) == sid:
            return it["draft"]
    raise RuntimeError("红果没找到这部剧")


def parse_hongguo_link(url, *, hongguo_search):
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
