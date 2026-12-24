"""Wharf transport: sy-sso owns login state and shared helpers; this module only maps the Wharf wire contract."""
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from . import common
from .common import MAX_BODY, MESSAGES, ID, WharfError

READ = frozenset(("/api/user/profile", "/api/dev/app/list", "/api/dev/instance/list", "/api/dev/app/info",
                  "/api/dev/app/gitBranches", "/api/dev/app/gitCommits", "/api/dev/pipeline/search",
                  "/api/dev/pipeline/info", "/api/dev/build/list", "/api/dev/build/steps", "/api/dev/image/info",
                  "/api/dev/instance/canDeploys", "/api/dev/vendor/searchPmIssues", "/api/dev/deploy/info",
                  "/api/dev/instance/info", "/api/dev/instance/pods", "/api/workorder/approval/info",
                  "/api/workorder/approval/listTodo"))
LOGS = frozenset(("/api/dev/build/log/follow",))
WRITE = frozenset(("/api/dev/instance/create", "/api/dev/build/create", "/api/dev/image/deploy", "/api/dev/instance/deploy",
                   "/api/workorder/approval/approve"))
TERMINAL = "/api/webshell/pod"
ORIGIN = "https://wharf.sy.soyoung.com"


def configured_origin(value):
    try:
        parts = urlsplit(value or "")
        host, port = parts.hostname or "", parts.port
        loopback = host == "localhost" or (re.fullmatch(r"127(?:\.[0-9]{1,3}){3}", host) and all(int(p) < 256 for p in host.split(".")))
        if parts.path or parts.query or parts.fragment or parts.username is not None:
            raise ValueError()
        if parts.scheme == "https" and port is None and len(host) <= 253 and all(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in host.split(".")):
            return "https://" + host
        if parts.scheme == "http" and loopback and port:
            return "http://%s:%d" % (host, port)
    except ValueError:
        pass
    raise WharfError("CONFIG_ERROR", "用 SY_WHARF_ORIGIN 配置受信任 Wharf 站点的 HTTPS 源，不含路径或凭据")


def load_sso():
    """Bootstrap only: put the sibling sy-sso on sys.path, bind the shared bridge and let it own the import."""
    home = Path(os.environ["SY_SSO_HOME"]) if os.environ.get("SY_SSO_HOME") else Path(__file__).resolve().parents[2] / "sy-sso"
    if not ((home / "sy_sso" / "bridge.py").is_file() and (home / "sy_sso" / "auth.py").is_file()):
        raise WharfError("DEPENDENCY_MISSING", "需要带 bridge 与登录接口的 sy-sso Skill：放在同级目录，或用 SY_SSO_HOME 指定")
    if str(home) not in sys.path:
        sys.path.insert(0, str(home))
    try:
        import sy_sso.bridge as bridge
    except Exception:
        raise WharfError("DEPENDENCY_MISSING", "无法加载 sy-sso 的共享模块") from None
    common.bind(bridge)
    return common.guard(bridge.load_sso, "DEPENDENCY_MISSING", "无法加载 sy-sso 的登录模块")()


def envelope(raw):
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError, RecursionError):
        raise WharfError("INVALID_RESPONSE", "Wharf 响应不是有效 JSON") from None
    if not isinstance(data, dict) or type(data.get("errorCode")) is not int:
        raise WharfError("INVALID_RESPONSE", "Wharf 响应缺少业务状态")
    if data["errorCode"] == 401:
        raise WharfError("AUTH_REQUIRED", MESSAGES["AUTH_REQUIRED"])
    # 100040..100057 是权限拒绝（wharf internal/common/errcode/errcode.go Deny*）；业务码随错误输出，便于判断原因。
    if 100040 <= data["errorCode"] <= 100057:
        raise WharfError("PERMISSION_DENIED", MESSAGES["PERMISSION_DENIED"], wharf_code=data["errorCode"])
    if data["errorCode"] != 0:
        raise WharfError("WHARF_REJECTED", "Wharf 明确拒绝本次操作", wharf_code=data["errorCode"])
    if "responseData" not in data:
        raise WharfError("INVALID_RESPONSE", "Wharf 成功响应缺少 responseData；不能当成空结果")
    return data["responseData"]


