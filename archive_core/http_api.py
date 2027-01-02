"""HTTP 协议、静态资源、媒体响应和路由。业务操作由服务入口的 Handler 实现。"""
import json
import hmac
import logging
import mimetypes
import os
import re
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import update_release
from . import exchange_reports
from .provenance import Conflict
from .storage import LibraryCorrupt


MAX_JSON_BODY = 2 * 1024 * 1024
MAX_OPERATION_BUNDLE_BODY = 2 * 1024 * 1024


class ImageFailure(ValueError):
    """图片下载或校验的可展示错误，不含原始链接或上游异常。"""
    def __init__(self, message, *, allow_resize=False):
        super().__init__(message)
        self.allow_resize = allow_resize


class RequestBodyError(ValueError):
    """请求体格式或传输错误。"""


class RequestBodyTooLarge(RequestBodyError):
    """请求体超过接口上限。"""


_CSRF_INIT_LOCK = threading.Lock()


def _csrf_state(server):
    """为标准库测试服务器和生产服务器惰性创建独立的一次性 token 状态。"""
    lock = getattr(server, "_pea_csrf_lock", None)
    if lock is None:
        # 服务器对象只在启动时初始化一次；全局锁只保护首次属性创建。
        with _CSRF_INIT_LOCK:
            lock = getattr(server, "_pea_csrf_lock", None)
            if lock is None:
                server._pea_csrf_lock = lock = threading.Lock()
                server._pea_csrf_token = secrets.token_urlsafe(32)
    return lock


