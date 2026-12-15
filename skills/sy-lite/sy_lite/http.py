"""Lite 的最小 HTTP 层：一个源一个连接，不跟随重定向，只收发本域 Cookie。"""

import http.client
import re
import ssl
import time
from http.cookiejar import http2time
from urllib.parse import urljoin, urlsplit

from .common import MESSAGES, LiteError

TIMEOUT = 30
MAX_BODY = 32 << 20
MAX_TARGET = 8192
MAX_COOKIES = 32
MAX_EXPIRY = 253402300799
HTTPS_ORIGIN = re.compile(r"https://[a-z0-9.-]+(?::[0-9]{1,5})?")
LOOPBACK_ORIGIN = re.compile(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})")
COOKIE_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
COOKIE_VALUE = re.compile(r"[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]*")
BAD_ESCAPE = re.compile(r"%(?![0-9a-fA-F]{2})")
DIGITS = re.compile(r"[0-9]{1,10}")


def origin_of(value):
    """只接受 HTTPS 源；回环 HTTP 仅供离线测试。"""
    if isinstance(value, str):
        if HTTPS_ORIGIN.fullmatch(value):
            return value
        match = LOOPBACK_ORIGIN.fullmatch(value)
        if match and int(match[1]) <= 65535:
            return value
    raise LiteError("CONFIG_ERROR", MESSAGES["CONFIG_ERROR"])


def _clean(target):
    if (not target or len(target) > MAX_TARGET or not target.isascii() or not target.isprintable()
            or " " in target or "#" in target or "\\" in target or BAD_ESCAPE.search(target)
            or not target.startswith("/") or target.startswith("//")):
        return None
    return target


def absolute(value, origin):
    """完整 URL 或绝对路径 -> 本源上的 path+query；不属于本源或形状不合法时返回 None。"""
    if not isinstance(value, str) or len(value) > MAX_TARGET or not value.isascii() or not value.isprintable() or " " in value:
        return None
    parts = urlsplit(value)
    if parts.scheme or parts.netloc:
        if parts.scheme + "://" + parts.netloc != origin or parts.username or parts.password or parts.fragment:
            return None
        value = (parts.path or "/") + ("?" + parts.query if parts.query else "")
    return _clean(value)


def resolve(target, base, origin):
    """用户给的路径、完整 URL 或相对路径 -> 本源上的 path+query。"""
    direct = absolute(target, origin)
    if direct:
        return direct
    if not isinstance(target, str) or not target or not target.isascii() or not target.isprintable() or " " in target:
        raise LiteError("INVALID_INPUT", MESSAGES["INVALID_INPUT"])
    parts = urlsplit(target)
    if parts.scheme or parts.netloc:
        raise LiteError("INVALID_INPUT", "只接受 Lite 源上的地址")
    root = absolute(base, origin) if base else None
    if not root:
        raise LiteError("INVALID_INPUT", "相对路径需要 --base 指向它所在的页面")
    resolved = absolute(urljoin(origin + root, target), origin)
    if not resolved:
        raise LiteError("INVALID_INPUT", MESSAGES["INVALID_INPUT"])
    return resolved


class Response:
    __slots__ = ("status", "location", "content_type", "body")

    def __init__(self, status, location, content_type, body):
        self.status, self.location, self.content_type, self.body = status, location, content_type, body