def auth_command(command, sso=None):
    auth = (sso if sso is not None else load_sso()).auth
    return common.guard(auth.login if command == "login" else auth.status)("wharf")


class Session:
    # sy_infra_token 来自 Cookie，业务请求以 Authorization 原值发送；只有 /api/user/profile 不带它。
    PROFILE = "/api/user/profile"
    TOKEN_COOKIE = "sy_infra_token"

    def __init__(self, interactive=False):
        self.origin = ORIGIN if os.environ.get("SY_WHARF_ORIGIN") is None else configured_origin(os.environ["SY_WHARF_ORIGIN"])
        self.interactive = interactive
        self._bound_writer = None
        self._sso = None
        self.auth = None
        self._me = None
        self._known = set()

    def __enter__(self):
        self._sso = load_sso()
        self.auth = common.guard(self._sso.auth.app_session, "LOCAL_ERROR", "无法建立 Wharf 会话；检查 sy-sso")("wharf")
        if self.auth.origin != self.origin:
            raise WharfError("CONFIG_ERROR", "SY_WHARF_ORIGIN 与 sy-sso 提供的 Wharf 应用源不一致")
        return self

    def __exit__(self, *args):
        self.cookie_values()
        self.auth = None

    def login(self):
        return auth_command("login", self._sso)

    def status(self):
        return auth_command("status", self._sso)

    @property
    def user(self):
        """The account sy-sso verified; read-only paths use it instead of a fresh profile request."""
        return getattr(self.auth, "user", "") or ""

    def cookie_values(self):
        """Cookie values for redaction only; after __exit__ the last seen values are kept so error output is still redacted."""
        if self.auth is not None:
            if hasattr(self.auth, "cookie_values"):
                self._known.update(self.auth.cookie_values())
            else:
                self._known.update(row["value"] for row in self.auth.cookies() if row.get("value"))
        return list(self._known)

    def token(self):
        for row in self.auth.cookies():
            if row.get("name") == self.TOKEN_COOKIE and row.get("value") and (row.get("path") or "/") == "/":
                return row["value"]
        raise WharfError("AUTH_REQUIRED", MESSAGES["AUTH_REQUIRED"])

    def _request(self, call, *args, **kwargs):
        raw = common.guard(call, "REQUEST_FAILED", "Wharf 传输失败；若为写请求先读回，不重放")(*args, **kwargs)
        if len(raw or b"") > MAX_BODY:
            raise WharfError("INVALID_RESPONSE", "Wharf 响应超过大小上限")
        return envelope(raw)

    def get(self, path, params=None, *, empty=False):
        base = path.partition("?")[0]
        if base not in READ:
            raise WharfError("INVALID_INPUT", "不支持的 Wharf 只读请求")
        headers = {} if base == self.PROFILE else {"Authorization": self.token()}
        data = self._request(self.auth.get, path, params=params or None, headers=headers)
        return {} if empty and data is None else data

    def get_log(self, path, params):
        """Plain-text stream read once through sy-sso's bounded transport; an error envelope is decoded, never returned as log."""
        if path not in LOGS:
            raise WharfError("INVALID_INPUT", "不支持的 Wharf 日志请求")
        try:
            raw = common.guard(self.auth.get, "REQUEST_FAILED", "Wharf 日志传输失败；不自动重试")(
                path, params=params, headers={"Authorization": self.token()}) or b""
        except WharfError as exc:
            if exc.code in ("REQUEST_ERROR", "REQUEST_FAILED"):
                raise WharfError(exc.code, "构建日志读取失败：网络错误，或超出 sy-sso 单次请求上限（约 10 秒、8 MiB）；不自动重试") from None
            raise
        # 日志正文总以 Pod 标题的 ANSI 转义开头（log.go:53,91）；以 { 开头即为请求被拒时的 JSON 信封。
        if raw.lstrip()[:1] == b"{":
            envelope(raw)
            raise WharfError("INVALID_RESPONSE", "Wharf 日志接口返回了 JSON 而不是日志文本")
        return raw

    def post(self, path, body):
        if path not in WRITE or not isinstance(body, dict):
            raise WharfError("INVALID_INPUT", "不支持的 Wharf 写请求")
        # 发送前的任何失败都标记 before_send：请求未发出，不能算作服务端拒绝或结果未知。
        try:
            if self._bound_writer is None or self.me(refresh=True) != self._bound_writer:
                raise WharfError("IDENTITY_MISMATCH", "写入前校验的 Wharf 身份已变化；本步未发送")
            common.guard(self.auth.identity_guard)(self._bound_writer)
            headers = {"Authorization": self.token()}
        except WharfError as exc:
            raise WharfError(exc.code, str(exc), **dict(exc.details, before_send=True)) from None
        except Exception:
            raise WharfError("LOCAL_ERROR", "写请求未能发出；本步未发送", before_send=True) from None
        return self._request(self.auth.post_json, path, body, headers=headers)

    def websocket(self, params, *, timeout):
        return common.guard(self.auth.websocket)(TERMINAL, params=params, timeout=timeout)

    def bind_writer(self, account):
        if self._bound_writer is not None and self._bound_writer != account:
            raise WharfError("IDENTITY_MISMATCH", "拒绝重新绑定 Wharf 写入身份")
        self._bound_writer = account

    def me(self, refresh=False):
        """Fresh profile read for write-path identity checks; cached otherwise."""
        if self._me is not None and not refresh:
            return self._me
        info = self.get(self.PROFILE)
        uid = info.get("uid") if isinstance(info, dict) else None
        if not isinstance(uid, str) or not re.fullmatch(r"[^,\s]{1,128}", uid):
            raise WharfError("INVALID_RESPONSE", "不能从 Wharf 当前会话确认本人业务账号")
        # profile 可重签 sy_infra_token；请求后重新读取，避免沿用过期值。
        self.token()
        self._me = uid
        return uid


