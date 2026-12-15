"""Fixed-origin SSO JSON protocol. QR authorization URLs are data, never requests."""

import http.client
import json
import re
import time
from contextlib import closing
from functools import cached_property
from http.cookiejar import http2time
from urllib.parse import parse_qsl, urlsplit

from .common import MAX_BODY, ORIGIN, Failure, _json, _require, tls_context


_TIMEOUT = 10
_MAX_COOKIES = 64
_MAX_EXPIRY = 253402300799
_COOKIE_KEYS = {"origin", "name", "value", "domain", "path", "expires", "secure", "http_only", "same_site"}
_COOKIE_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_COOKIE_VALUE = re.compile(r'(?:[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]*|"[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]*")')


def _opaque(value):
    return (isinstance(value, str) and 0 < len(value) <= 8192
            and value.isascii() and value.isprintable() and " " not in value)


def _username(payload):
    value = payload.get("username")
    if value is None or value == "":
        return None
    _require(isinstance(value, str) and len(value) <= 1024 and value.isprintable() and value.strip())
    return value


class _Cookies:
    """One origin's cookie jar. `managed` names are persisted and, when `auth` is set, normalised to host-only Secure "/".

    Unmanaged names stay in the running jar only; a managed cookie whose domain is foreign is skipped silently
    (reference secgate/client.go:304-331 and test "RejectForeignDomainBeforeParsingExpiry").
    """

    def __init__(self, origin, host, saved, *, managed=None, auth=()):
        self.origin, self.host = origin, host
        self.secure_origin = origin.startswith("https://")
        self.managed, self.auth = frozenset(managed) if managed is not None else None, frozenset(auth)
        self.rows = {}
        self.persisted = {}
        _require(isinstance(saved, (list, tuple)) and len(saved) <= _MAX_COOKIES, "LOCAL_ERROR")
        for record in saved:
            self._put(self.rows, record, "LOCAL_ERROR")

    def _put(self, rows, record, error):
        _require(isinstance(record, dict) and record.keys() == _COOKIE_KEYS and record["origin"] == self.origin, error)
        domain, path, name, value = (record[k] for k in ("domain", "path", "name", "value"))
        if name in self.auth:
            # Managed cookies become host-only; Secure is forced only on a TLS origin, since on loopback the server's
            # own attribute is what keeps the cookie sendable (reference secgate/client.go:325 narrows on HTTPS).
            record = dict(record, domain=None, secure=True if self.secure_origin else record["secure"])
            domain, path = None, record["path"]
        _require(domain is None or isinstance(domain, str) and (domain == self.host or
                 self.host != "127.0.0.1" and "." in domain and self.host.endswith("." + domain)), error)
        _require(isinstance(path, str) and path.startswith("/") and len(path) <= 4096 and path.isascii()
                 and path.isprintable() and ";" not in path, error)
        _require(isinstance(name, str) and isinstance(value, str) and len(name) + len(value) <= 4096
                 and _COOKIE_NAME.fullmatch(name) and _COOKIE_VALUE.fullmatch(value), error)
        expires = record["expires"]
        _require(expires is None or type(expires) is int and 0 <= expires <= _MAX_EXPIRY, error)
        _require(type(record["secure"]) is bool and type(record["http_only"]) is bool and
                 record["same_site"] in (None, "lax", "strict", "none"), error)
        if name.startswith(("__Secure-", "__Host-")):
            _require(record["secure"] and self.secure_origin, error)
        if name.startswith("__Host-"):
            _require(domain is None and path == "/", error)
        key = (domain or self.host, path, name)
        if expires is not None and expires <= time.time():
            rows.pop(key, None)
        else:
            rows[key] = record.copy()
        _require(len(rows) <= _MAX_COOKIES, error)

    def snapshot(self):
        now = time.time()
        self.rows = {k: r for k, r in self.rows.items() if r["expires"] is None or r["expires"] > now}
        return [r.copy() for r in self.rows.values()]

    def managed_snapshot(self):
        return [r for r in self.snapshot() if self.managed is None or r["name"] in self.managed]

    def header(self, path):
        eligible = [r for r in self.snapshot() if (not r["secure"] or self.secure_origin) and
                    (path == r["path"] or path.startswith(r["path"].removesuffix("/") + "/"))]
        eligible.sort(key=lambda r: -len(r["path"]))
        header = "; ".join(r["name"] + "=" + r["value"] for r in eligible)
        _require(len(header) <= 32768)
        return header

    def _foreign(self, domain):
        return domain is not None and not (domain == self.host or self.host != "127.0.0.1" and self.host.endswith("." + domain))

    def receive(self, headers, request_path):
        self.snapshot()
        rows = self.rows.copy()
        for line in headers:
            _require(len(line) <= 4096 and line.isascii() and "\r" not in line and "\n" not in line)
            first, *fields = line.split(";")
            name, sep, value = first.partition("=")
            _require(sep)
            attrs = {}
            for field in fields:
                attr, _, data = field.partition("=")
                attrs[attr.strip().lower()] = data.strip()
            name, value = name.strip(), value.strip()
            domain = attrs.get("domain")
            if domain is not None:
                _require(self.host != "127.0.0.1" or domain == self.host)
                domain = domain.lower().removeprefix(".")
            is_managed = self.managed is None or name in self.managed
            if is_managed and self._foreign(domain):
                continue
            if is_managed and name in self.auth and attrs.get("path", "/") != "/":
                continue
            if name in self.auth and value == "":
                # An empty value for a managed auth cookie deletes every copy of it (cookieutil.Alive needs a value).
                for key in [k for k, r in rows.items() if r["name"] == name]:
                    rows.pop(key)
                continue
            path = attrs.get("path", "")
            if not path.startswith("/"):
                path = request_path.rpartition("/")[0] or "/"
            expires = None
            if "max-age" in attrs:
                age = attrs["max-age"]
                _require(re.fullmatch(r"-?[0-9]+", age))
                expires = max(0, min(_MAX_EXPIRY, int(time.time()) + int(age)))
            elif "expires" in attrs:
                date = http2time(attrs["expires"])
                _require(date is not None)
                expires = max(0, min(_MAX_EXPIRY, int(date)))
            self._put(rows, {"origin": self.origin, "name": name, "value": value,
                             "domain": domain, "path": path, "secure": "secure" in attrs,
                             "http_only": "httponly" in attrs, "expires": expires,
                             "same_site": attrs.get("samesite", "").lower() or None}, "REQUEST_ERROR")
        self.rows = rows


