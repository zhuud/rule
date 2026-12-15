"""Security-gateway transport and authorization shared by PM and SQLQuery (reference internal/secgate/client.go)."""

import http.client
import json
import re
from urllib.parse import unquote, urljoin

from .common import CALLBACK, Failure, MAX_BODY, _count, _envelope, _parts, _query, _require, _same_origin, _single, _url, tls_context
from .protocol import _Cookies as _Jar, _opaque


ACCOUNT = re.compile(r"[^,\s]{1,128}")
_TITLE = re.compile(r"(?is)<title\b[^>]*>(.*?)</title>")
_PASSWORD = re.compile(r"(?is)<input\b[^>]*type\s*=\s*(?:\"password\"|'password'|password(?:\s|>))")
_LENGTH = re.compile(r"[0-9]{1,10}")


def _redirect_to(url, base, path):
    _require(_same_origin(base, url) and _parts(url).path == path and not _parts(url).query, "REQUEST_ERROR")


def _gateway_data(raw):
    code, data = _envelope(raw, "errorCode", "responseData")
    _require(code == 0, "REQUEST_ERROR")
    return data


def account(spec, raw):
    """The application's own identity answer -> verified account ("" for page systems); AUTH_REQUIRED when logged out."""
    verify = spec["verify"]
    if verify.get("html"):
        text = raw.decode("utf-8", "replace")
        title = _TITLE.search(text)
        _require(title, "REQUEST_ERROR")
        name = " ".join(title[1].split())
        _require(name and "login" not in name.lower() and "登录" not in name and not _PASSWORD.search(text), "AUTH_REQUIRED")
        _require(len(name) <= 256 and ACCOUNT.fullmatch(name), "REQUEST_ERROR")
        return name if verify.get("user") == "title" else None
    code, data = _envelope(raw, *verify.get("envelope", ("code", "data")))
    # 401/403 are the reference's unauthenticated codes; PM also answers a fresh, unauthenticated session with
    # business code 302 and no data (observed 2026-12-05). Only that exact shape is "please log in"; any 302 that
    # carries data stays a protocol error so a real business failure is never mistaken for a logged-out session.
    # A system may declare codes that mean "refused"; they stay apart from "logged out" (wharf/response.go).
    if code in verify.get("denied_codes", ()):
        raise Failure("PERMISSION_DENIED")
    if code in (401, 403) or (code in verify.get("auth_codes", ()) and data is None):
        raise Failure("AUTH_REQUIRED")
    _require(code == 0 and data is not None, "REQUEST_ERROR")
    for key in verify["pointer"]:
        _require(isinstance(data, dict) and key in data, "REQUEST_ERROR")
        data = data[key]
    _require(isinstance(data, str) and ACCOUNT.fullmatch(data), "REQUEST_ERROR")
    return data