def pages(get, path, params, *, limit=5000, label="列表"):
    rows, total, size = [], -1, 100
    for page in range(1, 51):
        data = get(path, dict(params, page=page, pagesize=size))
        if (not isinstance(data, dict) or type(data.get("page")) is not int or data["page"] != page
                or type(data.get("pagesize")) is not int or not 1 <= data["pagesize"] <= size
                or type(data.get("total")) is not int or not 0 <= data["total"] <= limit
                or not isinstance(data.get("data"), list)):
            raise WharfError("INVALID_RESPONSE", "Wharf " + label + "分页无效或超限")
        if total == -1:
            total, size = data["total"], data["pagesize"]
        if total != data["total"] or size != data["pagesize"] or len(data["data"]) != min(size, total - len(rows)):
            raise WharfError("INVALID_RESPONSE", "Wharf " + label + "在读取中变化或返回不完整页")
        rows.extend(data["data"])
        if len(rows) == total:
            return rows
    raise WharfError("LIMIT_EXCEEDED", "Wharf " + label + "超过 50 页；缩小范围")


class Yaml:
    """Typed whitelist for the single-document Kubernetes YAML Wharf embeds; unknown fields are ignored."""
    def __init__(self, text):
        if not isinstance(text, str) or not text.strip():
            raise WharfError("INVALID_RESPONSE", "Wharf YAML 无效")
        self.lines = []
        for raw in text.splitlines():
            if not raw.strip() or raw.lstrip().startswith("#"):
                continue
            if "\t" in raw:
                raise WharfError("INVALID_RESPONSE", "Wharf YAML 无效")
            self.lines.append((len(raw) - len(raw.lstrip(" ")), raw.strip()))
        if self.lines and self.lines[0][0] != 0 and not self.lines[0][1].startswith("---"):
            raise WharfError("INVALID_RESPONSE", "Wharf YAML 无效")
        if sum(1 for _, body in self.lines if body == "---") > 1 or sum(1 for _, body in self.lines if body == "..."):
            raise WharfError("INVALID_RESPONSE", "Wharf YAML 必须只有一个文档")

    def tree(self):
        return _build(self.lines)



