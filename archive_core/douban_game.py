"""豆瓣游戏离线粘贴：只读用户核对的公开字段，不猜测站点 URL 或页面结构。"""
import re
from datetime import date


_INFO = ("平台", "游戏类型", "版本", "开发商", "发行商", "发行日期")
_KEYS = {"标题", "原名", "豆瓣游戏ID", "豆瓣评分", "评分人数", "简介", *_INFO}
_ALIASES = {"游戏名称": "标题", "发售日": "发行日期", "发售日期": "发行日期"}
_SCORE_KEY = "豆瓣评分(10分制)"


def _fields(raw):
    if not isinstance(raw, str) or len(raw) > 16000:
        raise ValueError("请粘贴不超过 16000 字的豆瓣游戏公开资料")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]|https?://|<[/!]?[a-zA-Z][^>]*>", raw, re.I):
        raise ValueError("只接受公开字段纯文本，请去掉链接、网页代码和特殊控制字符")
    fields = {}
    for index, line in enumerate(raw.splitlines(), 1):
        if not line.strip():
            continue
        # 仅拆首个冒号；标题、简介中的标点保持原样。
        parts = re.split(r"[:：]", line, maxsplit=1)
        key = re.sub(r"\s+", "", parts[0]).replace("（", "(").replace("）", ")")
        ten_point = key == _SCORE_KEY
        key = "豆瓣评分" if ten_point else _ALIASES.get(key, key)
        if len(parts) != 2 or key not in _KEYS:
            raise ValueError(f"第 {index} 行无法识别，请按模板每行只填一项公开资料")
        if key in fields:
            raise ValueError(f"第 {index} 行的字段重复，请只保留一项")
        value = parts[1].strip()
        if len(value) > (10000 if key == "简介" else 500):
            raise ValueError(f"第 {index} 行内容过长，请精简后重试")
        if key == "豆瓣评分" and value not in ("", "暂无评分", "未评分"):
            if not ten_point and not re.search(r"/\s*10$", value):
                raise ValueError("请核对量纲，豆瓣评分需明确标注十分制，如 8.4/10")
            value = re.sub(r"\s*/\s*10$", "", value)
        fields[key] = value
    if not fields.get("标题"):
        raise ValueError("请按「标题：游戏名称」填写游戏标题")
    return fields


def _year(release):
    # 多地区、平台分列或预计日期只保留原文，不推断统一发售年。
    if re.fullmatch(r"[12][0-9]{3}\s*年?", release):
        return release[:4]
    match = re.fullmatch(r"([12][0-9]{3})[-/.年]([0-9]{1,2})[-/.月]([0-9]{1,2})日?", release)
    if match:
        try:
            date(*map(int, match.groups()))
        except ValueError:
            raise ValueError("发售日不是有效日期，请核对后重试") from None
        return match[1]
    return ""


def _rating(draft, fields):
    score = fields.get("豆瓣评分", "")
    total = fields.get("评分人数", "")
    if total and not re.fullmatch(r"[0-9]{1,15}", total):
        raise ValueError("评分人数请填写非负整数，不明时留空")
    if score in ("", "暂无评分", "未评分"):
        return
    if not re.fullmatch(r"[0-9]{1,2}(?:\.[0-9]{1,2})?", score) or not 0 <= float(score) <= 10:
        raise ValueError("豆瓣评分请按 0 至 10 分填写，最多两位小数")
    if total and int(total) == 0:
        return
    draft["ratingRef"] = float(score)
    draft["ratingMeta"] = {"source": "豆瓣游戏"}
    if total:
        draft["ratingMeta"]["total"] = int(total)


def parse(raw):
    """返回待用户确认的游戏草稿；缺少明确 ID 时只保留资料来源，不生成绑定。"""
    fields = _fields(raw)
    source = {"name": "douban_game", "label": "豆瓣游戏", "type": "game", "via": "import"}
    game_id = fields.get("豆瓣游戏ID")
    if game_id:
        if not re.fullmatch(r"[1-9][0-9]{0,19}", game_id):
            raise ValueError("请只填写已核对的豆瓣游戏 ID（正整数），不确定时留空")
        source["id"] = game_id
    draft = {
        "category": "game", "title": fields["标题"], "source": source,
        "originalTitle": fields.get("原名", ""), "summary": fields.get("简介", ""),
        "year": _year(fields.get("发行日期", "")),
        "infobox": [{"key": key, "value": fields[key]} for key in _INFO if fields.get(key)],
    }
    _rating(draft, fields)
    return draft
