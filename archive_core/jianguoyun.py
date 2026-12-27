"""坚果云本机配置和单向 WebDAV 交换目录。每次同步使用独立的配置快照。"""
import base64
import ctypes
import hashlib
import http.client
import json
import os
import re
import secrets
import ssl
import threading
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from urllib.parse import quote, unquote, urlsplit

from . import provider_config, storage


DEFAULTS = dict(url="https://dav.jianguoyun.com/dav/", account="", folder="PEA-Exchange")
_DPAPI = os.name == "nt"
_STAMP = r"[0-9][0-9TtZz_.+-]{0,48}"
_BUNDLE = re.compile(rf"operation_bundle_{_STAMP}_[0-9a-fA-F]{{6,64}}\.json")
_OUTPUT = re.compile(rf"(?:operation_result_[0-9a-f]{{12}}|mirror_snapshot_{_STAMP})\.json")
_MANIFEST = re.compile(rf"covers-manifest_{_STAMP}\.json")
_PROPFIND = b'<propfind xmlns="DAV:"><prop><resourcetype/></prop></propfind>'


def _component(name):
    if (not name or name != name.strip(" .") or re.search(r'[/\\%#?:\x00-\x1f\x7f]', name)
            or not name.isprintable() or len(name.encode("utf-8")) > 255):
        raise ValueError("交换目录或文件名无效，请使用单层名称")
    return quote(name, safe="")


def _options(values):
    if set(values) != DEFAULTS.keys() or not all(isinstance(v, str) for v in values.values()):
        raise ValueError("坚果云配置字段无效")
    url = values["url"].strip()
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.port == 0
                or re.search(r"[\s\\@?#\x00-\x1f]", url) or "%" in parsed.netloc
                or not parsed.netloc.isascii() or parsed.netloc.endswith(":") or len(url) > 2048):
            raise ValueError
        path = "".join(_component(unquote(s, errors="strict")) + "/" for s in parsed.path.strip("/").split("/") if s)
    except ValueError:
        raise ValueError("请填写 HTTPS WebDAV 地址，账号和应用密码请分开填写") from None
    account = values["account"].strip()
    if len(account) > 320 or ":" in account or not account.isprintable():
        raise ValueError("坚果云账号格式无效")
    folder = values["folder"].strip()
    _component(folder)
    return dict(url=f"https://{parsed.netloc.lower()}/{path}", account=account, folder=folder)


def _dpapi(data, options, *, decrypt=False):
    """Windows 当前用户加密。附加熵绑定地址和账号，防止修改配置后沿用旧密码。"""
    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]

    binding = (options["url"] + "\0" + options["account"]).encode()
    source = Blob(len(data), ctypes.cast(ctypes.c_char_p(data), ctypes.c_void_p))
    entropy = Blob(len(binding), ctypes.cast(ctypes.c_char_p(binding), ctypes.c_void_p))
    result = Blob()
    api = ctypes.windll.crypt32
    transform = api.CryptUnprotectData if decrypt else api.CryptProtectData
    if not transform(ctypes.byref(source), None, ctypes.byref(entropy), None, None, 1, ctypes.byref(result)):
        raise ValueError("无法使用 Windows 本机凭据，请重新输入应用密码")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(result.data))