def _build(lines):
    base = lines[0][0]
    if all(indent != base or body.startswith("- ") for indent, body in lines):
        items, current = [], None
        for indent, body in lines:
            if indent == base and body.startswith("- "):
                current = [(indent + 2, body[2:])]
                items.append(current)
            elif current is None:
                raise WharfError("INVALID_RESPONSE", "Wharf YAML 无效")
            else:
                current.append((indent, body))
        if all(len(item) == 1 and ":" not in item[0][1] for item in items):
            return [scalar(item[0][1]) for item in items]
        return [_build(item) for item in items]
    result, index = {}, 0
    while index < len(lines):
        indent, body = lines[index]
        if indent != base or body.startswith("- "):
            raise WharfError("INVALID_RESPONSE", "Wharf YAML 无效")
        key, sep, value = body.partition(":")
        if not sep or not key.strip() or key.strip() != key.rstrip() or (value and not value.startswith(" ")):
            raise WharfError("INVALID_RESPONSE", "Wharf YAML 无效")
        if key in result:
            raise WharfError("INVALID_RESPONSE", "Wharf YAML 含重复键")
        end = index + 1
        while end < len(lines) and (lines[end][0] > base or (lines[end][0] == base and lines[end][1].startswith("- "))):
            end += 1
        children = lines[index + 1:end]
        if value.strip():
            result[key] = scalar(value.strip())
        else:
            result[key] = _build(children) if children else {}
        index = end
    return result


def scalar(token):
    if token.startswith('"') and token.endswith('"') and len(token) >= 2:
        try:
            return json.loads(token)
        except ValueError:
            raise WharfError("INVALID_RESPONSE", "Wharf YAML 无效") from None
    if token.startswith("'") and token.endswith("'") and len(token) >= 2:
        return token[1:-1].replace("''", "'")
    if token.startswith("[") and token.endswith("]"):
        inner = token[1:-1].strip()
        return [] if not inner else [scalar(part.strip()) for part in inner.split(",")]
    if token in ("null", "~", ""):
        return None
    if token in ("true", "True"):
        return True
    if token in ("false", "False"):
        return False
    if re.fullmatch(r"-?[0-9]+", token):
        return int(token)
    if " #" in token:
        token = token.split(" #", 1)[0].rstrip()
    if token.startswith("- "):
        raise WharfError("INVALID_RESPONSE", "Wharf YAML 无效")
    return token


def dig(tree, *keys):
    for key in keys:
        if not isinstance(tree, dict) or key not in tree:
            return None
        tree = tree[key]
    return tree


def url_target(reference, origin=None):
    parts = urlsplit(reference)
    base = urlsplit(origin or ORIGIN)
    if (parts.scheme != base.scheme or parts.netloc != base.netloc or parts.username is not None or parts.password is not None
            or "#" in reference or "%" in reference or not parts.path.startswith("/dev/app/")
            or reference.endswith("?") and not reference.endswith("?active=pods")):
        raise WharfError("INVALID_INPUT", "实例地址必须是精确的 Wharf 实例页面 URL")
    seg = parts.path.split("/")
    query = parse_qsl(parts.query, keep_blank_values=True)
    if (len(seg) != 7 or seg[1] != "dev" or seg[2] != "app" or seg[5] != "instance" or any(not ID.fullmatch(s) for s in seg[3::3])
            or len(query) > 1 or parts.query.count("=") > 1
            or (parts.query and (query != [("active", "pods")] or not reference.endswith("?active=pods")
                                  or parts.query != "active=pods"))):
        raise WharfError("INVALID_INPUT", "实例地址必须是 /dev/app/<business>/<app>/instance/<instance>，仅允许 active=pods")
    if parts.query and reference.rpartition("/")[2].count("?") != 1:
        raise WharfError("INVALID_INPUT", "实例地址的查询参数不受支持")
    return {"business": seg[3], "app": seg[4], "instance": seg[6]}