class _Http:
    """Cookie-scoped HTTP to one origin: a fresh connection per request, redirects returned, never followed.

    Only `managed` cookie names are persisted; `auth` names are additionally normalised to host-only Secure "/".
    `referer` is carried by application requests only: the reference sends none to the gateway (client.go:272-274).
    """

    def __init__(self, origin, cookies=(), *, managed=None, auth=(), referer=None):
        self.origin = origin
        p = _parts(origin)
        _require(p.scheme in ("http", "https") and p.hostname and not p.path and not p.query and not p.fragment, "LOCAL_ERROR")
        self._host, self._port, self._secure = p.hostname, p.port or (443 if p.scheme == "https" else 80), p.scheme == "https"
        self._managed, self._auth, self.tls = managed, frozenset(auth), p.scheme == "https"
        self._cookies = _Jar(origin, p.hostname, list(cookies), managed=managed, auth=self._auth)
        self._referer = referer
        self._tls = None

    def cookies(self):
        return self._cookies.snapshot()

    def managed(self):
        return self._cookies.managed_snapshot()

    def restore(self, cookies):
        self._cookies = _Jar(self.origin, self._host, list(cookies), managed=self._managed, auth=self._auth)

    def _connect(self):
        if self._secure:
            if self._tls is None:
                self._tls = tls_context()
            return http.client.HTTPSConnection(self._host, self._port, timeout=10, context=self._tls)
        _require(self._host == "127.0.0.1", "LOCAL_ERROR")
        return http.client.HTTPConnection(self._host, self._port, timeout=10)

    def _target(self, target):
        _require(isinstance(target, str) and target.isascii() and target.isprintable() and len(target) <= 8192
                 and "#" not in target and "\\" not in target, "REQUEST_ERROR")
        if target.startswith("/"):
            _require(not target.startswith("//"), "REQUEST_ERROR")
            return target
        _require(_same_origin(self.origin, target), "REQUEST_ERROR")
        p = _parts(target)
        return (p.path or "/") + ("?" + p.query if p.query else "")

    def step(self, method, target, *, json_body=None, headers=None):
        target = self._target(target)
        hdrs = {"Accept": "application/json, text/plain, */*"}
        if self._referer:
            hdrs["Referer"] = self._referer
        data = None
        if json_body is not None:
            hdrs["Content-Type"], hdrs["Origin"] = "application/json", self.origin
            data = json.dumps(json_body, separators=(",", ":")).encode("utf-8")
        cookie = self._cookies.header(_parts(target).path)
        if cookie:
            hdrs["Cookie"] = cookie
        for name, value in (headers or {}).items():
            _require(_opaque(name) and _opaque(value) and name.lower() not in ("host", "cookie", "content-length"), "REQUEST_ERROR")
            hdrs[name] = value
        conn = self._connect()
        try:
            try:
                conn.request(method, target, body=data, headers=hdrs)
                res = conn.getresponse()
                # Resolve a relative Location against the request target, as Go's resp.Location() does
                # (client.go:399); the real services answer some hops with a bare path such as "/login/".
                status = res.status
                location = urljoin(self.origin + target, res.getheader("Location")) if res.getheader("Location") else None
                incoming = res.headers.get_all("Set-Cookie", [])
                if status != 200:
                    res.read(65536)
                    self._cookies.receive(incoming, _parts(target).path)
                    return status, location, b""
                length = res.getheader("Content-Length")
                _require(length is None or _LENGTH.fullmatch(length) and int(length) <= MAX_BODY)
                raw = bytearray()
                while True:
                    part = res.read1(min(65536, MAX_BODY + 1 - len(raw)))
                    if not part:
                        break
                    raw.extend(part)
                    _require(len(raw) <= MAX_BODY)
                _require(length is None or len(raw) == int(length))
            finally:
                conn.close()
        except Failure:
            raise
        except (OSError, ValueError, OverflowError, http.client.HTTPException):
            raise Failure("REQUEST_ERROR") from None
        self._cookies.receive(incoming, _parts(target).path)
        return status, location, bytes(raw)

    def get(self, target, **kwargs):
        return self.step("GET", target, **kwargs)

    def post_json(self, target, payload, **kwargs):
        return self.step("POST", target, json_body=payload, **kwargs)

    def redirect(self, target, **kwargs):
        status, location, _ = self.get(target, **kwargs)
        _require(status in (302, 303) and isinstance(location, str) and location, "REQUEST_ERROR")
        return location


