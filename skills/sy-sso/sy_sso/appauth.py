"""Application HTTP session on top of a verified login: one connection per request, no redirects."""

import base64
import hashlib
import http.client
import io
import json
import re
import secrets
import time
from functools import cached_property
from urllib.parse import urlencode, urlsplit

from .bridge import redact
from .common import Failure, _require, tls_context
from .protocol import _Cookies


MAX_BODY = 8 << 20
TIMEOUT = 10
WS_PATH = "/api/webshell/pod"
WS_PARAMS = frozenset(("cluster", "namespace", "pod", "container", "entrypoint"))
WS_REQUIRED = frozenset(("cluster", "namespace", "pod", "container"))
WS_POD = re.compile(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?")
WS_CONTAINER = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?")
WS_FIELD = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
WS_HEAD_LIMIT = 64 << 10


def _text(value, limit):
    return isinstance(value, str) and 0 < len(value) <= limit and value.isprintable() and "\r" not in value and "\n" not in value


def _origin(origin):
    _require(isinstance(origin, str) and re.fullmatch(r"https://[a-z0-9.-]+(?::[0-9]{1,5})?|http://127\.0\.0\.1:[0-9]{1,5}", origin),
             "CONFIG_ERROR")
    return origin


class AppSession:
    def __init__(self, origin, *, entry_path, cookies=(), app_cookies=(), user=""):
        self._origin = _origin(origin)
        self._parts = urlsplit(self._origin)
        self._entry_path = entry_path
        self._cookies = _Cookies(self._origin, self._parts.hostname, list(cookies))
        self._allowed = frozenset(app_cookies)
        self._user = user
        self._cookie_values = {row["value"] for row in self._cookies.snapshot() if row["value"]}

    @property
    def origin(self):
        return self._origin

    @property
    def user(self):
        return self._user

    @user.setter
    def user(self, value):
        _require(_text(value, 1024) and value.strip(), "LOCAL_ERROR")
        self._user = value

    def cookies(self):
        return self._cookies.snapshot()

    def has_cookies(self, *names):
        rows = {row["name"] for row in self._cookies.snapshot()}
        return all(name in rows for name in names)

    @cached_property
    def _tls(self):
        return tls_context()

    def _connect(self):
        if self._parts.scheme == "https":
            return http.client.HTTPSConnection(self._parts.hostname, self._parts.port or 443, timeout=TIMEOUT, context=self._tls)
        return http.client.HTTPConnection(self._parts.hostname, self._parts.port, timeout=TIMEOUT)

    def _target(self, path, params):
        _require(isinstance(path, str) and path.startswith("/") and not path.startswith("//") and len(path) <= 8192
                 and path.isascii() and path.isprintable() and "#" not in path and "\\" not in path
                 and not re.search(r"%(?![0-9a-fA-F]{2})", path), "INVALID_INPUT")
        if not params:
            return path
        _require(isinstance(params, dict) and len(params) <= 64, "INVALID_INPUT")
        pairs = []
        for key, value in params.items():
            _require(_text(key, 256) and isinstance(value, (str, int)) and not isinstance(value, bool), "INVALID_INPUT")
            pairs.append((key, str(value)))
        return path + "?" + urlencode(pairs)

    def _headers(self, target, body_type, extra):
        headers = {"Accept": "application/json, text/plain, */*", "Referer": self._origin + self._entry_path}
        if body_type:
            headers["Content-Type"] = body_type
            headers["Origin"] = self._origin
        cookie = self._cookies.header(urlsplit(target).path)
        if cookie:
            headers["Cookie"] = cookie
        for name, value in (extra or {}).items():
            _require(_text(name, 128) and _text(value, 8192) and name.lower() not in ("host", "cookie", "content-length", "transfer-encoding"), "INVALID_INPUT")
            headers[name] = value
        return headers

    def _exchange(self, method, target, body, headers):
        conn = self._connect()
        try:
            conn.request(method, target, body=body, headers=headers)
            res = conn.getresponse()
            status = res.status
            incoming = [line for line in res.headers.get_all("Set-Cookie", [])]
            if status != 200:
                res.read(65536)
                return status, b"", incoming
            length = res.getheader("Content-Length")
            _require(length is None or re.fullmatch(r"[0-9]{1,10}", length) and int(length) <= MAX_BODY)
            deadline = time.monotonic() + TIMEOUT
            raw = bytearray()
            while True:
                _require(time.monotonic() < deadline)
                part = res.read1(min(65536, MAX_BODY + 1 - len(raw)))
                if not part:
                    break
                raw.extend(part)
                _require(len(raw) <= MAX_BODY)
            _require(length is None or len(raw) == int(length))
            return status, bytes(raw), incoming
        finally:
            conn.close()

    def request(self, method, path, *, params=None, body=None, content_type=None, headers=None):
        _require(method in ("GET", "POST"), "INVALID_INPUT")
        target = self._target(path, params)
        try:
            status, raw, incoming = self._exchange(method, target, body, self._headers(target, content_type, headers))
        except Failure:
            raise
        except (OSError, ValueError, OverflowError, http.client.HTTPException):
            raise Failure("REQUEST_ERROR") from None
        # 401 and redirects mean the session is gone; 403 is the service refusing this caller, which the
        # reference keeps apart (wharf/response.go:24-32) so a write can tell "rejected" from "log in again".
        if status == 403:
            raise Failure("PERMISSION_DENIED")
        if status == 401 or 300 <= status < 400:
            raise Failure("AUTH_REQUIRED")
        _require(status == 200)
        self._receive_cookies(incoming, urlsplit(target).path)
        return raw

    def _receive_cookies(self, incoming, path):
        allowed = [line for line in incoming if line.partition(";")[0].partition("=")[0].strip() in self._allowed]
        if allowed:
            self._cookies.receive(allowed, path)
            self._cookie_values.update(row["value"] for row in self._cookies.snapshot() if row["value"])

    def get(self, path, *, params=None, headers=None):
        return self.request("GET", path, params=params, headers=headers)

    def post_json(self, path, body, *, headers=None):
        _require(isinstance(body, dict) and len(body) <= 256, "INVALID_INPUT")
        try:
            data = json.dumps(body, separators=(",", ":"), allow_nan=False).encode("utf-8")
        except (TypeError, ValueError):
            raise Failure("INVALID_INPUT") from None
        return self.request("POST", path, body=data, content_type="application/json", headers=headers)

    def post_multipart(self, path, fields, files):
        _require(isinstance(fields, dict) and isinstance(files, (list, tuple)) and len(fields) + len(files) <= 256, "INVALID_INPUT")
        boundary = "sy-sso-" + secrets.token_hex(16)
        out = bytearray()

        def part(header, payload):
            out.extend(b"--" + boundary.encode() + b"\r\nContent-Disposition: form-data; " + header + b"\r\n\r\n" + payload + b"\r\n")

        for key in sorted(fields):
            value = fields[key]
            _require(_text(key, 256) and '"' not in key and isinstance(value, str), "INVALID_INPUT")
            part(('name="' + key + '"').encode(), value.encode("utf-8"))
        for field, name, data in files:
            _require(_text(field, 256) and '"' not in field and _text(name, 256) and '"' not in name
                     and isinstance(data, (bytes, bytearray)) and len(data) <= MAX_BODY, "INVALID_INPUT")
            out.extend(b"--" + boundary.encode() + b"\r\nContent-Disposition: form-data; "
                       + ('name="' + field + '"; filename="' + name + '"').encode()
                       + b"\r\nContent-Type: application/octet-stream\r\n\r\n" + bytes(data) + b"\r\n")
        out.extend(b"--" + boundary.encode() + b"--\r\n")
        return self.request("POST", path, body=bytes(out), content_type="multipart/form-data; boundary=" + boundary)

    def websocket(self, path, *, params, timeout):
        _require(isinstance(timeout, (int, float)) and not isinstance(timeout, bool) and 0 < timeout <= 3600, "INVALID_INPUT")
        _require(path == WS_PATH, "UNSUPPORTED")
        _require(isinstance(params, dict) and set(params) <= WS_PARAMS and WS_REQUIRED <= set(params), "INVALID_INPUT")
        for key, value in params.items():
            pattern = {"pod": WS_POD, "container": WS_CONTAINER}.get(key, WS_FIELD)
            _require(isinstance(value, str) and ".." not in value and len(value) <= (253 if key == "pod" else 63) and pattern.fullmatch(value), "INVALID_INPUT")
        try:
            import websocket
        except ImportError:
            raise Failure("DEPENDENCY_MISSING") from None
        return Socket(*self._upgrade(path, params, timeout), websocket_factory=websocket.WebSocket)

    def _upgrade(self, path, params, timeout):
        target = self._target(path, params)
        key = base64.b64encode(secrets.token_bytes(16)).decode()
        headers = self._headers(target, None, {"Upgrade": "websocket", "Connection": "Upgrade", "Sec-WebSocket-Key": key,
                                               "Sec-WebSocket-Version": "13"})
        headers["Origin"] = self._origin
        conn = self._connect()
        try:
            conn.request("GET", target, headers=headers)
            # The response head is read off the raw socket: http.client's buffered reader would swallow frames
            # the server sends right after the 101, and they must reach the frame parser instead.
            raw = conn.sock
            buffered = bytearray()
            deadline = time.monotonic() + TIMEOUT
            while b"\r\n\r\n" not in buffered:
                _require(time.monotonic() < deadline and len(buffered) <= WS_HEAD_LIMIT, "REQUEST_ERROR")
                chunk = raw.recv(4096)
                _require(chunk, "REQUEST_ERROR")
                buffered.extend(chunk)
            head, _, pending = bytes(buffered).partition(b"\r\n\r\n")
            status_line, _, fields = head.partition(b"\r\n")
            matched = re.fullmatch(rb"HTTP/1\.[01] ([0-9]{3})(?: .*)?", status_line)
            _require(matched and len(head) <= WS_HEAD_LIMIT, "REQUEST_ERROR")
            status = int(matched.group(1))
            if status != 101:
                conn.close()
                if status in (401, 403) or 300 <= status < 400:
                    raise Failure("AUTH_REQUIRED")
                raise Failure("REQUEST_ERROR")
            message = http.client.parse_headers(io.BytesIO(fields + b"\r\n\r\n"))
            accept = message.get("Sec-WebSocket-Accept")
            expected = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
            if accept != expected or (message.get("Upgrade") or "").lower() != "websocket":
                conn.close()
                raise Failure("REQUEST_ERROR")
            incoming = message.get_all("Set-Cookie", [])
            conn.sock = None
        except Failure:
            conn.close()
            raise
        except (OSError, ValueError, http.client.HTTPException):
            conn.close()
            raise Failure("REQUEST_ERROR") from None
        self._receive_cookies(incoming, path)
        return raw, timeout, pending

    def identity_guard(self, expected_user):
        _require(isinstance(expected_user, str) and expected_user.strip(), "INVALID_INPUT")
        if self._user != expected_user:
            raise Failure("IDENTITY_MISMATCH")

    def cookie_values(self):
        """Cookie values seen during this command, including cookies subsequently rotated."""
        return sorted(self._cookie_values)

    def redact(self, value):
        return redact(value, self.cookie_values())


class Socket:
    """Frame layer over the upgraded connection; the terminal protocol is the caller's business."""

    def __init__(self, raw, timeout, pending, *, websocket_factory):
        self._ws = websocket_factory()
        self._ws.sock = raw
        self._ws.settimeout(timeout)
        if pending:
            # websocket-client's frame_buffer consumes recv_buffer before reading the socket.
            self._ws.frame_buffer.recv_buffer.append(bytes(pending))

    def fileno(self):
        """The underlying connection's descriptor, so callers can select() on it alongside stdin."""
        raw = self._ws.sock
        if raw is None or raw.fileno() is None:
            raise Failure("REQUEST_ERROR")
        return raw.fileno()

    @property
    def readable(self):
        """True once a whole frame is buffered locally; select() on fileno() only sees the socket."""
        frames = getattr(self._ws, "frame_buffer", None)
        raw = self._ws.sock
        pending = getattr(raw, "pending", None)
        return bool(getattr(frames, "recv_buffer", None) or (callable(pending) and pending()))

    def read(self):
        try:
            return self._ws.recv()
        except Exception:
            raise Failure("REQUEST_ERROR") from None

    def write(self, data):
        try:
            self._ws.send_binary(data) if isinstance(data, (bytes, bytearray)) else self._ws.send_text(data)
        except Exception:
            raise Failure("REQUEST_ERROR") from None

    def close(self):
        try:
            self._ws.close()
        except Exception:
            pass
