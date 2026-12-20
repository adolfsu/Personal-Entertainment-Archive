"""写前快照、每日备份、恢复撤销及 ZIP 导入导出。路径和可替换操作由服务入口传入。"""
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import tempfile
import zipfile
import zlib
from contextlib import contextmanager, nullcontext
from datetime import timedelta
from pathlib import Path

from .schema import check_field_sources

# ---------------------------------------------------------------- 快照命名与保留
def snapshot_time(name, *, datetime):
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


def snapshot_names(folder, pattern, *, snapshot_time):
    with os.scandir(folder) as entries:
        return [entry.name for entry in entries
                if pattern.fullmatch(entry.name) and entry.is_file(follow_symlinks=False)
                and snapshot_time(entry.name) is not None]


def all_write_snapshots(*, backup_dir, write_snapshot, snapshot_names):
    return sorted(snapshot_names(backup_dir, write_snapshot))


def undo_boundary(*, undo_boundary):
    try:
        return set(Path(undo_boundary).read_text(encoding="utf-8").splitlines())
    except FileNotFoundError:
        return set()


def snapshot_path(folder, prefix, *, backup_dir, write_snapshot, datetime, snapshot_names, snapshot_time,
        undo_boundary):
    """调用方持有档案锁。让写前快照的文件名顺序与提交顺序一致，兼容旧秒级文件名。"""
    stamp = datetime.now()
    pattern = "%Y%m%d_%H%M%S_%f"
    excluded = set()
    if folder == backup_dir:
        excluded = undo_boundary()
        latest = max(snapshot_names(folder, write_snapshot), default="")
        if latest:
            stamp = max(stamp, snapshot_time(latest) + timedelta(microseconds=1))
    while True:
        name = f"{prefix}_{stamp.strftime(pattern)}.json"
        path = os.path.join(folder, name)
        if name not in excluded and not os.path.lexists(path):
            return path
        stamp += timedelta(microseconds=1)


def copy_snapshot(folder, prefix, operation, *, lib_path, atomic_write_bytes, ensure_dirs, log_event,
        snapshot_path):
    # 包括损坏主档案的安全快照，必须逐字节保留原件。
    try:
        ensure_dirs()
        path = snapshot_path(folder, prefix)
        atomic_write_bytes(path, Path(lib_path).read_bytes())
        log_event("backup", operation, "ok", os.path.basename(path))
        return path
    except Exception as e:
        log_event("backup", operation, "fail", f"{type(e).__name__}: {e}", logging.ERROR)
        return None


def snapshot_library(keep, *, defer_cleanup=False, backup_dir, cleanup_write_snapshots, copy_snapshot):
    path = copy_snapshot(backup_dir, "library", "snapshot")
    if path and not defer_cleanup:
        cleanup_write_snapshots(keep)
    return path


def snapshot_before_restore(tag="恢复", *, pre_restore_dir, copy_snapshot):
    """恢复和撤销的安全快照独立保留。"""
    return copy_snapshot(pre_restore_dir, f"{tag}前", "pre-restore")


def trim_snapshots(folder, names, keep):
    limit = max(1, int(keep))
    for name in names[:-limit]:
        os.remove(os.path.join(folder, name))


def cleanup_write_snapshots(keep, *, backup_dir, all_write_snapshots, log_event):
    try:
        trim_snapshots(backup_dir, all_write_snapshots(), keep or 30)
    except (OSError, TypeError, ValueError, OverflowError) as e:
        log_event("backup", "cleanup-write", "fail", str(e), logging.WARNING)


@contextmanager
def pending_snapshot(lib, previous, *, cleanup_write_snapshots, library_revision, log_event,
        snapshot_library):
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


# ---------------------------------------------------------------- 自动备份（每日 15 天）
def daily_backup_path(day=None, *, daily_backup_dir, datetime):
    name = (day or datetime.now().strftime("%Y-%m-%d"))
    return os.path.join(daily_backup_dir, f"library_{name}.json")


def cleanup_daily(keep, *, current=None, daily_backup_dir, daily_snapshot, log_event, snapshot_names):
    """时钟回拨时，刚成功写入的当日备份也要留在保留范围内。"""
    try:
        names = snapshot_names(daily_backup_dir, daily_snapshot)
        names.sort(key=lambda name: (name == current, name))
        trim_snapshots(daily_backup_dir, names, keep)
    except Exception as e:
        log_event("backup", "cleanup", "fail", f"{type(e).__name__}: {e}", logging.WARNING)


def ensure_daily_backup(force=False, *, lib_path, atomic_write_bytes, check_library, cleanup_daily,
        daily_backup_path, ensure_dirs, log_event):
    """今天还没有自动备份就补一份；失败时返回 None，并且不触发任何清理。"""
    try:
        if not os.path.exists(lib_path):
            return None
        ensure_dirs()
        dst = daily_backup_path()
        if os.path.exists(dst) and not force:
            return dst
        raw = Path(lib_path).read_bytes()
        check_library(json.loads(raw.decode("utf-8")))
        atomic_write_bytes(dst, raw)
        log_event("backup", "daily", "ok", os.path.basename(dst))
        cleanup_daily(current=os.path.basename(dst))
        return dst
    except Exception as e:
        log_event("backup", "daily", "fail", f"{type(e).__name__}: {e}", logging.WARNING)
        return None


