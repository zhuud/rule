"""Loopback fakes: a throwaway sy_sso package and a fake SQLQuery server. No real network, no credentials."""
import http.client
import http.server
import inspect
import json
import os
import threading
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit


def child_pythonpath():
    """Keep sqlglot importable in a child whose HOME is replaced: a --user install lives under HOME."""
    parts = [os.environ.get("PYTHONPATH", "")]
    try:
        import sqlglot
        parts.append(str(Path(sqlglot.__file__).resolve().parents[1]))
    except ImportError:
        pass
    return os.pathsep.join(part for part in parts if part)

COMMON = '''
class Failure(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code
'''
AUTH = '''
from .common import Failure

SYSTEMS = ("pm", "sqlquery", "wharf")
STATE = {"calls": [], "session": None, "failure": None}


def login(system, *, interactive=True):
    STATE["calls"].append(("login", system, interactive))
    if STATE["failure"]:
        raise Failure(STATE["failure"])
    return {"ok": True, "code": "AUTHENTICATED", "system": system}


def status(system):
    STATE["calls"].append(("status", system))
    if STATE["failure"]:
        raise Failure(STATE["failure"])
    return {"ok": True, "code": "AUTHENTICATED", "system": system}


def app_session(system):
    STATE["calls"].append(("app_session", system))
    if STATE["failure"]:
        raise Failure(STATE["failure"])
    if STATE["session"] is None:
        import os
        from .session import Session
        origin = os.environ.get("SY_SSO_STUB_ORIGIN")
        if not origin:
            raise Failure("AUTH_REQUIRED")
        STATE["session"] = Session(origin, [{"name": "sessionid", "value": "fixture-session"}, {"name": "csrftoken", "value": "csrf-fixture"}])
    return STATE["session"]
'''


class Session:
    """AppSession-shaped loopback client: one connection per request, no redirects, cookies kept in memory."""

    def __init__(self, origin, cookies):
        from sy_sso.common import Failure
        self.Failure = Failure
        self.origin = origin
        self._cookies = {c["name"]: c["value"] for c in cookies}
        self.requests = []

    def has_cookies(self, *names):
        return all(n in self._cookies for n in names)

    def cookies(self):
        return [{"name": k, "value": v} for k, v in self._cookies.items()]

    def cookie_values(self):
        return [v for v in self._cookies.values() if v]

    def get(self, path, *, params=None, headers=None):
        return self.request("GET", path, params=params, headers=headers)

    def post_json(self, path, body):
        return self.request("POST", path, body=json.dumps(body).encode("utf-8"), content_type="application/json")

    def request(self, method, path, *, params=None, body=None, content_type=None, headers=None):
        target = path + ("?" + urlencode(params) if params else "")
        self.requests.append((method, target, body, content_type, dict(headers or {})))
        parts = urlsplit(self.origin)
        conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=5)
        try:
            merged = {"Cookie": "; ".join(k + "=" + v for k, v in self._cookies.items())}
            if content_type:
                merged["Content-Type"] = content_type
            merged.update(headers or {})
            conn.request(method, target, body=body, headers=merged)
            res = conn.getresponse()
            raw, status, incoming = res.read(), res.status, res.headers.get_all("Set-Cookie") or []
        finally:
            conn.close()
        if status != 200:
            raise self.Failure("AUTH_REQUIRED" if status in (401, 403) or 300 <= status < 400 else "REQUEST_ERROR")
        for line in incoming:
            jar = SimpleCookie()
            jar.load(line)
            for morsel in jar.values():
                self._cookies[morsel.key] = morsel.value
        return raw


def write_stub(home):
    home = Path(home)
    (home / "sy_sso").mkdir(parents=True)
    (home / "sy_sso" / "__init__.py").write_text("", encoding="utf-8")
    (home / "sy_sso" / "common.py").write_text(COMMON, encoding="utf-8")
    (home / "sy_sso" / "auth.py").write_text(AUTH, encoding="utf-8")
    # bridge 是业务包的唯一基础设施来源：桩直接复制真实实现，避免测试与契约漂移
    real = Path(__file__).resolve().parents[2] / "sy-sso" / "sy_sso" / "bridge.py"
    if real.is_file():
        (home / "sy_sso" / "bridge.py").write_text(real.read_text(encoding="utf-8").replace("from .store import _open_directory", "def _open_directory(p):\n    raise Failure('LOCAL_ERROR')"), encoding="utf-8")
    (home / "sy_sso" / "session.py").write_text(
        "import http.client\nfrom http.cookies import SimpleCookie\nfrom urllib.parse import urlencode, urlsplit\n\n\n"
        + inspect.getsource(Session) + "\n", encoding="utf-8")


class FakeSQLQuery:
    def __init__(self):
        self.calls = []
        self.instances = [{"instance_name": "MySQL read", "db_type": "mysql", "id": 1, "password": "private-secret"},
                          {"instance_name": "测试", "db_type": "mysql"},
                          {"instance_name": "Redis read", "db_type": "redis"}]
        self.databases = {"MySQL read": ["example", "shop"], "测试": ["example"]}
        self.tables = {("MySQL read", "example"): ["users", "orders", "coupon"], ("测试", "example"): ["users"]}
        self.query_status = 0
        self.query_body = {"column_list": ["id", "nullable", "text", "amount"], "rows": [[9007199254740993, None, "Example", "12.30"]],
                           "query_time": 0.001, "mask_time": "", "seconds_behind_master": None, "full_sql": "private-sql", "token": "private-token"}
        self.rotate = False
        self.expected_csrf = "csrf-fixture"

    def handler(self):
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, payload, status=200, cookies=()):
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                for c in cookies:
                    self.send_header("Set-Cookie", c)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                parts = urlsplit(self.path)
                q = parse_qs(parts.query, keep_blank_values=True)
                outer.calls.append(("GET", parts.path, q, dict(self.headers)))
                if parts.path == "/group/user_all_instances/":
                    return self.reply({"status": 0, "data": outer.instances})
                if parts.path == "/instance/instance_resource/":
                    kind = q["resource_type"][0]
                    if kind == "database":
                        names = outer.databases.get(q["instance_name"][0], [])
                    else:
                        names = outer.tables.get((q["instance_name"][0], q["db_name"][0]), [])
                    return self.reply({"status": 0, "data": names})
                self.reply({"status": 1, "msg": "unexpected"}, status=404)

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.calls.append(("POST", urlsplit(self.path).path, parse_qs(raw.decode("utf-8"), keep_blank_values=True), dict(self.headers)))
                if urlsplit(self.path).path != "/query/":
                    return self.reply({"status": 1}, status=404)
                if self.headers.get("X-CSRFToken") != outer.expected_csrf or "sessionid=fixture-session" not in self.headers.get("Cookie", ""):
                    return self.reply({"status": 401})
                if self.headers.get("Content-Type") != "application/x-www-form-urlencoded":
                    return self.reply({"status": 1, "msg": "bad content type"})
                cookies = ["csrftoken=csrf-rotated; Path=/"] if outer.rotate else ()
                if outer.query_status:
                    return self.reply({"status": outer.query_status, "msg": "private platform message"}, cookies=cookies)
                return self.reply({"status": 0, "data": outer.query_body}, cookies=cookies)

        return H

    def start(self):
        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), self.handler())
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        self.origin = "http://127.0.0.1:%d" % self._server.server_port
        return self

    def stop(self):
        self._server.shutdown()
        self._server.server_close()
