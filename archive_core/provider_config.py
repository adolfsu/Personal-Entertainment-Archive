"""本机来源配置。只把非敏感选项原子写入项目外目录，令牌只在进程内使用。"""
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path


DEFAULTS = {"enabled": False, "globalSearch": False, "apiHost": "api.tmdb.org",
            "imageHost": "image.tmdb.org"}
API_HOSTS = ("api.tmdb.org", "api.themoviedb.org")


def _options(values):
    if not isinstance(values, dict) or set(values) - DEFAULTS.keys():
        raise ValueError("TMDB 配置字段无效")
    result = {**DEFAULTS, **values}
    if (type(result["enabled"]) is not bool or type(result["globalSearch"]) is not bool
            or result["apiHost"] not in API_HOSTS or result["imageHost"] != DEFAULTS["imageHost"]):
        raise ValueError("TMDB 开关或主机无效")
    return result


def _valid_token(value):
    return (isinstance(value, str) and 12 <= len(value) <= 4096
            and re.fullmatch(r"[a-zA-Z0-9._~-]+=*", value)
            and not re.fullmatch(r"[a-fA-F0-9]{32}", value))


def _path(base_dir, env):
    base = Path(base_dir).resolve()
    root = env.get("PEA_PROVIDER_CONFIG_DIR") or env.get("LOCALAPPDATA") or Path.home() / ".config"
    instance = hashlib.sha256(os.path.normcase(str(base)).encode("utf-8")).hexdigest()[:24]
    path = Path(root) / "PEA" / instance / "providers.json"
    if not path.is_absolute() or path.resolve().is_relative_to(base) or path.is_symlink():
        raise ValueError("请使用项目外的本机配置目录")
    return path


class ProviderConfig:
    """由客户端持锁调用；环境变量优先，不允许在浏览器替换进程环境。"""
    def __init__(self, base_dir, env=None):
        env = os.environ if env is None else env
        token = env.get("PEA_TMDB_READ_TOKEN", "")
        self.from_env = bool(token)
        self.token = token if _valid_token(token) else ""
        self.options = DEFAULTS.copy()
        self.issue = ""
        self.path = None
        try:
            self.path = _path(base_dir, env)
            with self.path.open("rb") as stream:
                data = stream.read(8193)
                if len(data) > 8192:
                    raise ValueError("本机配置过长")
                self.options = _options(json.loads(data))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, RuntimeError, RecursionError):
            self.issue = "本机配置读取失败，请重新保存选项"

    def status(self):
        source = "environment" if self.from_env else "session" if self.token else "none"
        reason = self.issue
        if not reason:
            if self.from_env and not self.token:
                reason = "环境中的 TMDB 只读令牌格式不正确"
            elif not self.options["enabled"]:
                reason = "未启用 TMDB"
            elif not self.token:
                reason = "未配置 TMDB 只读令牌"
            elif self.options["apiHost"] != "api.themoviedb.org":
                reason = "尚未验证短域名，请手动切换到 api.themoviedb.org"
        return dict(self.options, configured=bool(self.token), credentialSource=source,
                    available=not reason, reason=reason)

    def configure(self, body):
        if not isinstance(body, dict):
            raise ValueError("TMDB 配置格式无效")
        values = body.copy()
        token = values.pop("token", "")
        clear = values.pop("clearToken", False)
        if not isinstance(token, str) or type(clear) is not bool or (token and clear):
            raise ValueError("请单独执行替换或清除")
        if (token or clear) and self.from_env:
            raise ValueError("令牌来自环境变量，请在启动环境中修改并重启")
        if token and not _valid_token(token):
            raise ValueError("请只输入 TMDB 只读令牌，不要带 Bearer 前缀")
        options = _options({**self.options, **values})
        if options != self.options or self.issue:
            if not self.path:
                raise ValueError("请使用项目外的本机配置目录")
            temp = None
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=self.path.parent, mode="w", encoding="utf-8",
                                                 delete=False) as stream:
                    temp = Path(stream.name)
                    json.dump(options, stream)
                os.replace(temp, self.path)
            except OSError:
                if temp is not None:
                    try:
                        temp.unlink(missing_ok=True)
                    except OSError:
                        pass
                raise ValueError("无法保存本机配置，请检查配置目录") from None
        self.options = options
        self.issue = ""
        if clear or token:
            self.token = token
