"""离线测试支撑：回环假 Lite 与假安全网关，加上只依赖标准库的假 sy-sso。"""

import sys
import textwrap
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

ROOT = Path(__file__).resolve().parents[1]
SSO_ROOT = ROOT.parent / "sy-sso"
for _path in (str(ROOT), str(SSO_ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

REDIRECTS = (301, 302, 303, 307, 308)
GATEWAY_TOKEN = "gateway-fixture-token"
APP_TOKEN = "app-fixture-token"
APP_GATE = "app-fixture-gate"
ONCE_TOKEN = "once-fixture-token"
CLIENT_ID = "lite_sy_soyoung_com"
FIXTURE_SECRETS = (GATEWAY_TOKEN, APP_TOKEN, APP_GATE, ONCE_TOKEN, "code-fixture")

PAGE = ("<!doctype html>\n<html lang=\"zh-CN\">\n<head>\n<meta charset=\"UTF-8\">\n"
        "<title>\u539f\u578b v1.0</title>\n<link rel=\"stylesheet\" href=\"./styles.css?v=fixture\">\n</head>\n"
        "<body>\n<script src=\"./app.js?v=fixture\"></script>\n</body>\n</html>\n").encode("utf-8")
APP_JS = b"/* fixture */\nconst D = window.PKDATA;\n"
STYLES = b"body{margin:0}\n"
NOT_FOUND = b"<html><head><title>404 Not Found</title></head><body>404</body></html>\n"

FAKE_COMMON = "class Failure(Exception):\n    def __init__(self, code):\n        super().__init__(code)\n        self.code = code\n"

FAKE_AUTH = textwrap.dedent("""
    import os
    from . import common

    SYSTEMS = ("pm", "sqlquery", "wharf")

    class FakeSession:
        origin = "https://app.example.invalid"
        user = "fixture-user"

        def cookies(self):
            token = os.environ.get("SY_LITE_FIXTURE_GATEWAY")
            if not token:
                return []
            return [{"name": "sy_sso_token", "value": token, "path": "/", "expires": None}]

        def cookie_values(self):
            return [row["value"] for row in self.cookies()]

    def app_session(system):
        if system not in SYSTEMS:
            raise common.Failure("INVALID_INPUT")
        return FakeSession()

    def status(system):
        return {"ok": True, "code": "AUTHENTICATED", "system": system, "user": "fixture-user"}

    def login(system, *, interactive=True):
        raise common.Failure("AUTH_REQUIRED")
""")


def write_fake_sso(home):
    """假 sy-sso：bridge 与 store 用真实实现，auth 只提供公开接口的合成数据。"""
    package = Path(home) / "sy_sso"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "common.py").write_text(FAKE_COMMON)
    for name in ("bridge.py", "store.py"):
        (package / name).write_text((SSO_ROOT / "sy_sso" / name).read_text())
    (package / "auth.py").write_text(FAKE_AUTH)
    return Path(home)


def cookie_map(header):
    out = {}
    for part in (header or "").split(";"):
        name, _, value = part.partition("=")
        out[name.strip()] = value.strip()
    return out


class FakeLite:
    """回环假 Lite 与假安全网关：只有合成数据，不访问公司网络。"""

    def __init__(self, *, gateway_logged_in=True, malformed_callback=False):
        self.gateway_logged_in = gateway_logged_in
        self.malformed_callback = malformed_callback
        self.app_origin = self.gateway_origin = None
        self.app_calls = []
        self.gateway_calls = []
        self.issued = set()
        self.pending_entry = "/"
        self.counter = 0
        self.down = False

    def start(self):
        self.app = ThreadingHTTPServer(("127.0.0.1", 0), self._app_handler())
        self.gateway = ThreadingHTTPServer(("127.0.0.1", 0), self._gateway_handler())
        self.app_origin = "http://127.0.0.1:%d" % self.app.server_port
        self.gateway_origin = "http://127.0.0.1:%d" % self.gateway.server_port
        for server in (self.app, self.gateway):
            threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        return self

    def stop(self):
        for server in (self.app, self.gateway):
            server.shutdown()
            server.server_close()

    def gateway_paths(self):
        return [call.split("?")[0] for call in self.gateway_calls]

    def _reply(self, handler, status, body=b"", content_type="text/html; charset=utf-8", cookies=(), location=None):
        handler.send_response(status)
        for cookie in cookies:
            handler.send_header("Set-Cookie", cookie)
        if location is not None:
            handler.send_header("Location", location)
        if status not in REDIRECTS:
            handler.send_header("Content-Type", content_type)
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        if body:
            handler.wfile.write(body)

    def _authorize_url(self, entry):
        return self.gateway_origin + "/api/g/sso/login/api/authorize?" + urlencode({
            "redirect_uri": self.app_origin + "/_/auth/callback", "score": "read",
            "state": self.app_origin + entry, "response_type": "code", "client_id": CLIENT_ID})

    def _app_handler(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                outer.app_calls.append(self.path)
                url = urlsplit(self.path)
                query = parse_qs(url.query)
                cookies = cookie_map(self.headers.get("Cookie"))
                logged = cookies.get("sy_sso_token") == APP_TOKEN and cookies.get("secgate_token") == APP_GATE
                if url.path == "/_/auth/callback":
                    codes = query.get("code", [])
                    if len(codes) != 1 or codes[0] not in outer.issued:
                        outer._reply(self, 400, b"bad code")
                        return
                    landing = query.get("redirect_uri", ["/"])[0]
                    if not landing.startswith(outer.app_origin):
                        landing = "/"
                    outer._reply(self, 302, cookies=(
                        "sy_sso_token=%s; Path=/; HttpOnly" % APP_TOKEN,
                        "secgate_token=%s; Path=/; HttpOnly" % APP_GATE), location=landing)
                    return
                if not logged:
                    outer._reply(self, 302, location=outer._authorize_url(self.path))
                    return
                if outer.down:
                    outer._reply(self, 503, b"down")
                    return
                if url.path == "/proto/page.html":
                    outer._reply(self, 200, PAGE)
                elif url.path == "/proto/app.js":
                    outer._reply(self, 200, APP_JS, "application/javascript; charset=utf-8")
                elif url.path == "/proto/styles.css":
                    outer._reply(self, 200, STYLES, "text/css; charset=utf-8")
                elif url.path == "/loop":
                    outer._reply(self, 302, location="/proto/page.html")
                elif url.path == "/elsewhere":
                    outer._reply(self, 302, location="http://127.0.0.1:9/other")
                else:
                    outer._reply(self, 404, NOT_FOUND)

        return Handler

    def _gateway_handler(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                outer.gateway_calls.append(self.path)
                url = urlsplit(self.path)
                query = parse_qs(url.query)
                logged = (cookie_map(self.headers.get("Cookie")).get("sy_sso_token") == GATEWAY_TOKEN
                          and outer.gateway_logged_in)
                if url.path == "/api/g/sso/login/api/authorize":
                    if (query.get("redirect_uri") != [outer.app_origin + "/_/auth/callback"]
                            or query.get("response_type") != ["code"] or query.get("client_id") != [CLIENT_ID]
                            or not query.get("state")):
                        outer._reply(self, 400, b"bad authorize")
                        return
                    outer.pending_entry = query["state"][0]
                    if logged:
                        outer._reply(self, 302, location=outer.gateway_origin + "/api/g/sso/login/system?" + urlencode({
                            "from_host": urlsplit(outer.app_origin).netloc, "from_uri": "%252F_%252Fauth%252Fcallback",
                            "state": "gateway-state"}))
                    else:
                        outer._reply(self, 302, location=outer.gateway_origin + "/sso/login?" + urlencode({
                            "from_host": urlsplit(outer.app_origin).netloc, "from_uri": "/_/auth/callback",
                            "state": "scan-state"}))
                    return
                if url.path == "/api/g/sso/login/system":
                    if not logged:
                        outer._reply(self, 401)
                        return
                    outer.counter += 1
                    code = "code-fixture-%d" % outer.counter
                    outer.issued.add(code)
                    params = [("redirect_uri", outer.pending_entry), ("once_token", ONCE_TOKEN)]
                    params += [("code", code)] * (2 if outer.malformed_callback else 1)
                    outer._reply(self, 302, location=outer.app_origin + "/_/auth/callback?" + urlencode(params))
                    return
                if url.path == "/sso/login":
                    outer._reply(self, 200, b"<html>scan</html>")
                    return
                outer._reply(self, 404, NOT_FOUND)

        return Handler
