"""Build first-install and update packages, and install program-only updates."""

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from contextlib import suppress
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


GITHUB = "https://github.com/adolfsu/Personal-Entertainment-Archive"
CNB = "https://cnb.cool/adolfsu/Personal-Entertainment-Archive"
METADATA = "pea-update.json"
PACKAGE = "pea-update.zip"
FULL_PACKAGE_PREFIX = "pea-full"
FULL_MARKER = "pea-full.json"
FORMAT = 1
MAX_JSON = 32 * 1024
MAX_PACKAGE = 32 * 1024 * 1024
MAX_CONTENT = 64 * 1024 * 1024
REQUIRED = ("server.py", "update_release.py", "VERSION", "web")
DOCS = ("启动.bat", "README.md", "使用说明.md", "CHANGELOG.md", "发布说明.md")
DESKTOP = ("desktop.ps1", "启动命令行.bat")
DESKTOP_BINARY = "娱乐档案.exe"
DESKTOP_ICON = "desktop.ico"
# v1.21.0 先发布更新器，后续版本再随包提供独立的后端模块目录。
MODULE_DIR = "archive_core"
MODULE_FILE = re.compile(rf"{MODULE_DIR}/[a-z_][a-z0-9_]*[.]py")
MANAGED = REQUIRED + DOCS + DESKTOP + (MODULE_DIR,)
WEB_FILE = re.compile(r"web/(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_.-]+\.(?:js|css|html|json|svg|png|webp|jpg|ico|woff2)")
GITHUB_HOSTS = frozenset({"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"})
CNB_HOSTS = frozenset({"cnb.cool", "asset.cnb.cool", "api.cnb.cool"})
# 两个仓库的 Release 路径规则不同：GitHub 是 /releases，CNB 是 /-/releases。
# 发布源按顺序尝试：GitHub 为主，连不上或没有正式版时回退到 CNB 镜像。
SOURCES = (("GitHub", f"{GITHUB}/releases", GITHUB_HOSTS), ("CNB", f"{CNB}/-/releases", CNB_HOSTS))
DOWNLOAD_HOSTS = GITHUB_HOSTS


class UpdateError(Exception):
    pass


def version_key(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}", value):
        raise UpdateError("版本号格式不正确")
    return tuple(int(part) for part in value.split("."))


def validate_release(value):
    if not isinstance(value, dict) or type(value.get("format")) is not int or value["format"] != FORMAT:
        raise UpdateError("无法识别发布清单")
    version_key(value.get("version"))
    if value.get("packageType", "update") != "update":
        raise UpdateError("发布清单不是自动更新包")
    urls = download_urls(value["version"])
    for field, url in urls.items():
        if field in value and value[field] != url:
            raise UpdateError("发布清单中的更新包地址与官方仓库或版本不一致")
    if (type(value.get("archiveSchema")) is not int or
            type(value.get("bytes")) is not int or not 0 < value["bytes"] <= MAX_PACKAGE or
            not isinstance(value.get("sha256"), str) or not re.fullmatch(r"[a-f0-9]{64}", value["sha256"]) or
            not isinstance(value.get("notes", ""), str)):
        raise UpdateError("发布清单缺少有效的档案格式、大小或校验值")
    release = {key: value.get(key, "") for key in ("format", "version", "archiveSchema", "bytes", "sha256", "notes")}
    release.update(packageType="update", **urls)
    return release


def is_safe_download(url, hosts=GITHUB_HOSTS):
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.netloc.lower() in hosts


class ReleaseRedirect(HTTPRedirectHandler):
    def __init__(self, hosts=GITHUB_HOSTS):
        super().__init__()
        self.hosts = hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not is_safe_download(newurl, self.hosts):
            raise UpdateError("下载地址跳转到未授权的网站")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_release(url, hosts=GITHUB_HOSTS):
    if not is_safe_download(url, hosts):
        raise UpdateError("下载地址不属于官方仓库")
    timeout = 3 if url.endswith("/" + METADATA) else 12
    request = Request(url, headers={"User-Agent": "PEA-Updater"})
    return build_opener(ReleaseRedirect(hosts)).open(request, timeout=timeout)


def download_urls(version):
    suffix = f"/download/v{version}/{PACKAGE}"
    return {"downloadUrl": f"{GITHUB}/releases{suffix}",
            "mirrorDownloadUrl": f"{CNB}/-/releases{suffix}"}


def release_source(release):
    """取到镜像清单时直接从镜像下载。"""
    name = release.get("source")
    for source_name, base, hosts in SOURCES:
        if source_name == name:
            return base, hosts
    return SOURCES[0][1:]


