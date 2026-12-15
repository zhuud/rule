"""Lite 授权：复用 sy-sso 的安全网关会话静默换取 Lite 应用会话；需要扫码时只提示，不弹码。"""

import os
from urllib.parse import parse_qsl, urlsplit

from sy_sso.bridge import FailureMapper, load_sso

from . import store
from .common import MESSAGES, LiteError
from .http import BAD_ESCAPE, Client, Jar, absolute, origin_of

DEFAULT_ORIGIN = "https://lite.sy.soyoung.com"
GATEWAY_SYSTEMS = ("pm", "sqlquery")
CALLBACK = "/_/auth/callback"
AUTHORIZE = "/api/g/sso/login/api/authorize"
SYSTEM = "/api/g/sso/login/system"
LOGIN_PAGES = ("/sso/login", "/user/login")
MANAGED = ("sy_sso_token", "secgate_token")
PROBE_PATH = "/"
HINT = "sy-sso login --system pm"
SECRET_PARAMS = ("code", "once_token", "state", "token")
REDIRECTS = (301, 302, 303, 307, 308)
mapped = FailureMapper(LiteError, MESSAGES)


def logged_out(response):
    """Lite 把未登录的请求重定向到安全网关授权；401 同理。"""
    if response.status == 401:
        return True
    if response.status not in REDIRECTS or not response.location:
        return False
    path = urlsplit(response.location).path
    return path.startswith("/api/g/sso/login") or path in LOGIN_PAGES


def _query(url):
    query = urlsplit(url).query
    if BAD_ESCAPE.search(query):
        raise LiteError("REQUEST_ERROR", MESSAGES["REQUEST_ERROR"])
    try:
        return parse_qsl(query, keep_blank_values=True, strict_parsing=True, errors="strict", max_num_fields=32)
    except ValueError:
        raise LiteError("REQUEST_ERROR", MESSAGES["REQUEST_ERROR"]) from None


def _single(pairs, key):
    values = [value for name, value in pairs if name == key]
    return values[0] if len(values) == 1 else None


def _hop(client, url, jar):
    """服务端给的地址形状不受用户控制，形状问题按协议错误处理。"""
    try:
        return client.get(url, jar)
    except LiteError as exc:
        if exc.code in ("INVALID_INPUT", "CONFIG_ERROR"):
            raise LiteError("REQUEST_ERROR", MESSAGES["REQUEST_ERROR"]) from None
        raise


def _gateway_client(url):
    parts = urlsplit(url)
    try:
        return Client(parts.scheme + "://" + parts.netloc)
    except LiteError:
        raise LiteError("REQUEST_ERROR", MESSAGES["REQUEST_ERROR"]) from None


def _token_of(session):
    rows = getattr(session, "cookies", None)
    if not callable(rows):
        raise LiteError("DEPENDENCY_MISSING", MESSAGES["DEPENDENCY_MISSING"])
    for row in rows() or ():
        if isinstance(row, dict) and row.get("name") == "sy_sso_token" and isinstance(row.get("value"), str) and row["value"]:
            return row["value"]
    return ""


def gateway_credential(secrets):
    """安全网关令牌只从 sy-sso 公开接口取：PM 与 SQLQuery 共用同一份网关会话。"""
    sso = mapped(load_sso)
    auth = getattr(sso, "auth", None)
    if not callable(getattr(auth, "app_session", None)):
        raise LiteError("DEPENDENCY_MISSING", MESSAGES["DEPENDENCY_MISSING"])
    for system in GATEWAY_SYSTEMS:
        try:
            session = mapped(auth.app_session, system)
        except LiteError as exc:
            if exc.code == "AUTH_REQUIRED":
                continue
            raise
        token = _token_of(session)
        if not token:
            continue
        values = getattr(session, "cookie_values", None)
        if callable(values):
            secrets.extend(value for value in values() if isinstance(value, str) and value)
        secrets.append(token)
        user = getattr(session, "user", "")
        return token, user if isinstance(user, str) else ""
    raise LiteError("AUTH_REQUIRED", MESSAGES["AUTH_REQUIRED"], hint=HINT)