class Config:
    def __init__(self, base_dir, env=None):
        self._lock = threading.RLock()
        self._options = DEFAULTS.copy()
        self._password = ""
        self._issue = ""
        self.path = None
        try:
            path = provider_config._path(base_dir, os.environ if env is None else env).with_name("jianguoyun.json")
            if path.is_symlink():
                raise ValueError
            self.path = path
            with path.open("rb") as f:
                data = f.read(32769)
            if len(data) > 32768:
                raise ValueError
            saved = json.loads(data)
            if not isinstance(saved, dict):
                raise ValueError
            encoded = saved.pop("protected", "")
            self._options = _options(saved)
            if encoded and _DPAPI:
                encrypted = base64.b64decode(encoded, validate=True)
                self._password = _dpapi(encrypted, self._options, decrypt=True).decode()
        except FileNotFoundError:
            pass
        except (ValueError, TypeError, RuntimeError, OSError):
            self._issue = "坚果云本机配置读取失败，请重新保存并输入应用密码"

    def status(self):
        with self._lock:
            reason = self._issue
            if not reason and (not self._options["account"] or not self._password):
                reason = "尚未配置坚果云账号和第三方应用密码"
            source = "none"
            if self._password:
                source = "dpapi" if _DPAPI else "session"
            return dict(self._options, configured=not reason, credentialSource=source, reason=reason)

    def _resolve(self, body):
        if not isinstance(body, dict):
            raise ValueError("坚果云配置格式无效")
        values = body.copy()
        password = values.pop("password", "")
        clear = values.pop("clearPassword", False)
        if (not isinstance(password, str) or type(clear) is not bool or (clear and password)
                or len(password) > 4096 or not password.isprintable() or (password and not password.strip())):
            raise ValueError("请填写有效的坚果云应用密码，或单独清除密码")
        options = _options({**self._options, **values})
        if not password and not clear and self._password:
            if any(options[k] != self._options[k] for k in ("url", "account")):
                raise ValueError("更换 WebDAV 地址或账号时请重新输入应用密码")
            password = self._password
        return options, password

    def configure(self, body):
        with self._lock:
            options, password = self._resolve(body)
            if not self.path:
                raise ValueError("请使用项目外的本机配置目录")
            saved = options.copy()
            try:
                if password and _DPAPI:
                    saved["protected"] = base64.b64encode(_dpapi(password.encode(), options)).decode()
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with storage.atomic_output(self.path, log_event=lambda *args: None) as output:
                    output.write(json.dumps(saved, ensure_ascii=False).encode())
            except OSError:
                raise ValueError("无法保存坚果云本机配置，请检查本机配置目录") from None
            self._options, self._password, self._issue = options, password, ""
            return self.status()

    def client(self, body=None):
        with self._lock:
            if body is None and self._issue:
                raise ValueError(self._issue)
            options, password = self._resolve({} if body is None else body)
            if not options["account"] or not password:
                raise ValueError("尚未配置坚果云账号和第三方应用密码")
            return Client(**options, password=password)


def _error(status):
    if status in (401, 403):
        raise ValueError("坚果云认证或授权失败，请检查账号、第三方应用密码和目录权限")
    if status == 404:
        raise ValueError("坚果云找不到文件或目录，请检查 WebDAV 地址并重新同步")
    if status == 429:
        raise ValueError("坚果云请求频率受限，请稍后重试")
    if status == 507:
        raise ValueError("坚果云可用空间不足")
    if 300 <= status < 400:
        raise ValueError("坚果云返回重定向，请填写最终 HTTPS WebDAV 地址")
    raise ValueError(f"坚果云 WebDAV 请求失败（HTTP {status}），请检查地址和权限或稍后重试")


