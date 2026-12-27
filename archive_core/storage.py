"""主档案存储与原子提交。由调用方持锁并提供路径、快照及素材操作。"""
import json
import logging
import os
import tempfile
from contextlib import contextmanager, nullcontext


class LibraryCorrupt(Exception):
    """主档案存在但读不出来/结构不对：拒绝一切写操作，绝不自动覆盖。"""

    def __init__(self, reason, detail=""):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


@contextmanager
def atomic_output(path, *, log_event):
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


def atomic_write_bytes(path, data, *, atomic_output):
    with atomic_output(path) as output:
        output.write(data)


def file_revision(path):
    info = os.stat(path)
    return f"{info.st_ino}:{info.st_mtime_ns}:{info.st_size}"


def library_revision(*, path, file_revision):
    return file_revision(path)


def read_library_file(path, *, check_library):
    """只读解析及结构检查。原始内容用于回读核对和素材引用扫描。"""
    with open(path, "r", encoding="utf-8") as f:
        lib = json.load(f)
    check_library(lib)
    return lib


def load_library(*, path, default_library, fill_library_defaults, log_event, read_library_file,
        write_library):
    """只有首次运行允许创建空档案。已存在的文件读取失败时保留原件。"""
    try:
        return fill_library_defaults(read_library_file(path))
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


def library_health(*, path, corrupt_library_info, read_library_file):
    """备份预览和损坏恢复使用的只读体检结果：normal / corrupt / missing。"""
    try:
        lib = read_library_file(path)
        return {"state": "normal", "works": len(lib["works"]), "series": len(lib.get("series", []))}
    except FileNotFoundError:
        return {"state": "missing"}
    except Exception as e:
        return corrupt_library_info(e)


def corrupt_library_info(error, *, path, datetime):
    try:
        info = os.stat(path)
        size = info.st_size
        mtime = datetime.fromtimestamp(info.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
    except (OSError, OverflowError, ValueError):
        size, mtime = 0, ""
    return {"state": "corrupt", "reason": str(error), "size": size, "mtime": mtime,
            "error_detail": f"{type(error).__name__}: {error}"}


def library_bytes(lib):
    # 主档案按字段换行，使用标准库的快速编码路径。导出文件单独保留层级缩进。
    return json.dumps(lib, ensure_ascii=False, separators=(",\n", ": ")).encode("utf-8")


def write_library(lib, *, media_keys=None, path, atomic_write_bytes, ensure_dirs, organize_saved_media):
    ensure_dirs()
    atomic_write_bytes(path, library_bytes(lib))
    organize_saved_media(lib, media_keys)


def save_library(lib, snapshot=True, *, media_keys=None, staged_media=None, ensure_daily_backup,
        ensure_dirs, library_revision, log_event, pending_snapshot, write_library):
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