class Jar:
    """本域 Cookie：只收本域、只发本域，过期即丢。"""

    def __init__(self, origin, rows=()):
        self.origin = origin
        self.host = urlsplit(origin).hostname
        self.rows = {}
        for row in rows or ():
            self._put(row, "LOCAL_ERROR")

    def _put(self, row, code):
        if not isinstance(row, dict) or set(row) != {"name", "value", "path", "expires"}:
            raise LiteError(code, MESSAGES["LOCAL_ERROR"])
        name, value, path, expires = (row[key] for key in ("name", "value", "path", "expires"))
        if not (isinstance(name, str) and COOKIE_NAME.fullmatch(name) and isinstance(value, str)
                and COOKIE_VALUE.fullmatch(value) and isinstance(path, str) and path.startswith("/")
                and len(path) <= 4096 and ";" not in path
                and (expires is None or type(expires) is int and 0 <= expires <= MAX_EXPIRY)):
            raise LiteError(code, MESSAGES["LOCAL_ERROR"])
        if expires is not None and expires <= time.time():
            self.rows.pop(name, None)
        else:
            self.rows[name] = {"name": name, "value": value, "path": path, "expires": expires}
        if len(self.rows) > MAX_COOKIES:
            raise LiteError(code, MESSAGES["LOCAL_ERROR"])

    def snapshot(self):
        now = time.time()
        self.rows = {name: row for name, row in self.rows.items() if row["expires"] is None or row["expires"] > now}
        return [dict(row) for row in self.rows.values()]

    def header(self, path):
        rows = [row for row in self.snapshot()
                if path == row["path"] or path.startswith(row["path"].removesuffix("/") + "/")]
        rows.sort(key=lambda row: -len(row["path"]))
        return "; ".join(row["name"] + "=" + row["value"] for row in rows)

    def values(self):
        return [row["value"] for row in self.snapshot() if row["value"]]

    def has(self, *names):
        present = {row["name"] for row in self.snapshot() if row["value"]}
        return all(name in present for name in names)

    def receive(self, lines, request_path):
        for line in lines or ():
            self._receive(line, request_path)

    def _receive(self, line, request_path):
        if not (isinstance(line, str) and len(line) <= 4096 and line.isascii() and "\r" not in line and "\n" not in line):
            raise LiteError("REQUEST_ERROR", MESSAGES["REQUEST_ERROR"])
        first, *fields = line.split(";")
        name, sep, value = first.partition("=")
        if not sep:
            raise LiteError("REQUEST_ERROR", MESSAGES["REQUEST_ERROR"])
        attrs = {}
        for field in fields:
            key, _, data = field.partition("=")
            attrs[key.strip().lower()] = data.strip()
        name, value = name.strip(), value.strip()
        domain = attrs.get("domain")
        if domain is not None and domain.lower().removeprefix(".") != self.host:
            return
        if not value:
            self.rows.pop(name, None)
            return
        path = attrs.get("path") or request_path.rpartition("/")[0] or "/"
        if not path.startswith("/"):
            path = "/"
        expires = None
        if "max-age" in attrs and re.fullmatch(r"-?[0-9]+", attrs["max-age"]):
            expires = max(0, min(MAX_EXPIRY, int(time.time()) + int(attrs["max-age"])))
        elif "expires" in attrs:
            try:
                date = http2time(attrs["expires"])
            except (ValueError, TypeError, IndexError):
                date = None
            if date is not None:
                expires = max(0, min(MAX_EXPIRY, int(date)))
        self._put({"name": name, "value": value, "path": path, "expires": expires}, "REQUEST_ERROR")


class Client:
    """一个源上的单次 GET：不跟随重定向，返回状态、Location 与响应体。"""

    def __init__(self, origin):
        self.origin = origin_of(origin)
        parts = urlsplit(self.origin)
        self._host, self._port = parts.hostname, parts.port or 443
        self._secure = parts.scheme == "https"
        self._tls = None

    def _connect(self):
        if self._secure:
            if self._tls is None:
                self._tls = ssl.create_default_context()
            return http.client.HTTPSConnection(self._host, self._port, timeout=TIMEOUT, context=self._tls)
        return http.client.HTTPConnection(self._host, self._port, timeout=TIMEOUT)

    def _target(self, target):
        resolved = absolute(target, self.origin)
        if resolved is None:
            raise LiteError("INVALID_INPUT", MESSAGES["INVALID_INPUT"])
        return resolved

    def _read(self, response):
        length = response.getheader("Content-Length")
        if length is not None and not (DIGITS.fullmatch(length) and int(length) <= MAX_BODY):
            raise LiteError("REQUEST_ERROR", MESSAGES["REQUEST_ERROR"])
        deadline = time.monotonic() + TIMEOUT
        raw = bytearray()
        while True:
            if time.monotonic() >= deadline:
                raise LiteError("REQUEST_ERROR", MESSAGES["REQUEST_ERROR"])
            part = response.read1(min(65536, MAX_BODY + 1 - len(raw)))
            if not part:
                break
            raw.extend(part)
            if len(raw) > MAX_BODY:
                raise LiteError("REQUEST_ERROR", "Lite 响应超过大小上限")
        if length is not None and len(raw) != int(length):
            raise LiteError("REQUEST_ERROR", MESSAGES["REQUEST_ERROR"])
        return bytes(raw)

    def get(self, target, jar=None):
        target = self._target(target)
        headers = {"Accept": "text/html,application/xhtml+xml,application/json,*/*", "User-Agent": "sy-lite"}
        if jar is not None:
            cookie = jar.header(urlsplit(target).path)
            if cookie:
                headers["Cookie"] = cookie
        conn = self._connect()
        try:
            conn.request("GET", target, headers=headers)
            response = conn.getresponse()
            status = response.status
            location = response.getheader("Location")
            content_type = response.getheader("Content-Type")
            incoming = list(response.headers.get_all("Set-Cookie") or [])
            body = self._read(response)
        except LiteError:
            raise
        except (OSError, ValueError, OverflowError, http.client.HTTPException):
            raise LiteError("REQUEST_ERROR", MESSAGES["REQUEST_ERROR"]) from None
        finally:
            conn.close()
        if jar is not None and incoming:
            jar.receive(incoming, urlsplit(target).path)
        return Response(status, urljoin(self.origin + target, location) if location else None, content_type, body)