def fetch_release():
    """读取发布清单：GitHub 优先，连不上或没有正式版时回退到 CNB 镜像。"""
    problems = []
    for name, base, hosts in SOURCES:
        try:
            with open_release(f"{base}/latest/download/{METADATA}", hosts) as response:
                raw = response.read(MAX_JSON + 1)
        except HTTPError as exc:
            if exc.code == 404:
                problems.append(f"{name} 暂无正式版")
            else:
                problems.append(f"{name} 返回 HTTP {exc.code}")
            continue
        except (OSError, HTTPException, UpdateError):
            problems.append(f"无法连接 {name}")
            continue
        try:
            if len(raw) > MAX_JSON:
                raise ValueError("oversized")
            release = validate_release(json.loads(raw))
        except (ValueError, UnicodeError):
            problems.append(f"{name} 上的发布清单无法读取")
            continue
        release["notes"] = release["notes"][:3000]
        release["source"] = name
        return release
    if all(text.endswith("暂无正式版") for text in problems):
        return None
    raise UpdateError("；".join(problems) + "，暂时无法检查更新")


def eligibility(release, current, schema):
    requested = version_key(release["version"])
    installed = version_key(current)
    if requested <= installed:
        return "current"
    if requested[0] != installed[0] or release["archiveSchema"] != schema:
        return "incompatible"
    return "available"


def allowed_file(name):
    if name in ("server.py", "update_release.py", "VERSION", *DOCS, *DESKTOP):
        return True
    if not WEB_FILE.fullmatch(name) and not MODULE_FILE.fullmatch(name):
        return False
    return all(not part.startswith(".") and part.split(".")[0].lower() not in
               {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
               for part in name.split("/"))


def read_json(path):
    return json.loads(path.read_bytes())


def write_json(path, value):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def linked(path):
    info = path.lstat()
    return path.is_symlink() or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def digest_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def unpack_package(package, target, release):
    verify_package(package, release, target=target)


def verify_package(package, release, *, target=None):
    """下载时只校验清单和包内容。仅解包调用方提供写入目录。"""
    if package.stat().st_size != release["bytes"] or digest_file(package) != release["sha256"]:
        raise UpdateError("更新包大小或 SHA-256 不匹配")
    with zipfile.ZipFile(package) as bundle:
        entries = bundle.infolist()
        if len(entries) > 512 or sum(info.file_size for info in entries) > MAX_CONTENT:
            raise UpdateError("更新包解压大小或文件数量超出限制")
        seen = set()
        for info in entries:
            name = info.filename
            kind = stat.S_IFMT(info.external_attr >> 16)
            if (kind not in (0, stat.S_IFREG) or info.is_dir() or name.casefold() in seen or
                    (name != METADATA and not allowed_file(name))):
                raise UpdateError("更新包含有不允许的文件或重复路径")
            seen.add(name.casefold())
        if not {"server.py", "update_release.py", "version", "web/index.html", METADATA} <= seen:
            raise UpdateError("更新包缺少必要的程序文件")
        modules = [name for name in seen if MODULE_FILE.fullmatch(name)]
        if modules and f"{MODULE_DIR}/__init__.py" not in modules:
            raise UpdateError("更新包缺少后端模块入口")
        if bundle.getinfo(METADATA).file_size > MAX_JSON:
            raise UpdateError("包内发布清单太大")
        detail = json.loads(bundle.read(METADATA))
        if detail != {key: release[key] for key in ("format", "version", "archiveSchema")}:
            raise UpdateError("更新包标注的版本或档案格式与发布清单不一致")
        if target is None:
            return
        for info in entries:
            if info.filename == METADATA:
                continue
            dest = target / info.filename
            dest.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(info) as source, dest.open("xb") as output:
                shutil.copyfileobj(source, output)
    if (target / "VERSION").read_text(encoding="utf-8-sig").strip() != release["version"]:
        raise UpdateError("更新包里的 VERSION 与发布版本不一致")
    for name in ("server.py", "update_release.py", *sorted(modules)):
        compile((target / name).read_bytes(), name, "exec")


def download_package(release, path):
    # 镜像只替换传输地址，版本、大小和 SHA-256 始终来自用户确认的同一份清单。
    sources = [release]
    if release.get("source") != "CNB":
        sources.append(dict(release, source="CNB"))
    with path.open("xb") as output:
        for source in sources:
            base, hosts = release_source(source)
            field = "mirrorDownloadUrl" if source.get("source") == "CNB" else "downloadUrl"
            url = source.get(field) or f"{base}/download/v{release['version']}/{PACKAGE}"
            try:
                with open_release(url, hosts) as response:
                    while chunk := response.read(65536):
                        if output.tell() + len(chunk) > release["bytes"]:
                            raise UpdateError("更新包大小或 SHA-256 不匹配")
                        output.write(chunk)
                    if getattr(response, "length", None):
                        raise HTTPException("下载连接提前关闭")
                return
            except (OSError, HTTPException):
                output.seek(0)
                output.truncate()
    raise UpdateError("无法从官方发布源下载更新包，请检查网络后重试")


def state_dir(base):
    directory = base / ".pea-updates"
    if directory.is_symlink() or (directory.exists() and linked(directory)):
        raise UpdateError("更新工作目录不能是链接")
    return directory


def update_state(directory):
    try:
        state = read_json(directory / "state.json")
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def state_record(job, phase, message, **details):
    return {"job": job, "phase": phase, "message": message, "updatedAt": int(time.time()), **details}


def set_state(directory, job, phase, message, **details):
    path = directory / "state.json"
    output = tempfile.NamedTemporaryFile(mode="w", dir=directory, prefix="state.", suffix=".tmp",
                                         encoding="utf-8", delete=False)
    tmp = Path(output.name)
    try:
        with output:
            json.dump(state_record(job, phase, message, **details), output, ensure_ascii=False, indent=2)
            output.write("\n")
        # Windows 上其他进程短暂读取状态时可能阻止替换。只重试这一步，始终保留完整的旧状态。
        for delay in (0.02, 0.05, 0.1, 0.2):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                time.sleep(delay)
        os.replace(tmp, path)
    except Exception:
        with suppress(OSError):
            tmp.unlink()
        raise


def restart_in_progress(base):
    state = update_state(state_dir(base))
    return (state.get("phase") == "restarting" and
            isinstance(state.get("updatedAt"), int) and
            0 <= time.time() - state["updatedAt"] < 210 and
            state.get("job") != os.environ.get("PEA_UPDATE_INSTANCE"))


def launch_options():
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}


