"""档案版本、内存结构校验及旧字段补齐。导入时不访问档案。"""

from . import provenance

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


def check_field_sources(item, *, strict=False):
    """旧库缺省正常。可选标注损坏不阻断阅读；导入则必须在任何写入前拒绝。"""
    if "provenance" in item:
        try:
            provenance.validate(item["provenance"])
        except ValueError:
            if strict:
                raise
            return False
    return True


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
        check_field_sources(item)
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