class Client:
    def __init__(self, origin=ORIGIN, cookies=()):
        if origin == ORIGIN:
            self._host, self._port = urlsplit(ORIGIN).hostname, 443
        else:
            match = isinstance(origin, str) and re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})", origin)
            _require(match and int(match[1]) <= 65535, "LOCAL_ERROR")
            self._host, self._port = "127.0.0.1", int(match[1])
        self._origin = origin
        self._cookies = _Cookies(origin, self._host, cookies)

    @property
    def origin(self):
        return self._origin

    def cookies(self):
        return self._cookies.snapshot()

    @cached_property
    def _tls_context(self):
        return tls_context()

    def _request(self, path, body=None, token=None):
        headers = {"Accept": "application/json"}
        if token is not None:
            _require(_opaque(token))
            headers["oauth_token"] = token
        cookie = self._cookies.header(path)
        if cookie:
            headers["Cookie"] = cookie
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body, separators=(",", ":")).encode("utf-8")
        try:
            if self.origin == ORIGIN:
                conn = http.client.HTTPSConnection(self._host, self._port, timeout=_TIMEOUT, context=self._tls_context)
            else:
                conn = http.client.HTTPConnection(self._host, self._port, timeout=_TIMEOUT)
            with closing(conn):
                deadline = time.monotonic() + _TIMEOUT
                conn.request("GET" if data is None else "POST", path, body=data, headers=headers)
                with conn.getresponse() as res:
                    if res.status == 401:
                        raise Failure("AUTH_REQUIRED")
                    _require(res.status == 200)
                    length = res.getheader("Content-Length")
                    _require(length is None or re.fullmatch(r"[0-9]{1,10}", length) and int(length) <= MAX_BODY)
                    raw = bytearray()
                    while True:
                        _require(time.monotonic() < deadline)
                        part = res.read1(min(65536, MAX_BODY + 1 - len(raw)))
                        if not part:
                            break
                        raw.extend(part)
                        _require(len(raw) <= MAX_BODY)
                    _require(length is None or len(raw) == int(length))
                    incoming = res.headers.get_all("Set-Cookie", [])
            envelope = _json(bytes(raw))
            _require(isinstance(envelope, dict) and type(envelope.get("code")) is int)
            code = envelope["code"]
            if code in (100, 401) or code == 404 and envelope.get("reason") in ("未登录", "not authenticated"):
                raise Failure("AUTH_REQUIRED")
            _require(code == 0 and "payload" in envelope)
            self._cookies.receive(incoming, path)
            return envelope["payload"]
        except (OSError, ValueError, OverflowError, RecursionError, http.client.HTTPException):
            raise Failure("REQUEST_ERROR") from None

    def redirect(self, path, headers=None):
        """One same-origin GET that returns the redirection target instead of following it."""
        _require(isinstance(path, str) and path.startswith("/") and not path.startswith("//") and "#" not in path
                 and "\\" not in path and path.isascii() and path.isprintable() and len(path) <= 8192)
        extra = {k: v for k, v in (headers or {}).items()}
        _require(all(isinstance(k, str) and isinstance(v, str) and _opaque(v) for k, v in extra.items())
                 and not {"host", "cookie", "content-length"} & {k.lower() for k in extra})
        hdrs = {"Accept": "application/json, text/plain, */*", **extra}
        cookie = self._cookies.header(urlsplit(path).path)
        if cookie:
            hdrs["Cookie"] = cookie
        try:
            conn = (http.client.HTTPSConnection(self._host, self._port, timeout=_TIMEOUT, context=self._tls_context)
                    if self.origin == ORIGIN else http.client.HTTPConnection(self._host, self._port, timeout=_TIMEOUT))
            with closing(conn):
                conn.request("GET", path, headers=hdrs)
                with conn.getresponse() as res:
                    status = res.status
                    location = res.getheader("Location")
                    incoming = res.headers.get_all("Set-Cookie", [])
                    res.read(65536)
                self._cookies.receive(incoming, urlsplit(path).path)
            return status, location
        except (OSError, ValueError, OverflowError, http.client.HTTPException):
            raise Failure("REQUEST_ERROR") from None

    def start(self):
        qr = self._request("/generatefsqr")
        _require(isinstance(qr, dict) and _opaque(qr.get("instance")) and _opaque(qr.get("url")))
        url = qr["url"]
        try:
            parts = urlsplit(url)
            _require(parts.scheme == "https" and parts.netloc.lower() in ("open.feishu.cn", "open.feishu.cn:443")
                     and parts.path == "/open-apis/authen/v1/index" and "#" not in url and "\\" not in url)
            _require(";" not in parts.query and not re.search(r"%(?![0-9a-fA-F]{2})", parts.query))
            params = parse_qsl(parts.query, keep_blank_values=True, strict_parsing=True, errors="strict", max_num_fields=32)
            callbacks = [value for name, value in params if name == "redirect_uri"]
            _require(len(callbacks) == 1 and _opaque(callbacks[0]))
            value = callbacks[0]
            _require("\\" not in value and "#" not in value and not re.search(r"%(?:0[0-9a-f]|1[0-9a-f]|7f|5c)", value, re.I))
            callback = urlsplit(value)
            host = urlsplit(ORIGIN).netloc
            _require(callback.scheme == "https" and callback.netloc.lower() in (host, host + ":443"))
        except ValueError:
            raise Failure("REQUEST_ERROR") from None
        return url, qr["instance"]

    def poll(self, instance):
        _require(_opaque(instance))
        state = self._request("/checkfsscan", {"instance": instance})
        _require(_opaque(state))
        if state == "scanned" or state.startswith("init:"):
            return None
        grant = state.removeprefix("finished:")
        _require(grant != state and len(grant) >= 7)
        return grant

    def exchange(self, grant, visitor):
        _require(_opaque(grant) and _opaque(visitor))
        record = self._request("/loginbyfsscan", {"r": grant, "visitor": visitor, "hash": ""})
        _require(isinstance(record, dict) and _opaque(record.get("oauth_token")))
        return _username(record), record["oauth_token"]

    def identity(self, token):
        _require(_opaque(token))
        record = self._request("/userinfo", token=token)
        _require(isinstance(record, dict))
        user, rotated = _username(record), record.get("oauth_token")
        _require(user and (rotated is None or rotated == "" or _opaque(rotated)))
        return user, rotated or None