def failure_details(current, job, version, stage, message, *, restored=False):
    advice = "请重新检查更新并下载。若仍然失败，请将报告交给维护者。"
    report = dict(time=time.strftime("%Y-%m-%d %H:%M:%S"), version=current,
                  batch=job, receipt="已回退" if restored else "未应用", category="程序更新", title="娱乐档案",
                  record="v" + version, operation=stage, reason=message,
                  owner="本地 PEA", suggestion=advice)
    return {"targetVersion": version, "report": report}


class Coordinator:
    def __init__(self, server, base, version, schema):
        self.server = server
        self.base = Path(base)
        self.version = version
        self.schema = schema
        self.lock = threading.Lock()
        self.startup_checked = False
        self.ready = None  # 仅供安装器停服交接，下载就绪不影响档案读写。
        self.stopping = False
        self.worker = None
        self.unsaved_failure = None

    def _download_state(self, root):
        state = update_state(root)
        if state.get("phase") != "ready":
            return state
        # 进程重开或附件被外部移除后，不能只凭旧状态禁止用户重新下载。
        job = state.get("job")
        if not isinstance(job, str) or not re.fullmatch(r"[a-f0-9]{16}", job):
            return {}
        work = root / job
        try:
            if linked(work) or linked(work / METADATA) or linked(work / PACKAGE):
                raise UpdateError("更新工作目录不能是链接")
            release = validate_release(read_json(work / METADATA))
            if eligibility(release, self.version, self.schema) != "available":
                return {}
            if release["version"] != state.get("targetVersion") or release["sha256"] != state.get("sha256"):
                raise UpdateError("更新清单已变化")
            verify_package(work / PACKAGE, release)
        except (OSError, ValueError, UpdateError, zipfile.BadZipFile) as exc:
            # 重新校验时同样丢弃损坏的附件，只处理本次任务的两个固定文件。
            if not isinstance(exc, OSError) or isinstance(exc, FileNotFoundError):
                with suppress(OSError):
                    if not linked(work):
                        (work / PACKAGE).unlink(missing_ok=True)
                        (work / METADATA).unlink(missing_ok=True)
                        work.rmdir()
            message = "更新包缺失或校验失败，请重新检查更新"
            version = state.get("targetVersion")
            try:
                version_key(version)
            except UpdateError:
                version = "未知"
            details = failure_details(self.version, job, version, "复核更新包", message)
            self._publish(root, job, "failed", message, **details)
            return state_record(job, "failed", message, **details)
        return state

    def status(self):
        with self.lock:
            state = self._download_state(state_dir(self.base))
            failed = self.unsaved_failure
            # 仅补偿本进程未能写回的失败，不能遮住后续任务或安装器写入的结果。
            if failed and (not state or (state.get("job") == failed["job"] and
                                         state.get("phase") in ("downloading", "restarting"))):
                return dict(failed)
            # 下载只能由本服务的线程执行。重启阶段则由独立安装器继续更新状态。
            if state.get("phase") == "downloading" and not (self.worker and self.worker.is_alive()):
                return {**state, "phase": "failed", "message": "上次更新未完成，请重新检查更新"}
            return state

    def _publish(self, root, job, phase, message, **details):
        # 调用方持有 self.lock，与本服务的状态轮询互斥。
        try:
            if phase == "downloading":
                root.mkdir(exist_ok=True)
            set_state(root, job, phase, message, **details)
        except OSError as exc:
            if phase != "failed":
                raise UpdateError("无法写入更新状态，未替换程序文件，请稍后重试") from exc
            self.unsaved_failure = state_record(job, phase, message, **details)
        else:
            self.unsaved_failure = None

    def prepare_restart(self):
        """仅在启动锁内接收已就绪的包。安装器启动的子服务不重复接收。"""
        if os.environ.get("PEA_UPDATE_INSTANCE"):
            return None
        root = state_dir(self.base)
        state = self._download_state(root)
        if state.get("phase") != "ready":
            return None
        job = state["job"]
        work = root / job
        version = state["targetVersion"]
        try:
            release = validate_release(read_json(work / METADATA))
            if release["sha256"] != state["sha256"] or release["version"] != version:
                raise UpdateError("更新清单已变化")
            # 解包及编译全部通过后，才允许进入程序文件替换阶段。
            with tempfile.TemporaryDirectory(dir=work) as staging:
                incoming = Path(staging) / "program"
                unpack_package(work / PACKAGE, incoming, release)
                incoming.rename(work / "new")
            write_json(work / "job.json", {"old": self.version, "new": version,
                                           "port": self.server.server_address[1]})
            (work / "stopped").touch(exist_ok=False)
            self._publish(root, job, "restarting", "正在安装并验证新版本…", targetVersion=version)
        except (UpdateError, OSError, SyntaxError, ValueError, zipfile.BadZipFile):
            message = "更新包解压或程序检查失败，已保留原版本"
            details = failure_details(self.version, job, version, "准备安装", message)
            self._publish(root, job, "failed", message, **details)
            return None
        return work

    def begin_stop(self):
        with self.lock:
            if self.ready or self.stopping or (self.worker and self.worker.is_alive()):
                return False
            self.stopping = True
            return True

    def check(self, disk_version, *, startup=False):
        if disk_version != self.version:
            raise UpdateError("磁盘版本与正在运行的版本不同，请先重启")
        state = self.status()
        if state.get("phase") in ("downloading", "ready"):
            return {"current": self.version, "status": state["phase"], **state}
        if startup:
            # 同一服务打开多个页面或刷新时，只有首次启动检查会访问发布源。
            with self.lock:
                if self.startup_checked:
                    return {"current": self.version, "status": "skipped"}
                self.startup_checked = True
            # 回退后的首屏优先展示本次错误，避免马上再次推荐刚失败的版本。
            if state.get("phase") == "rolled-back" and state.get("job") == os.environ.get("PEA_UPDATE_INSTANCE"):
                return {"current": self.version, "status": "rolled-back", **state}
        release = fetch_release()
        result = {"current": self.version, "status": "unreleased"}
        if release:
            result.update(status=eligibility(release, self.version, self.schema), release=release)
        return result

    def start(self, expected, disk_version):
        if not isinstance(expected, dict):
            raise UpdateError("请先检查更新")
        root = state_dir(self.base)
        with self.lock:
            if self.stopping:
                raise UpdateError("正在停止服务")
            if self.ready is not None or (self.worker and self.worker.is_alive()):
                raise UpdateError("已有更新正在处理")
            if disk_version != self.version:
                raise UpdateError("请先重启到磁盘版本")
            version_key(expected.get("version"))
            if not re.fullmatch(r"[a-f0-9]{64}", str(expected.get("sha256", ""))):
                raise UpdateError("请重新检查更新")
            if self._download_state(root).get("phase") == "ready":
                raise UpdateError("已就绪，重启后更新")
            job = secrets.token_hex(8)
            self._publish(root, job, "downloading", "正在下载并校验更新包…", targetVersion=expected["version"])
            self.worker = threading.Thread(target=self.prepare, args=(root, job, expected), daemon=True)
            self.worker.start()
        return job

    def prepare(self, root, job, expected):
        stage = "检查发布清单"
        try:
            release = fetch_release()
            if (not release or eligibility(release, self.version, self.schema) != "available" or
                    any(release[k] != expected[k] for k in ("version", "sha256")) or
                    any(expected[k] != release[k] for k in ("bytes", "notes") if k in expected)):
                raise UpdateError("可用版本或校验值已变化，请重新检查")
            stage = "下载更新包"
            with tempfile.TemporaryDirectory(dir=root) as temp:
                candidate = Path(temp) / job
                candidate.mkdir()
                package = candidate / PACKAGE
                download_package(release, package)
                stage = "校验更新包"
                verify_package(package, release)
                write_json(candidate / METADATA, release)
                # 只将校验后的整对文件移至任务目录，状态写入失败时一起撤回。
                with self.lock:
                    work = root / job
                    candidate.replace(work)
                    try:
                        self._publish(root, job, "ready", "已就绪，重启后更新",
                                      targetVersion=release["version"], sha256=release["sha256"])
                    except UpdateError:
                        work.replace(candidate)
                        raise
        except Exception as exc:
            message = str(exc) if isinstance(exc, UpdateError) else "更新包下载或校验失败，请重新检查"
            details = failure_details(self.version, job, expected["version"], stage, message)
            with self.lock:
                self._publish(root, job, "failed", message, **details)