@dataclass(frozen=True)
class Client:
    url: str
    account: str
    folder: str
    password: str = field(repr=False)
    _prepared: set = field(default_factory=set, compare=False, repr=False)

    @property
    def destination(self):
        return hashlib.sha256("\0".join((self.url, self.account, self.folder)).encode()).hexdigest()

    @property
    def _root(self):
        return self.url + _component(self.folder) + "/"

    def _request(self, method, relative, body=None, *, headers=None, limit=0):
        # HTTPSConnection 不跟随重定向。任何响应内容、密码和底层异常都不会写入错误提示。
        parsed = urlsplit(self._root + relative)
        auth = base64.b64encode(f"{self.account}:{self.password}".encode()).decode()
        request_headers = {"Authorization": "Basic " + auth, **(headers or {})}
        try:
            conn = http.client.HTTPSConnection(parsed.hostname, parsed.port, timeout=15)
            try:
                conn.request(method, parsed.path, body, headers=request_headers)
                with conn.getresponse() as response:
                    data = b""
                    if limit and response.status in (200, 207):
                        data = response.read(limit + 1)
                        if len(data) > limit:
                            raise ValueError("坚果云目录或操作包过大")
                        length = response.getheader("Content-Length")
                        if length is not None and str(len(data)) != length:
                            raise ValueError("坚果云下载不完整，请稍后重试")
                    return response.status, data, response.headers
            finally:
                conn.close()
        except ssl.SSLError:
            raise ValueError("坚果云 HTTPS 连接或证书验证失败") from None
        except TimeoutError:
            raise ValueError("坚果云连接超时，请检查网络后重试") from None
        except (OSError, http.client.HTTPException, UnicodeError):
            raise ValueError("无法连接坚果云，请检查网络和 WebDAV 地址") from None

    def _mkdir(self, path):
        if path not in self._prepared:
            status, _, _ = self._request("MKCOL", path)
            if status not in (201, 405):  # DAV 对已存在的集合返回 405。
                _error(status)
            self._prepared.add(path)

    def ensure(self):
        self._mkdir("")
        self._mkdir("from-local/")

    def test(self):
        self.ensure()
        self.list_bundles()

    def list_bundles(self):
        path = "from-assistant/"
        status, data, _ = self._request("PROPFIND", path, _PROPFIND, limit=8_000_000,
                                        headers={"Depth": "1", "Content-Type": "application/xml; charset=utf-8"})
        if status == 404:  # 由助手创建自己的发件箱。
            return []
        if status not in (200, 207):
            _error(status)
        directory = urlsplit(self._root + path)
        prefix = unquote(directory.path)
        names = set()
        try:
            if b"<!DOCTYPE" in data:
                raise ValueError
            root = ET.fromstring(data)
            if root.tag != "{DAV:}multistatus":
                raise ValueError
            for href in root.findall("{DAV:}response/{DAV:}href"):
                target = urlsplit(href.text or "")
                if ((target.netloc and target.netloc.lower() != directory.netloc) or target.query
                        or target.fragment or target.scheme not in ("", "https")):
                    continue
                name = unquote(target.path).removeprefix(prefix)
                if _BUNDLE.fullmatch(name):
                    names.add(name)
        except (ET.ParseError, ValueError, LookupError):
            raise ValueError("坚果云目录响应无效，请检查 WebDAV 地址") from None
        return sorted(names)

    def download(self, name):
        if not isinstance(name, str) or not _BUNDLE.fullmatch(name):
            raise ValueError("助手操作包文件名无效")
        status, data, _ = self._request("GET", "from-assistant/" + name, limit=2_000_000)
        if status != 200:
            _error(status)
        return data

    def _verify_existing(self, path, data):
        # 仅核对服务器提供的摘要，不从本地发件箱下载文件。无可靠摘要时保留原件。
        status, _, headers = self._request("HEAD", path, headers={"Want-Digest": "sha-256"})
        digest = base64.b64encode(hashlib.sha256(data).digest()).decode()
        if status == 200 and (headers.get("Content-Digest") == f"sha-256=:{digest}:"
                              or headers.get("Digest") == f"sha-256={digest}"):
            return
        raise FileExistsError("坚果云已有同名文件，内容不一致或无法校验，已保留原件")

    def upload(self, name, data):
        if not isinstance(name, str) or not isinstance(data, bytes):
            raise ValueError("坚果云上传参数无效")
        if name.startswith("covers/"):
            filename = name[len("covers/"):]
            if not filename.endswith(".jpg") and not _MANIFEST.fullmatch(filename):
                raise ValueError("封面包文件名无效")
            path = "from-local/covers/" + _component(filename)
        elif _OUTPUT.fullmatch(name):
            path = "from-local/" + name
        else:
            raise ValueError("本地交换文件名无效")
        self.ensure()
        if name.startswith("covers/"):
            self._mkdir("from-local/covers/")
        headers = {"If-None-Match": "*", "Content-Type": "image/jpeg" if name.endswith(".jpg") else "application/json"}
        temp = path.rpartition("/")[0] + "/.tmp-" + secrets.token_hex(16)
        status, _, _ = self._request("PUT", temp, data, headers=headers)
        if status not in (200, 201, 204):
            _error(status)
        moved = False
        try:
            status, _, _ = self._request("MOVE", temp, headers={"Destination": self._root + path, "Overwrite": "F"})
            if status in (200, 201, 204):
                moved = True
                return
            if status in (405, 501):
                status, _, _ = self._request("PUT", path, data, headers=headers)
                if status in (200, 201, 204):
                    return
            if status == 412:
                return self._verify_existing(path, data)
            _error(status)
        finally:
            if not moved:
                try:
                    self._request("DELETE", temp)
                except ValueError:
                    pass  # 仅清理本次临时名；失败时仍保留原上传结果。
