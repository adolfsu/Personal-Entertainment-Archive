"""本地封面缩略图缓存、全量 ZIP 与按交换目录隔离的增量发布。"""
import hashlib
import io
import json
import re
import stat
import threading
import zipfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import catalog, storage


MAX_BYTES = 500 * 1024
_cache_lock = threading.Lock()
_sync_lock = threading.Lock()


def _json(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _read_index(path):
    try:
        value = json.loads(path.read_bytes())
        return value if isinstance(value, dict) else {}
    except (FileNotFoundError, ValueError, RecursionError):
        return {}


def _write(path, data):
    with storage.atomic_output(path, log_event=lambda *_: None) as output:
        output.write(data)


def _read_cover(cover_dir, value):
    if not isinstance(value, str):
        raise ValueError("没有本地封面")
    url = urlsplit(value.strip())
    match = re.fullmatch(r"/?covers/([^/\\:\x00-\x1f]+)", unquote(url.path))
    if url.scheme or url.netloc or not match or match[1].endswith((".", " ")):
        raise ValueError("没有本地封面")
    name = match[1]
    if callable(cover_dir):
        # 服务器提供带媒体锁的 find_media 读取器，缩放及网络传输都在锁外。
        return cover_dir(name)
    root = Path(cover_dir)
    if getattr(root.lstat(), "st_file_attributes", 0) & 0x400 or root.is_symlink():
        raise ValueError("封面目录不可用")
    for bucket in ("", *catalog.CATEGORIES, "shared", "series"):
        folder = root / bucket
        path = folder / name
        try:
            info = folder.lstat()
            if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                continue
            info = path.lstat()
            if stat.S_ISREG(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400:
                return path.read_bytes()
        except FileNotFoundError:
            continue
    raise FileNotFoundError(name)


def _jpeg(image, quality):
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=quality, optimize=True)
    return output.getvalue()


def _thumbnail(raw):
    try:
        from PIL import Image, ImageOps
    except ImportError:
        raise ValueError("导出封面包需要 Pillow，请先在 PEA 使用的 Python 中安装 Pillow") from None
    try:
        with Image.open(io.BytesIO(raw), formats=("JPEG", "PNG", "GIF", "WEBP")) as source:
            image = ImageOps.exif_transpose(source)
            if "A" in image.getbands() or "transparency" in image.info:
                rgba = image.convert("RGBA")
                image = Image.new("RGB", rgba.size, "white")
                image.paste(rgba, mask=rgba.getchannel("A"))
            else:
                image = image.convert("RGB")
            if image.width > 300:
                height = max(1, round(image.height * 300 / image.width))
                image = image.resize((300, height), Image.Resampling.LANCZOS)
            image.info.clear()
            data = _jpeg(image, 80)
            if len(data) > MAX_BYTES:
                data = _jpeg(image, 55)
    except (OSError, ValueError, SyntaxError, OverflowError, Image.DecompressionBombError):
        return {"reason": "图片损坏或格式不受支持"}, None
    if len(data) > MAX_BYTES:
        return {"reason": "降低质量后仍超过 500 KB"}, None
    return dict(sha256=_digest(data), width=image.width, height=image.height, bytes=len(data)), data


def _cached_thumbnail(raw, previous, cache):
    source_hash = _digest(raw)
    if isinstance(previous, dict) and previous.get("sourceSha256") == source_hash:
        digest = previous.get("sha256")
        if isinstance(previous.get("reason"), str):
            return previous, None
        if (isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest)
                and all(type(previous.get(k)) is int for k in ("width", "height", "bytes"))):
            try:
                data = (cache / (digest + ".jpg")).read_bytes()
                if len(data) == previous["bytes"] and _digest(data) == digest:
                    return previous, data
            except FileNotFoundError:
                pass
    meta, data = _thumbnail(raw)
    if data is not None:
        _write(cache / (meta["sha256"] + ".jpg"), data)
    return dict(meta, sourceSha256=source_hash), data