def wait_for_server(child, port, version, identity):
    url = f"http://127.0.0.1:{port}/api/update/health"
    opener = build_opener(ProxyHandler({}))
    deadline = time.monotonic() + 18
    while child.poll() is None and time.monotonic() < deadline:
        try:
            with opener.open(url, timeout=1) as response:
                health = json.load(response)
                if (isinstance(health, dict) and health.get("version") == version
                        and health.get("instance") == identity):
                    # 旧版本健康接口没有 archiveReady，仍可由旧安装器回退启动。
                    return health.get("archiveReady", True) is True
        except (OSError, ValueError, HTTPException):
            pass
        time.sleep(0.25)
    return False


def start_program(base, work, version, port, job):
    env = dict(os.environ, GRDAG_BASE_DIR=str(base), GRDAG_PORT=str(port),
               GRDAG_NO_BROWSER="1", PEA_UPDATE_INSTANCE=job)
    with (work / "update.log").open("ab") as log:
        child = subprocess.Popen([sys.executable, "-B", str(base / "server.py")], cwd=base, env=env,
                                 stdin=subprocess.DEVNULL, stdout=log, stderr=log, **launch_options())
    if wait_for_server(child, port, version, job):
        return child
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=5)
    raise UpdateError("更新后的服务未通过启动检查")