class ArchiveRequestHandler(BaseHTTPRequestHandler):
    """子类提供服务路径、锁、版本以及各路由的业务处理方法。"""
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
        next_token = getattr(self, "_pea_next_csrf", "")
        if next_token:
            self.send_header("X-PEA-CSRF", next_token)
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if self.command == "HEAD":
            return
        try:
            self.wfile.write(body)
        except Exception:
            return
        if code in (403, 413, 415) and self.close_connection:
            # 来源、大小或类型校验可能在请求体发完前拒绝请求。Windows 直接关闭会丢失响应。
            # 先发出响应和 FIN，再限时丢弃在途数据，不解析或保存被拒绝的内容。
            try:
                self.connection.shutdown(socket.SHUT_WR)
                deadline = time.monotonic() + 0.1
                while time.monotonic() < deadline:
                    self.connection.settimeout(0.02)
                    if not self.connection.recv(65536):
                        break
            except OSError:
                pass

    def send_json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def image_error(self, message, status):
        path = urlparse(self.path).path
        operation = {"/api/img": "预览封面", "/api/covers/local": "上传封面",
                     "/api/backgrounds/local": "上传背景图", "/api/backgrounds": "下载背景图"}[path]
        report = exchange_reports.image_report(message, operation, self.app_version,
                                                local=path.endswith("/local"), cover="backgrounds" not in path)
        self.send_json({"ok": False, "error": message, "report": report}, status)

    def csrf_token(self):
        lock = _csrf_state(self.server)
        with lock:
            return self.server._pea_csrf_token

    def require_local_origin(self, *, content_types=("application/json",), allow_empty=False):
        """所有写请求必须同源；无 Origin 的自动化调用必须使用一次性 token。"""
        expected = f"http://127.0.0.1:{self.server.server_address[1]}"
        origin = self.headers.get("Origin")
        host = self.headers.get("Host")
        if host != expected[7:]:
            self.close_connection = True
            self.send_json({"ok": False, "error": "请从本机控制台或设置页发起操作"}, 403)
            return False
        if origin is not None:
            if origin != expected:
                self.close_connection = True
                self.send_json({"ok": False, "error": "请从本机控制台或设置页发起操作"}, 403)
                return False
        else:
            provided = self.headers.get("X-PEA-CSRF", "")
            lock = _csrf_state(self.server)
            with lock:
                current = getattr(self.server, "_pea_csrf_token", "")
                if not provided or not hmac.compare_digest(provided, current):
                    self.close_connection = True
                    self.send_json({"ok": False, "error": "缺少或失效的本机操作令牌"}, 403)
                    return False
                self.server._pea_csrf_token = secrets.token_urlsafe(32)
                self._pea_next_csrf = self.server._pea_csrf_token
        if not allow_empty:
            actual = self.headers.get_content_type()
            if actual not in content_types:
                self.close_connection = True
                if urlparse(self.path).path in ("/api/backgrounds/local", "/api/covers/local"):
                    self.image_error(exchange_reports.IMAGE_ERRORS["mime"], 415)
                    return False
                self.send_json({"ok": False, "error": "请求内容类型不受支持"}, 415)
                return False
        return True

    def request_length(self, limit, *, allow_empty=False):
        if self.headers.get("Transfer-Encoding"):
            raise RequestBodyError("不支持分块传输请求")
        raw = self.headers.get("Content-Length")
        try:
            n = int(raw or 0)
        except (TypeError, ValueError):
            raise RequestBodyError("Content-Length 无效") from None
        if n < 0:
            raise RequestBodyError("Content-Length 无效")
        if n == 0 and not allow_empty:
            raise RequestBodyError("请求体为空")
        if n > limit:
            self.close_connection = True
            raise RequestBodyTooLarge("请求体超过大小限制")
        return n

    def read_body(self, limit=MAX_JSON_BODY):
        n = self.request_length(limit, allow_empty=True)
        if n <= 0:
            return {}
        raw = self.rfile.read(n)
        if len(raw) != n:
            self.close_connection = True
            raise RequestBodyError("请求体读取不完整")
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise RequestBodyError("请求体不是合法 JSON") from None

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
            try:
                path = self.cache_image(source)
            except ImageFailure as exc:
                return self.image_error(str(exc), 502)
        else:
            name = unquote(url.path.removeprefix("/covers/"))

        # 普通封面和预览按来源网址命名，原址可以换图。只有按内容命名的原图可长期复用。
        immutable = not preview and re.fullmatch(r"background_[a-f0-9]{64}\.(?:png|jpe?g|webp|gif)", name)
        cache = "private, max-age=31536000, immutable" if immutable else "private, no-cache"
        validators = self.headers.get("If-None-Match", "").split(",")
        body = None
        # 读取期间避免素材整理移动文件；发送响应前释放锁，慢连接不会阻塞写入。
        with self.media_lock:
            if not preview:
                path = self.locate_media("covers", name)
            if path:
                with open(path, "rb") as image:
                    info = os.fstat(image.fileno())
                    tag = f'"{info.st_ino:x}-{info.st_mtime_ns:x}-{info.st_size:x}"'
                    matched = any(value.strip().removeprefix("W/") in ("*", tag) for value in validators)
                    if not matched and self.command != "HEAD":
                        body = image.read()
        if not path:
            if preview:
                return self.image_error("预览图片暂时不可用", 502)
            return self._send(404, "not found", "text/plain; charset=utf-8")
        self.send_response(304 if matched else 200)
        self.send_header("X-Content-Type-Options", "nosniff")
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
        with self.media_lock:
            path = self.locate_media("audio", url.rsplit("/", 1)[-1])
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

    def internal_error(self):
        self.log_event("http", self.command + " " + urlparse(self.path).path, "fail", level=logging.ERROR, exc=True)
        self.send_json({"ok": False, "code": "INTERNAL_ERROR", "error": "本地服务暂时失败，请查看日志"}, 500)

    def do_HEAD(self):
        url = urlparse(self.path)
        if url.path.startswith("/covers/") or url.path == "/api/img":
            return self.serve_image(url)
        return self.serve_audio(url.path, head=True)

    # --- 路由
    def do_GET(self):
        u = urlparse(self.path)
        p = u.path
        qs = parse_qs(u.query)
        try:
            if p == "/api/sources/config":
                return self.handle_source_config()
            if p == "/api/sources/health":
                return self.handle_source_health()
            if p == "/api/update/health":
                return self.send_json({"version": self.app_version, "instance": getattr(self.server, "instance", ""),
                                       "archiveReady": getattr(self.server, "archive_ready", True),
                                       "upscale": hasattr(self.server, "upscale")})
            if p == "/api/upscale/catalog":
                return self.handle_upscale_catalog()
            if p == "/api/upscale/status":
                return self.send_json({"ok": True, **self.server.upscale.status()})
            if p == "/api/update/status":
                coordinator = getattr(self.server, "updater", None)
                state = (coordinator.status() if coordinator else
                         update_release.update_state(update_release.state_dir(Path(self.base_dir))))
                return self.send_json({"ok": True, **state})
            if p == "/api/update/check":
                coordinator = getattr(self.server, "updater", None)
                startup = qs.get("startup") == ["1"]
                if not coordinator:
                    if startup:
                        return self.send_json({"ok": True, "status": "skipped"})
                    return self.send_json({"ok": False, "error": "请用启动脚本启动项目后再检查"}, 503)
                try:
                    result = coordinator.check(self.file_version(), startup=startup)
                    return self.send_json({"ok": True, **result})
                except update_release.UpdateError as e:
                    if startup:
                        return self.send_json({"ok": True, "status": "skipped"})
                    return self.send_json({"ok": False, "error": str(e)}, 503)
            if p in ("/", "/index.html"):
                return self.serve_file(os.path.join(self.web_dir, "index.html"))
            if p.startswith("/covers/") or p == "/api/img":
                return self.serve_image(u)
            if p.startswith("/audio/"):
                return self.serve_audio(p)
            if p.startswith("/static/"):
                return self.serve_file(os.path.join(self.web_dir, os.path.basename(p)))
            if p == "/api/bootstrap":
                return self.handle_bootstrap()
            if p == "/api/assistant/mirror":
                return self.handle_mirror()
            if p == "/api/exchange/reports":
                return self.handle_exchange("reports", {})
            if p == "/api/exchange/config":
                return self.handle_exchange("status", {})
            if p == "/api/assistant/covers":
                return self.handle_cover_pack()
            if p == "/api/export":
                return self.handle_export(bool(qs.get("covers", ["0"])[0] in ("1", "true")))
            if p == "/api/template.csv":
                return self.handle_template()
            if p == "/api/backups":
                return self.handle_backups()
            if p == "/api/media-cleanup":
                return self.handle_media_cleanup()
            self._send(404, json.dumps({"ok": False, "error": "not found"}), "application/json")
        except LibraryCorrupt as e:
            self.log_event("http", "GET " + p, "corrupt", f"{e.reason} {e.detail}", logging.ERROR)
            self.send_json({"ok": False, "dataState": "corrupt",
                            "error": f"主档案损坏，已停止写入以保护原文件：{e.reason}"}, 409)
        except Exception:
            self.internal_error()

    def do_POST(self):
        u = urlparse(self.path)
        p = u.path
        try:
            coordinator = getattr(self.server, "updater", None)
            if coordinator and (coordinator.ready or coordinator.stopping):
                self.close_connection = True
                return self.send_json({"ok": False, "error": "服务正在关闭，请稍后重试"}, 503)
            read_only_posts = {
                "/api/search", "/api/search/all", "/api/resolve", "/api/link",
                "/api/tmdb/preview", "/api/youshu/preview", "/api/web-import",
                "/api/sources/preview", "/api/sources/douban-game/preview", "/api/proxy/check",
            }
            content_types = ("application/json",)
            if p == "/api/audio":
                content_types = ("audio/mpeg", "application/octet-stream")
            elif p in ("/api/backgrounds/local", "/api/covers/local"):
                content_types = ("application/octet-stream", "image/png", "image/jpeg", "image/webp", "image/gif")
            elif p == "/api/import" and self.headers.get_content_type() == "application/zip":
                content_types = ("application/zip",)
            if p in read_only_posts:
                if self.headers.get_content_type() not in content_types:
                    self.close_connection = True
                    return self.send_json({"ok": False, "error": "请求内容类型不受支持"}, 415)
            elif not self.require_local_origin(content_types=content_types):
                return
            if p == "/api/sources/health/reset":
                self.read_body()
                return self.handle_source_health(reset=True)
            if p in ("/api/exchange/config", "/api/exchange/test", "/api/exchange/check",
                     "/api/exchange/preview", "/api/exchange/covers", "/api/exchange/resolve",
                     "/api/exchange/file-error"):
                return self.handle_exchange(p.rsplit("/", 1)[1], self.read_body())
            if p in ("/api/sources/tmdb/config", "/api/sources/tmdb/test"):
                return self.handle_source_config(p.rsplit("/", 1)[1], self.read_body())
            if p == "/api/sources/douban-game/preview":
                return self.handle_game_preview(self.read_body())
            if p == "/api/sources/preview":
                return self.handle_source_preview(self.read_body())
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
            if p in ("/api/update/download", "/api/update/install"):
                if not coordinator:
                    return self.send_json({"ok": False, "error": "更新服务尚未启动"}, 503)
                body = self.read_body()
                try:
                    return self.send_json({"ok": True, "job": coordinator.start(body, self.file_version())}, 202)
                except update_release.UpdateError as e:
                    return self.send_json({"ok": False, "error": str(e)}, 409)
            if p == "/api/audio":
                return self.handle_audio_upload()
            if p == "/api/import" and self.headers.get_content_type() == "application/zip":
                return self.handle_import_zip(self.headers.get("X-Import-Mode", "merge"))
            if p == "/api/backgrounds/local":
                return self.handle_local_background()
            if p == "/api/covers/local":
                return self.handle_cover_upload()
            body = self.read_body(MAX_OPERATION_BUNDLE_BODY if p == "/api/assistant/preview" else MAX_JSON_BODY)
            if p == "/api/backgrounds":
                return self.handle_background(body)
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
                return self.handle_link(body)
            if p == "/api/web-import":
                return self.handle_web_import(body)
            if p == "/api/works":
                return self.handle_create(body)
            if p in ("/api/assistant/preview", "/api/assistant/apply", "/api/assistant/cancel"):
                return self.handle_assistant(p.rsplit("/", 1)[1], body)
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
                with self.archive_lock:
                    return self.handle_restore(body)
            if p == "/api/backups/preview":
                with self.archive_lock:
                    return self.handle_backup_preview(body)
            if p == "/api/recover/new-start":
                with self.archive_lock:
                    return self.handle_recover_new_start(body)
            if p == "/api/undo":
                with self.archive_lock:
                    return self.handle_undo(body)
            if p == "/api/proxy/check":
                return self.handle_proxy_check(body)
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
            self.log_event("http", "POST " + p, "corrupt", f"{e.reason} {e.detail}", logging.ERROR)
            self.send_json({"ok": False, "dataState": "corrupt",
                            "error": f"主档案损坏，已停止写入以保护原文件：{e.reason}"}, 409)
        except Conflict as e:
            self.send_json({"ok": False, "error": str(e)}, 409)
        except ImageFailure as e:
            self.image_error(str(e), 400)
        except RequestBodyTooLarge as e:
            if p in ("/api/backgrounds/local", "/api/covers/local"):
                return self.image_error(exchange_reports.IMAGE_ERRORS["limit"], 413)
            self.send_json({"ok": False, "error": str(e)}, 413)
        except RequestBodyError as e:
            self.send_json({"ok": False, "error": str(e)}, 400)
        except ValueError as e:
            self.send_json({"ok": False, "error": str(e)}, 400)
        except Exception:
            self.internal_error()

    def do_PATCH(self):
        coordinator = getattr(self.server, "updater", None)
        if coordinator and (coordinator.ready or coordinator.stopping):
            self.close_connection = True
            return self.send_json({"ok": False, "error": "服务正在关闭，请稍后重试"}, 503)
        u = urlparse(self.path)
        try:
            if not self.require_local_origin(content_types=("application/json",)):
                return
            body = self.read_body()
            return self._patch(u, body)
        except LibraryCorrupt as e:
            self.log_event("http", "PATCH " + u.path, "corrupt", f"{e.reason} {e.detail}", logging.ERROR)
            self.send_json({"ok": False, "dataState": "corrupt",
                            "error": f"主档案损坏，已停止写入以保护原文件：{e.reason}"}, 409)
        except Conflict as e:
            self.send_json({"ok": False, "error": str(e)}, 409)
        except RequestBodyTooLarge as e:
            self.send_json({"ok": False, "error": str(e)}, 413)
        except RequestBodyError as e:
            self.send_json({"ok": False, "error": str(e)}, 400)
        except ValueError as e:
            self.send_json({"ok": False, "error": str(e)}, 400)
        except Exception:
            self.internal_error()

    def do_DELETE(self):
        coordinator = getattr(self.server, "updater", None)
        if coordinator and (coordinator.ready or coordinator.stopping):
            self.close_connection = True
            return self.send_json({"ok": False, "error": "服务正在关闭，请稍后重试"}, 503)
        u = urlparse(self.path)
        try:
            if not self.require_local_origin(content_types=("application/json",)):
                return
            return self._delete(u)
        except LibraryCorrupt as e:
            self.log_event("http", "DELETE " + u.path, "corrupt", f"{e.reason} {e.detail}", logging.ERROR)
            self.send_json({"ok": False, "dataState": "corrupt",
                            "error": f"主档案损坏，已停止写入以保护原文件：{e.reason}"}, 409)
        except Exception:
            self.internal_error()