def reset_undo_history(*, undo_boundary, all_write_snapshots, atomic_write_bytes):
    # 快照仍按原有规则保留，可手动恢复。按文件名记录边界，兼容系统时钟回拨。
    names = all_write_snapshots()
    if names:
        atomic_write_bytes(undo_boundary, "\n".join(names).encode("utf-8"))


def write_snapshots(*, all_write_snapshots, undo_boundary):
    """只返回上次成功恢复或新建空档案之后可连续撤销的快照。"""
    try:
        names = all_write_snapshots()
        excluded = undo_boundary()
        return [name for name in names if name not in excluded]
    except (OSError, UnicodeError):
        return []


def managed_snapshots(*, backup_dir, daily_backup_dir, daily_snapshot, pre_restore_dir, safety_snapshot,
        undo_used_dir, write_snapshot, media_directory, media_file_info, snapshot_names):
    """只处理应用生成的四类快照，保留手工文件和素材整理包。"""
    for folder, pattern in ((backup_dir, write_snapshot), (daily_backup_dir, daily_snapshot),
                            (pre_restore_dir, safety_snapshot), (undo_used_dir, write_snapshot)):
        if media_directory(folder):
            for name in snapshot_names(folder, pattern):
                path = os.path.join(folder, name)
                if media_file_info(path):
                    yield path


def list_backups(limit=60, *, strict=False, backup_kinds, datetime):
    """只读三类目录和文件属性。首页允许部分目录暂时不可读，手动刷新时报告失败。"""
    items = []
    for kind, (folder, label) in backup_kinds.items():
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


def resolve_backup(kind, name, *, backup_kinds):
    """把 (类型, 文件名) 还原成磁盘路径；只允许三类目录里的 .json，挡住路径穿越。"""
    folder, _ = backup_kinds.get(kind or "write", backup_kinds["write"])
    base = os.path.basename(str(name or ""))
    if not base or not base.endswith(".json"):
        return None
    path = os.path.join(folder, base)
    if not os.path.isfile(path):
        return None
    return path


def check_backup_item(item, *, apply_bgm, apply_immersive_background, check_score, check_series_links):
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


def validate_backup(data, *, merge=False, allow_duplicate_works=False, check_backup_item, check_item_id,
        check_settings, library_version, new_id, positive_integer):
    if not isinstance(data, dict) or not isinstance(data.get("works"), list):
        raise ValueError("备份文件缺少 works 列表")
    if data.get("type") in ("mirror_snapshot", "operation_bundle", "operation_result"):
        raise ValueError("助手交换文件不是档案备份，不能恢复")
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
                if key == "works":
                    check_field_sources(item, strict=True)
            except ValueError as e:
                raise ValueError(f"{label}：{e}") from e
    # Python 的 JSON 解析器允许 NaN 和 Infinity，浏览器读取档案时会拒绝它们。
    json.dumps(data, allow_nan=False)


def load_backup_payload(path, *, fill_library_defaults, validate_backup):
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


def restore_revisions(path, *, file_revision, library_revision):
    try:
        main = library_revision()
    except FileNotFoundError:
        main = None
    return {"library": main, "backup": file_revision(path)}


def verify_saved_library(expected, *, lib_path, read_library_file):
    if read_library_file(lib_path) != expected:
        raise ValueError("写入后回读的档案与预期内容不一致")


def restore_library(lib, *, undo_snapshot=None, lib_path, undo_used_dir, atomic_write_bytes, log_event,
        organize_saved_media, reset_undo_history, snapshot_before_restore, snapshot_path,
        verify_saved_library, write_library):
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
            target = os.path.join(undo_used_dir, os.path.basename(undo_snapshot))
            if os.path.lexists(target):
                target = snapshot_path(undo_used_dir, "library")
            os.replace(undo_snapshot, target)
        else:
            reset_undo_history()
    except Exception as e:
        try:
            atomic_write_bytes(lib_path, Path(safety).read_bytes())
        except OSError as rollback_error:
            log_event("backup", tag, "rollback-fail", str(rollback_error), logging.CRITICAL)
            raise OSError(f"{tag}失败，回滚也失败，请手动使用安全快照 {os.path.basename(safety)}") from rollback_error
        raise OSError(f"{tag}失败，已回滚到{tag}前状态：{e}") from e
    organize_saved_media(lib, None)
    return os.path.basename(safety)