def apply_update(work):
    root, base = work.parent, work.parent.parent
    job = work.name
    args = read_json(work / "job.json")
    deadline = time.monotonic() + 150
    while not (work / "stopped").is_file():
        if time.monotonic() >= deadline:
            set_state(root, job, "failed", "旧服务尚未停止，未替换程序文件")
            return
        time.sleep(0.2)
    backup = work / "previous"
    incoming = work / "new"
    saved, installed = [], []
    stage = "备份程序文件"
    try:
        set_state(root, job, "restarting", "正在安装并验证新版本…", targetVersion=args["new"])
        backup.mkdir()
        # 只备份更新包提供的受管条目，先备齐再安装，禁止遍历项目根目录。
        names = [name for name in MANAGED if (incoming / name).exists()]
        for name in names:
            dst = base / name
            if dst.exists() or dst.is_symlink():
                if linked(dst):
                    raise UpdateError("程序路径是链接，不能自动替换")
                os.replace(dst, backup / name)
                saved.append(name)
        stage = "替换程序文件"
        for name in names:
            os.replace(incoming / name, base / name)
            installed.append(name)
        stage = "新版启动自检"
        child = start_program(base, work, args["new"], args["port"], job)
    except Exception:
        try:
            for name in reversed(installed):
                os.replace(base / name, incoming / name)
            for name in reversed(saved):
                os.replace(backup / name, base / name)
            child = start_program(base, work, args["old"], args["port"], job)
        except Exception:
            message = f"{stage}失败，自动回退未完成，请检查更新日志和上一版程序备份"
            details = failure_details(args["old"], job, args["new"], "恢复旧版", message)
            details["report"]["suggestion"] = "请关闭程序，联系维护者核对上一版备份后恢复。"
            set_state(root, job, "failed", message, **details)
            return None
        message = f"{stage}失败，已恢复上一版 v{args['old']}"
        details = failure_details(args["old"], job, args["new"], stage, message, restored=True)
        set_state(root, job, "rolled-back", message, **details)
        return child
    set_state(root, job, "installed", f"已更新到 v{args['new']}")
    return child


def _root_version(base):
    value = (base / 'VERSION').read_text(encoding='utf-8-sig').removesuffix('\n')
    try:
        version_key(value)
    except UpdateError:
        raise UpdateError(f'VERSION 必须是严格三段数字版本（例如 1.2.3，各段禁止前导零），实际为 {value!r}') from None
    return value