class Session:
    """Lite 应用会话：先复用本地会话文件，失效时用网关令牌静默换取。"""

    def __init__(self, origin=None):
        self.origin = origin_of(origin or os.environ.get("SY_LITE_ORIGIN") or DEFAULT_ORIGIN)
        self.secrets = []

    def jar(self):
        record = store.load(self.origin)
        if record is None:
            return None, ""
        jar = Jar(self.origin, record["cookies"])
        self.secrets.extend(jar.values())
        return jar, record["user"]

    def probe(self, path, jar):
        return Client(self.origin).get(path, jar)

    def authorize(self, entry, first=None):
        """用网关令牌换取 Lite 应用会话并保存；网关要求扫码时只报 AUTH_REQUIRED。

        first 是调用方刚对 entry 拿到的未登录响应，传入可省一次请求。返回 (jar, user, 验证地址, 验证响应)，
        验证响应已确认不是未登录，调用方地址相同时可直接使用。
        """
        token, user = gateway_credential(self.secrets)
        app = Client(self.origin)
        jar = Jar(self.origin)
        if first is None:
            first = app.get(entry, None)
        if not logged_out(first) or not first.location:
            raise LiteError("REQUEST_ERROR", "Lite 未返回网关授权跳转，无法换取应用会话")
        authorize_url = first.location
        parts = urlsplit(authorize_url)
        pairs = _query(authorize_url)
        if (parts.path != AUTHORIZE or parts.fragment or parts.username
                or _single(pairs, "redirect_uri") != self.origin + CALLBACK
                or _single(pairs, "response_type") != "code" or not _single(pairs, "client_id")):
            raise LiteError("REQUEST_ERROR", MESSAGES["REQUEST_ERROR"])
        gateway = _gateway_client(authorize_url)
        token_jar = Jar(gateway.origin, [{"name": "sy_sso_token", "value": token, "path": "/", "expires": None}])
        hop = _hop(gateway, authorize_url, token_jar)
        if hop.status in (401, 403):
            raise LiteError("AUTH_REQUIRED", MESSAGES["AUTH_REQUIRED"], hint=HINT)
        if hop.status not in REDIRECTS or not hop.location:
            raise LiteError("REQUEST_ERROR", MESSAGES["REQUEST_ERROR"])
        callback = hop.location
        if urlsplit(callback).path == SYSTEM:
            second = _hop(gateway, callback, token_jar)
            if second.status in (401, 403):
                raise LiteError("AUTH_REQUIRED", MESSAGES["AUTH_REQUIRED"], hint=HINT)
            if second.status not in REDIRECTS or not second.location:
                raise LiteError("REQUEST_ERROR", MESSAGES["REQUEST_ERROR"])
            callback = second.location
        elif urlsplit(callback).path in LOGIN_PAGES:
            raise LiteError("AUTH_REQUIRED", MESSAGES["AUTH_REQUIRED"], hint=HINT)
        landed = self._callback(app, jar, callback)
        if not jar.has(*MANAGED):
            raise LiteError("AUTH_REQUIRED", MESSAGES["AUTH_REQUIRED"], hint=HINT)
        target = (landed.status in REDIRECTS and absolute(landed.location, self.origin)) or absolute(entry, self.origin)
        verified = _hop(app, target, jar)
        if logged_out(verified):
            raise LiteError("AUTH_REQUIRED", MESSAGES["AUTH_REQUIRED"], hint=HINT)
        store.save({"version": 1, "origin": self.origin, "user": user,
                    "cookies": [row for row in jar.snapshot() if row["name"] in MANAGED]})
        self.secrets.extend(jar.values())
        return jar, user, target, verified

    def _callback(self, app, jar, callback):
        parts = urlsplit(callback)
        pairs = _query(callback)
        codes = [value for name, value in pairs if name == "code"]
        if (parts.scheme + "://" + parts.netloc != self.origin or parts.path != CALLBACK or parts.fragment
                or len(codes) != 1 or not codes[0] or any(name == "error" for name, _ in pairs)):
            raise LiteError("REQUEST_ERROR", MESSAGES["REQUEST_ERROR"])
        self.secrets.extend(value for name, value in pairs if name in SECRET_PARAMS and value)
        landed = _hop(app, callback, jar)
        if logged_out(landed):
            raise LiteError("AUTH_REQUIRED", MESSAGES["AUTH_REQUIRED"], hint=HINT)
        return landed