def recover_new_start(*, data_dir, lib_path, datetime, default_library, log_event, reset_undo_history,
        uuid, verify_saved_library, write_library):
    """调用方已确认主档案损坏并持有档案锁。另存原件后再重建。"""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    corrupt_copy = os.path.join(data_dir, f"library.corrupt-{stamp}.json")
    if os.path.lexists(corrupt_copy):
        corrupt_copy = os.path.join(data_dir, f"library.corrupt-{stamp}-{uuid.uuid4().hex}.json")
    try:
        os.replace(lib_path, corrupt_copy)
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
            os.replace(corrupt_copy, lib_path)
        except OSError as rollback_error:
            log_event("storage", "recover", "rollback-fail", str(rollback_error), logging.CRITICAL)
            raise OSError(f"新建和还原均失败，原件保存在 {corrupt_copy}") from rollback_error
        raise OSError(f"新建空档案失败，已还原：{e}") from e
    log_event("storage", "recover", "ok", f"损坏文件已保留为 {os.path.basename(corrupt_copy)}")
    return os.path.basename(corrupt_copy)


# ---------------------------------------------------------------- 备份导出与导入
def write_backup_zip(output, lib, *, all_files=False, snapshots=(), base_dir, managed_media, media_roots,
        add_audio_to_zip, add_images_to_zip, iter_media):
    archived_media = {}
    with zipfile.ZipFile(output, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("library.json", json.dumps(lib, ensure_ascii=False, indent=1),
                         compress_type=zipfile.ZIP_DEFLATED)
        if all_files:
            # 清空时只移走实际写入 ZIP 的素材。同名文件按程序读取时的目录顺序取第一份。
            for kind in media_roots:
                paths = {}
                for _, name, path, _ in iter_media(kind):
                    if kind == "audio" and not re.fullmatch(managed_media[kind], name):
                        continue
                    paths.setdefault(name, path)
                for name, path in sorted(paths.items()):
                    archive.write(path, kind + "/" + name)
                archived_media[kind] = list(paths.values())
        else:
            add_images_to_zip(archive, lib)
            add_audio_to_zip(archive, lib)
        for path in snapshots:
            archive.write(path, os.path.relpath(path, base_dir), compress_type=zipfile.ZIP_DEFLATED)
    return archived_media


def import_zip(source, mode, *, _lock, import_library):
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


def merge_backup(lib, data, mode, *, fill_library_defaults):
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
def import_media(archive, counts, *, _media_lock, backup_media, log_event, restore_media_entry):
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


def import_library(data, mode, archive=None, *, import_media, load_library, merge_backup, save_library,
        validate_backup):
    """调用方持有档案锁。校验、合并完成后才开始写入。"""
    if mode not in ("merge", "replace"):
        raise ValueError("导入方式不正确")
    validate_backup(data, merge=mode == "merge")
    lib = merge_backup(load_library(), data, mode)
    counts = {"covers": 0, "audio": 0}
    staged_media = import_media(archive, counts) if archive is not None else None
    save_library(lib, staged_media=staged_media)
    return {"ok": True, "count": len(lib["works"]), **counts}


def backup_media(archive, *, audio_limit):
    for info in archive.infolist():
        *folders, name = info.filename.replace("\\", "/").split("/")
        if not name:
            continue
        if "audio" in folders:
            if not re.fullmatch(r"[a-f0-9]{64}\.mp3", name) or info.file_size > audio_limit:
                raise ValueError("备份音频文件名或大小不合法")
            yield "audio", name, info
        elif "covers" in folders and info.file_size:
            yield "covers", name, info


def restore_media_entry(archive, info, kind, name, *, media_roots, zip_chunk_size, atomic_output,
        find_media, is_mp3_stream, media_filename):
    """已有同名素材也读到结尾，确保压缩包的 CRC 和音频校验仍生效。"""
    if not media_filename(name):
        raise ValueError("素材文件名不合法")
    existing = find_media(kind, name)
    path = os.path.join(media_roots[kind], name)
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
            while chunk := source.read(zip_chunk_size):
                if digest is not None:
                    digest.update(chunk)
                if output is not None:
                    output.write(chunk)
            if digest is not None and digest.hexdigest() + ".mp3" != name:
                raise ValueError("备份音频校验失败")
    return None if existing else path


def clear_data(*, base_dir, data_dir, sibling_backup_dir, undo_boundary, atomic_output, datetime,
        default_library, ensure_dirs, load_library, log_event, managed_snapshots, media_file_info,
        write_backup_zip, write_library):
    """调用方按顺序持有档案锁和素材锁。完整备份成功后再暂存待清空的文件。"""
    lib = load_library()
    ensure_dirs()
    os.makedirs(sibling_backup_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    name = f"清空前全量备份_{stamp}.zip"
    path = os.path.join(sibling_backup_dir, name)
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
    if media_file_info(undo_boundary):
        files.append(undo_boundary)
    for kind, media in archived_media.items():
        files.extend(media)
        cleared[kind] = len(media)
    # 先在同一磁盘暂存。若任何文件被占用或主档案提交失败，原路退回已移动的文件。
    staging = tempfile.mkdtemp(prefix=".clear-", dir=data_dir)
    moved = []
    try:
        for source in files:
            staged = os.path.join(staging, os.path.relpath(source, base_dir))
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