def _desktop_version(text, name, version, errors):
    """仅改应用版本，保留依赖版本、注释、缩进和原有行尾。"""
    if name == 'desktop/tauri.conf.json':
        try:
            config = json.loads(text.lstrip('\ufeff'))
        except ValueError as exc:
            raise UpdateError(f'{name} 无效 JSON，{exc}') from None
        if not isinstance(config, dict) or not isinstance(config.get('version'), str):
            raise UpdateError(f'{name} 缺少顶层 version 字符串')
        matches = list(re.finditer(r'"version"\s*:\s*"(?P<value>[^"\\]*)"', text))
    else:
        # 兼容 Python 3.9，只定位 [package] 或锁文件中 pea-desktop 的 [[package]]。
        header = '[package]' if name.endswith('.toml') else '[[package]]'
        sections = re.finditer(r'(?ms)^' + re.escape(header) + r'[ \t]*\r?\n.*?(?=^\[|\Z)', text)
        field = re.compile(r'''(?m)^[ \t]*version[ \t]*=[ \t]*(["'])(?P<value>[^"'\r\n]*)\1[ \t]*(?:#.*)?\r?$''')
        matches = []
        for section in sections:
            if header == '[[package]]' and not re.search(r'(?m)^name\s*=\s*"pea-desktop"\s*$', section[0]):
                continue
            matches.extend(field.finditer(text, section.start(), section.end()))
    if len(matches) != 1:
        raise UpdateError(f'{name} 无法唯一定位应用 version 字段')
    match = matches[0]
    if match['value'] != version:
        errors.append(f"{name} 应用 version 为 {match['value']!r}，应为 {version}")
    return text[:match.start('value')] + version + text[match.end('value'):]


def _static_versions(text, version, errors):
    # 逐条核对本地静态资源 URL，缺失或格式损坏的 v 也要报告。
    reference = re.compile(r'''(?i)\b(?:src|href)\s*=\s*(["'])(/static/[^"']+)\1''')

    def rewrite(match):
        url = match[2]
        path, fragment, anchor = url.partition('#')
        resource, _, query = path.partition('?')
        params = re.split(r'(&amp;|&)', query)
        positions = [i for i in range(0, len(params), 2) if params[i].partition('=')[0] == 'v']
        line = text.count('\n', 0, match.start()) + 1
        location = f'web/index.html:{line} {resource}'
        if len(positions) > 1:
            raise UpdateError(f'{location} 存在重复的静态资源版本参数 v')
        expected = 'v=' + version
        if positions:
            index = positions[0]
            if params[index] == expected:
                return match[0]
            current = params[index]
            params[index] = expected
            query = ''.join(params)
        else:
            current = '缺少 v'
            query = query + '&' + expected if query else expected
        errors.append(f'{location} 静态资源版本参数不一致，{current}，应为 {expected}')
        return match[0].replace(url, resource + '?' + query + fragment + anchor)

    result, count = reference.subn(rewrite, text)
    if not count:
        raise UpdateError('web/index.html 缺少 /static/ 静态资源引用')
    return result


def _version_files(base, *, desktop):
    version = _root_version(base)
    errors, changes = [], {}
    names = ['web/index.html']
    if desktop:
        names.extend(['desktop/Cargo.toml', 'desktop/Cargo.lock', 'desktop/tauri.conf.json'])
    for name in names:
        path = base / name
        try:
            original = path.read_bytes().decode('utf-8')
        except (OSError, UnicodeError) as exc:
            raise UpdateError(f'无法读取 {name}，{exc}') from None
        if name == 'web/index.html':
            updated = _static_versions(original, version, errors)
        else:
            updated = _desktop_version(original, name, version, errors)
        if updated != original:
            changes[path] = (original.encode('utf-8'), updated.encode('utf-8'))
    return version, changes, errors


def _manifest_versions(out, version, errors):
    def compare(location, actual):
        if actual != version:
            errors.append(f'{location} 版本为 {actual!r}，应为 {version}')

    metadata, package = out / METADATA, out / PACKAGE
    if not metadata.exists() and not package.exists():
        return  # 首次打包时两份清单直接来自已校验的 VERSION。
    try:
        release = read_json(metadata)
        compare(metadata, release.get('version') if isinstance(release, dict) else None)
    except (OSError, ValueError) as exc:
        raise UpdateError(f'无法读取 {metadata}，{exc}') from None
    if not package.is_file():
        errors.append(f'缺少与 {metadata} 配对的 {package}')
        return
    try:
        with zipfile.ZipFile(package) as archive:
            for name in (METADATA, 'VERSION'):
                if archive.getinfo(name).file_size > MAX_JSON:
                    raise UpdateError(f'{package}!{name} 太大')
            info = json.loads(archive.read(METADATA))
            compare(f'{package}!{METADATA}', info.get('version') if isinstance(info, dict) else None)
            value = archive.read('VERSION').decode('utf-8-sig').replace('\r\n', '\n')
            compare(f'{package}!VERSION', value.removesuffix('\n'))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as exc:
        raise UpdateError(f'无法读取 {package} 内的 {METADATA} 或 VERSION，{exc}') from None