def _prepare(lib, revision, cover_dir, cache):
    cache.mkdir(parents=True, exist_ok=True)
    index = cache / "thumbnails-v1.json"
    previous = _read_index(index)
    current, images = {}, {}
    items, skipped = [], []
    ids = Counter(work['id'].casefold() for work in lib['works'])
    for work in lib["works"]:
        wid = work["id"]
        if ids[wid.casefold()] > 1:
            skipped.append(dict(workId=wid, reason="作品 ID 对应的文件名重复"))
            continue
        if (not wid.isprintable() or wid.startswith((".", " ")) or re.search(r'[/\\:%#?*"<>|]', wid)
                or len(wid.encode("utf-8")) + len("_000000000000.jpg") > 255):
            skipped.append(dict(workId=wid, reason="作品 ID 无法用作文件名"))
            continue
        try:
            raw = _read_cover(cover_dir, work.get("cover", ""))
        except ValueError:
            skipped.append(dict(workId=wid, reason="没有有效的本地封面"))
            continue
        except OSError:
            skipped.append(dict(workId=wid, reason="封面文件缺失或无法读取"))
            continue
        meta, data = _cached_thumbnail(raw, previous.get(wid), cache)
        current[wid] = meta
        if data is None:
            skipped.append(dict(workId=wid, reason=meta["reason"]))
            continue
        images[wid] = data
        items.append(dict(workId=wid, file=wid + ".jpg", sha256=meta["sha256"],
                          width=meta["width"], height=meta["height"], bytes=meta["bytes"]))
    if current != previous:
        _write(index, _json(current))
    manifest = dict(protocolVersion=1, type="cover_pack_manifest", baseRevision=revision,
                    items=items, skipped=skipped)
    return manifest, images


def export_zip(lib, revision, cover_dir, cache_dir):
    with _cache_lock:
        manifest, images = _prepare(lib, revision, cover_dir, Path(cache_dir))
    manifest["generatedAt"] = datetime.now(timezone.utc).isoformat()
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_STORED) as archive:
        for item in manifest["items"]:
            archive.writestr(item["file"], images[item["workId"]])
        archive.writestr("covers-manifest.json", _json(manifest), compress_type=zipfile.ZIP_DEFLATED)
    return output.getvalue()


def _upload_image(item, data, published, client):
    digest = item["sha256"]
    names = (item["file"], f'{item["workId"]}_{digest[:12]}.jpg')
    for name in names:
        if published.get(name) == digest:
            return name, False
        if name in published:
            continue
        try:
            client.upload("covers/" + name, data)
        except FileExistsError:
            # 更换电脑或丢失缓存后，已有的短文件名仍然不可覆盖。
            continue
        published[name] = digest
        return name, True
    raise ValueError("云端缩略图同名且无法确认内容，请检查封面交换目录")


def sync(lib, revision, cover_dir, cache_dir, client):
    cache = Path(cache_dir)
    with _sync_lock:
        with _cache_lock:
            manifest, images = _prepare(lib, revision, cover_dir, cache)
        destination = _digest(client.destination.encode("utf-8"))
        index = cache / f"published-{destination}.json"
        state = _read_index(index)
        if not isinstance(state.get("files"), dict):
            state = {"files": {}}
        uploaded = 0
        # 逐张记下已确认的文件，半途断网时只重试剩余图片，清单最后提交。
        for item in manifest["items"]:
            item["file"], sent = _upload_image(item, images[item["workId"]], state["files"], client)
            if sent:
                uploaded += 1
                _write(index, _json(state))
        signature = _digest(_json(manifest))
        changed = signature != state.get("signature") or not state.get("manifest")
        if changed:
            now = datetime.now(timezone.utc)
            manifest["generatedAt"] = now.isoformat()
            name = f"covers-manifest_{now:%Y%m%d_%H%M%S_%f}.json"
            client.upload("covers/" + name, _json(manifest))
            state.update(signature=signature, manifest=name)
            _write(index, _json(state))
        return dict(uploaded=uploaded, skipped=len(manifest["skipped"]), count=len(manifest["items"]),
                    manifest=state["manifest"], manifestUploaded=changed)