class _Gateway:
    """Security-gateway authorization shared by PM and SQLQuery (reference internal/secgate/client.go:407-561)."""

    def __init__(self, system, spec, app, gateway):
        self.spec = spec
        self.app, self.gateway = app, gateway
        self.base, self.gw = app.origin, gateway.origin
        self.entry = _url(self.base, spec["entry_path"])
        self.callback = _url(self.base, spec["callback_path"])

    def begin(self):
        authorize = self.app.redirect(self.spec["entry_path"])
        p = _parts(authorize)
        _require(_same_origin(self.gw, authorize) and p.path == "/api/g/sso/login/api/authorize", "REQUEST_ERROR")
        pairs = _query(authorize)
        _require(_single(pairs, "redirect_uri") == self.callback and _single(pairs, "response_type") == "code"
                 and _single(pairs, "state") == self.entry, "REQUEST_ERROR")
        return_state = _single(pairs, "state")
        nxt = self.gateway.redirect(authorize)
        p = _parts(nxt)
        # A direct callback carries the one-time code in its query; the reference checks only origin, path and
        # the absence of user info/fragment (client.go:424-428), never an empty query.
        if _same_origin(self.base, nxt) and p.path == CALLBACK and not p.fragment:
            return {"callback": nxt, "return_state": return_state}
        system = p.path == "/api/g/sso/login/system"
        _require(_same_origin(self.gw, nxt) and (p.path == "/sso/login" or system), "REQUEST_ERROR")
        pairs = _query(nxt)
        state = _single(pairs, "state")
        # The gateway double-encodes from_uri (observed: %2F_%2Fauth%2Fcallback); decode once before comparing,
        # as the reference does (client.go:438). Malformed escapes fail the check rather than raising.
        try:
            from_uri = unquote(_single(pairs, "from_uri") or "")
        except Exception:
            raise Failure("REQUEST_ERROR") from None
        _require(_single(pairs, "from_host") == _parts(self.base).netloc and _count(pairs, "from_uri") == 1
                 and from_uri == self.spec["callback_path"] and state, "REQUEST_ERROR")
        if not system:
            status, _, _ = self.gateway.get(nxt)
            _require(status == 200, "REQUEST_ERROR")
        return {"state": state, "return_state": return_state}

    def logged_in(self):
        status, _, raw = self.gateway.get("/api/g/sso/login/success")
        if status in (401, 403):
            return False
        _require(status == 200, "REQUEST_ERROR")
        code, data = _envelope(raw, "errorCode", "responseData")
        _require(code in (0, 401, 403), "REQUEST_ERROR")
        if code != 0 or data is False:
            return False
        _require(isinstance(data, dict) and type(data.get("result")) is bool, "REQUEST_ERROR")
        return data["result"]

    def generate_qr(self):
        status, _, raw = self.gateway.post_json("/api/g/sso/login/fsqr", {})
        _require(status == 200, "REQUEST_ERROR")
        qr = _gateway_data(raw)
        _require(isinstance(qr, dict) and _opaque(qr.get("state"))
                 and type(qr.get("expire_second")) is int and qr["expire_second"] > 0, "REQUEST_ERROR")
        url = qr.get("url")
        _require(isinstance(url, str) and len(url) <= 4096 and "#" not in url and "\\" not in url, "REQUEST_ERROR")
        p = _parts(url)
        _require(p.scheme == "https" and p.netloc == "open.feishu.cn" and p.path == "/open-apis/authen/v1/index", "REQUEST_ERROR")
        pairs = _query(url)
        _require(_single(pairs, "redirect_uri") == _url(self.gw, "/api/g/sso/fscallback")
                 and _single(pairs, "state") == qr["state"], "REQUEST_ERROR")
        return url, qr["state"], qr["expire_second"]

    def poll(self, state):
        status, _, raw = self.gateway.post_json("/api/g/sso/login/fsscan", {"state": state})
        _require(status == 200, "REQUEST_ERROR")
        data = _gateway_data(raw)
        _require(isinstance(data, dict) and type(data.get("ok")) is bool and type(data.get("wait")) is bool, "REQUEST_ERROR")
        return "ok" if data["ok"] else "wait" if data["wait"] else "expired"

    def exchange(self, login):
        callback = login.get("callback") or self.gateway.redirect(_url(self.gw, "/api/g/sso/login/system", {
            "from_host": _parts(self.base).netloc, "from_uri": self.spec["callback_path"], "state": login["state"], "hash": ""}))
        pairs = _query(callback)
        state = _single(pairs, "state")
        _require(_same_origin(self.base, callback) and _parts(callback).path == self.spec["callback_path"]
                 and (_count(pairs, "state") == 0 or state == login["return_state"])
                 and _single(pairs, "code") and _count(pairs, "code") == 1 and _count(pairs, "error") == 0, "REQUEST_ERROR")
        _redirect_to(self.app.redirect(callback), self.base, self.spec["entry_path"])

    def snapshot(self):
        """The gateway session: only sy_sso_token, host-only, Secure, Path "/" (gateway.go:24-73)."""
        rows = [r for r in self.gateway.managed() if r["name"] == "sy_sso_token" and r["value"]]
        secure = self.gateway.tls
        _require(len(rows) == 1 and rows[0]["domain"] is None and rows[0]["path"] == "/"
                 and (rows[0]["secure"] or not secure), "AUTH_REQUIRED")
        return {"version": 1, "origin": self.gw, "cookies": [rows[0]]}

    def bootstrap(self):
        """Applications that open their session through an internal redirect chain right after the gateway callback.

        Mirrors the reference SQLQuery Verify (sqlquery/client.go:62-153): the entry page is read first and the chain
        GET /login/ -> 302 /authenticate?token=... -> (301 /authenticate/ with the same token) -> 302 landing runs only
        when that page bounces to /login/. Only same-origin hops whose single query parameter is the bootstrap token
        are followed; absent from the registry when the callback alone is enough.
        """
        spec = self.spec.get("bootstrap")
        if not spec:
            return
        status, entry, _ = self.app.step("GET", self.entry)
        if status == 200:
            return
        p = _parts(entry) if isinstance(entry, str) else None
        _require(status == 302 and p is not None and _same_origin(self.base, entry)
                 and p.path == spec["login_path"] and not p.query, "AUTH_REQUIRED")
        status, location, _ = self.app.step("GET", entry)
        _require(status == 302 and isinstance(location, str), "AUTH_REQUIRED")
        auth_url = location
        p = _parts(auth_url)
        _require(_same_origin(self.base, auth_url) and p.path in spec["auth_path"], "REQUEST_ERROR")
        pairs = _query(auth_url)
        _require(len(pairs) == 1 and pairs[0][0] == spec["param"] and pairs[0][1], "REQUEST_ERROR")
        token = pairs[0][1]
        status, nxt, _ = self.app.step("GET", auth_url)
        # /authenticate normalises to /authenticate/ (301) keeping the same token; follow that one hop only.
        if p.path == spec["auth_path"][0]:
            q = _parts(nxt) if isinstance(nxt, str) else None
            _require(status == 301 and q is not None and q.path == spec["auth_path"][1]
                     and _same_origin(self.base, nxt) and _single(_query(nxt), spec["param"]) == token
                     and len(_query(nxt)) == 1, "REQUEST_ERROR")
            status, nxt, _ = self.app.step("GET", nxt)
        q = _parts(nxt) if isinstance(nxt, str) else None
        _require(status == 302 and q is not None and _same_origin(self.base, nxt) and q.path in spec["landing"]
                 and not q.query, "REQUEST_ERROR")