def check_versions(base, out=None, *, desktop=True):
    version, _, errors = _version_files(base, desktop=desktop)
    if out is not None:
        _manifest_versions(out, version, errors)
    if errors:
        raise UpdateError('\n'.join(errors))
    return version


def sync_versions(base, out=None):
    from archive_core import storage
    from archive_core.schema import LIB_VERSION

    _, changes, _ = _version_files(base, desktop=True)
    target = out or base / 'dist'
    refresh = out is not None or (target / METADATA).exists() or (target / PACKAGE).exists()
    written = []
    try:
        for path, (old, new) in changes.items():
            if path.read_bytes() != old:
                raise UpdateError(f'{path} 在同步期间发生变化，请重试')
            with storage.atomic_output(path, log_event=lambda *args: None) as stream:
                stream.write(new)
            written.append(path)
        # 清单和 ZIP 大小、摘要绑定，已有产物须一起重新生成。
        if refresh:
            build_package(base, target, LIB_VERSION, refresh=True)
        return check_versions(base, target)
    except Exception:
        for path in reversed(written):
            old, new = changes[path]
            if path.read_bytes() == new:
                with storage.atomic_output(path, log_event=lambda *args: None) as stream:
                    stream.write(old)
        raise


def release_notes(base, version):
    notes = (base / "CHANGELOG.md").read_text(encoding="utf-8-sig")
    sections = re.split(r"^## ", notes, flags=re.MULTILINE)
    current = next((text for text in sections[1:] if text.startswith(f"[{version}]")), "")
    return current.partition("\n")[2].strip()[:3000]


def program_files(base):
    """Return the source files allowed in an update package."""
    files = [base / name for name in (*REQUIRED, *DOCS) if name != "web"]
    files.extend(base / name for name in DESKTOP if (base / name).is_file())
    modules = base / MODULE_DIR
    if modules.exists():
        if linked(modules) or not modules.is_dir():
            raise UpdateError(f"{MODULE_DIR} 必须是独立的程序目录")
        files.extend(sorted(modules.rglob("*.py")))
    if linked(base / "web"):
        raise UpdateError("web 目录不能是链接")
    files.extend(sorted(path for path in (base / "web").rglob("*") if path.is_file()
                        and not re.fullmatch(r"[.]pea-check-[a-f0-9]{32}[.]tmp", path.name)))
    selected = {}
    for path in files:
        name = path.relative_to(base).as_posix()
        if not allowed_file(name) or linked(path) or not path.is_file():
            raise UpdateError(f"无法打包：{name}")
        selected[name] = path
    return selected


def build_package(base, out, schema, *, refresh=False):
    # 兼容只含后端与网页的程序副本。源码构建同时核对桌面版本。
    version = check_versions(base, None if refresh else out, desktop=(base / 'desktop').exists())
    # 格式 1 的旧客户端逐字段比对包内清单，扩展字段只放在外部发布清单。
    manifest = {"format": FORMAT, "version": version, "archiveSchema": schema}
    out.mkdir(parents=True, exist_ok=True)
    package = out / PACKAGE
    files = program_files(base)
    with tempfile.TemporaryDirectory(dir=out) as temp:
        temp = Path(temp)
        candidate = temp / PACKAGE
        with zipfile.ZipFile(candidate, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(METADATA, json.dumps(manifest))
            for name, path in files.items():
                archive.write(path, name)
        release = dict(manifest, packageType="update", **download_urls(version),
                       sha256=digest_file(candidate), bytes=candidate.stat().st_size,
                       notes=release_notes(base, version))
        unpack_package(candidate, temp / "verify", validate_release(release))
        write_json(temp / METADATA, release)
        _replace_pair(candidate, package, out / METADATA)
    return out


def _replace_pair(candidate, package, metadata):
    # 清单被占用时恢复上一份 ZIP，使后续校验和重试仍有完整的一对文件。
    previous = candidate.parent / "previous.zip"
    if package.exists():
        shutil.copyfile(package, previous)
    os.replace(candidate, package)
    try:
        os.replace(candidate.parent / metadata.name, metadata)
    except OSError:
        if previous.exists():
            os.replace(previous, package)
        else:
            package.unlink()
        raise


def _add_runtime(archive, source):
    """只分发便携 Python，排除 runtime 下其他应用和运行时数据。"""
    if not source.exists() or linked(source):
        raise UpdateError("完整包缺少独立的 runtime.zip 或 runtime/python 运行环境")
    seen = set()
    if source.is_dir():
        python = source / "python"
        if not python.is_dir() or linked(python):
            raise UpdateError("完整包缺少独立的 runtime/python 目录")
        for path in sorted(python.rglob("*")):
            if linked(path):
                raise UpdateError(f"完整包的 runtime 路径不能是链接：{path.relative_to(source)}")
            if path.is_file():
                name = "runtime/" + path.relative_to(source).as_posix()
                archive.write(path, name)
                seen.add(name.casefold())
    else:
        with zipfile.ZipFile(source) as runtime:
            for info in runtime.infolist():
                if info.is_dir():
                    continue
                name = info.filename.replace("\\", "/")
                kind = stat.S_IFMT(info.external_attr >> 16)
                if (kind not in (0, stat.S_IFREG) or not name.startswith("runtime/python/") or
                        name.casefold() in seen or ":" in name or
                        any(not part.rstrip(". ") for part in name.split("/"))):
                    raise UpdateError("完整包的运行环境 ZIP 含有不安全路径或重复文件")
                seen.add(name.casefold())
                with runtime.open(info) as src, archive.open(name, "w") as dst:
                    shutil.copyfileobj(src, dst)
    if "runtime/python/python.exe" not in seen:
        raise UpdateError("完整包缺少 runtime/python/python.exe")


def build_full_package(base, out, schema, *, runtime_source=None, desktop_exe=None):
    """Build a self-contained first-install archive without user data."""
    base = Path(base)
    out = Path(out)
    version = check_versions(base, None, desktop=(base / "desktop").exists())
    executable = Path(desktop_exe) if desktop_exe else base / DESKTOP_BINARY
    files = program_files(base)
    for name, path in ((DESKTOP_ICON, base / DESKTOP_ICON), (DESKTOP_BINARY, executable)):
        if not path.is_file() or linked(path):
            raise UpdateError(f"完整包缺少普通文件：{name}")
        files[name] = path
    runtime = Path(runtime_source) if runtime_source else base / "runtime.zip"
    if runtime_source is None and not runtime.exists():
        runtime = base / "runtime"
    out.mkdir(parents=True, exist_ok=True)
    package = out / f"{FULL_PACKAGE_PREFIX}-{version}.zip"
    metadata = out / f"{FULL_PACKAGE_PREFIX}-{version}.json"
    marker = {"format": FORMAT, "version": version, "archiveSchema": schema,
              "packageType": "full", "runtime": "bundled"}
    with tempfile.TemporaryDirectory(dir=out) as temp:
        temp = Path(temp)
        candidate = temp / package.name
        with zipfile.ZipFile(candidate, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(FULL_MARKER, json.dumps(marker, ensure_ascii=False))
            for name, path in files.items():
                archive.write(path, name)
            _add_runtime(archive, runtime)
        release = dict(marker, package=package.name, bytes=candidate.stat().st_size,
                       sha256=digest_file(candidate), notes=release_notes(base, version))
        write_json(temp / metadata.name, release)
        _replace_pair(candidate, package, metadata)
    return package, metadata


def main():
    if sys.platform == 'win32':
        for stream in (sys.stdout, sys.stderr):
            if stream is not None and not stream.isatty() and hasattr(stream, 'reconfigure'):
                stream.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build")
    build.add_argument("--out", type=Path, required=True)
    full = commands.add_parser("build-full")
    full.add_argument("--out", type=Path, required=True)
    full.add_argument("--runtime", type=Path)
    full.add_argument("--desktop-exe", type=Path)
    for action in ("sync-version", "check-version"):
        commands.add_parser(action).add_argument("--out", type=Path)
    commands.add_parser("apply")
    args = parser.parse_args()
    here = Path(__file__).resolve().parent
    if args.command == "apply":
        apply_update(here)
        return
    out = args.out.resolve() if args.out else None
    try:
        if args.command == "sync-version":
            print("版本同步完成", sync_versions(here, out))
        elif args.command == "check-version":
            if out is not None and not (out / METADATA).is_file():
                raise UpdateError(f"指定目录缺少更新清单 {out / METADATA}")
            print("版本一致", check_versions(here, out or here / "dist"))
        elif args.command == "build-full":
            from archive_core.schema import LIB_VERSION
            package, metadata = build_full_package(here, out, LIB_VERSION,
                                                   runtime_source=args.runtime,
                                                   desktop_exe=args.desktop_exe)
            print(package)
            print(metadata)
        else:
            from archive_core.schema import LIB_VERSION
            print(build_package(here, out, LIB_VERSION))
    except (UpdateError, OSError, UnicodeError, zipfile.BadZipFile) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
