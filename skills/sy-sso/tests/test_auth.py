"""End-to-end over loopback: one QR for PM serves SQLQuery too, Wharf goes through the general SSO alone.

The fakes live here so the suite stays within its file budget; every server binds 127.0.0.1 and uses synthetic data only.
"""

import json
import os
import select
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sy_sso import auth  # noqa: E402
from sy_sso.common import Failure  # noqa: E402


# ---- loopback fakes for the gateway, the general SSO and the three applications (synthetic data only) ----

LOGIN_PM = ("login", "--system", "pm")
LOGIN_WHARF = ("login", "--system", "wharf")
DRIVER = "import sys; sys.path.insert(0, sys.argv[1]); import sy_sso.auth as a; a.SCAN_TIMEOUT = %s; from sy_sso.cli import main; raise SystemExit(main(sys.argv[2:]))"
SECRETS = ("post-fixture", "pm-one-fixture", "pm-two-fixture", "sq-one-fixture", "sq-two-fixture", "code-fixture",
           "test-only-issued", "test-only-rotated", "sso-code-fixture", "wharf-gate-fixture", "wharf-infra-fixture",
           "sq-session-fixture", "sq-csrf-fixture")
QR_URL = "https://open.feishu.cn/open-apis/authen/v1/index"
STATE_FILES = {"gateway.json", "sso.json", "app-pm.json", "app-sqlquery.json", "app-wharf.json"}


PM_ENTRY = "/pages/project/main/list/index"
ACCOUNT = {"pm": "sample-account", "wharf": "sample-uid"}
ENTRIES = {"pm": PM_ENTRY, "sqlquery": "/sqlquery/", "wharf": "/dev/mp"}
CALLBACK_COOKIES = {
    "pm": ["sy_sso_token=pm-one-fixture; Path=/; HttpOnly", "secgate_token=pm-two-fixture; Path=/; HttpOnly"],
    # The gateway callback only establishes the gateway cookies; SQLQuery's own /authenticate chain opens the app session.
    "sqlquery": ["sy_sso_token=sq-one-fixture; Path=/; HttpOnly", "secgate_token=sq-two-fixture; Path=/; HttpOnly"],
    "wharf": ["secgate_token=wharf-gate-fixture; Path=/; HttpOnly", "sy_infra_token=wharf-infra-fixture; Path=/; HttpOnly"],
}
BOOTSTRAP_COOKIES = ["sessionid=sq-session-fixture; Path=/; HttpOnly", "csrftoken=sq-csrf-fixture; Path=/; HttpOnly"]
BOOTSTRAP_TOKEN = "sq-bootstrap-fixture"
# SQLQuery's pages answer 200 only once its own session cookies exist; with the gateway cookies alone it bounces to /login/.
APP_NAMES = {"pm": ("sy_sso_token", "secgate_token"), "sqlquery": ("sy_sso_token", "secgate_token", "sessionid", "csrftoken"),
             "wharf": ("secgate_token", "sy_infra_token")}
TOKENS = ("test-only-issued", "test-only-rotated")


class World:
    def __init__(self):
        self.servers, self.origins, self.calls = {}, {}, []
        self.scanned = {"gateway": False, "sso": False}
        self.issued = set()
        self.counter = 0
        self.expire_app = False
        self.expire_protocol = False
        self.down = None
        self.permission = False
        self.bad = False
        self.identity = "employee"
        self.bootstrap = "ok"
        self.extra_gateway_cookie = False
        self.gateway_unauthorized = False
        self.pm_302_with_data = False
        self.pm_account = ACCOUNT["pm"]
        self.pm_identity_cookie = None
        self.wharf_302_with_data = False
        self.referers = []

    def start(self, name, handler):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.servers[name] = server
        self.origins[name] = "http://127.0.0.1:%d" % server.server_port
        return self.origins[name]

    def stop(self):
        for server in self.servers.values():
            server.shutdown()
            server.server_close()

    def has(self, headers, *names):
        cookie = headers.get("Cookie", "")
        jar = {}
        for part in cookie.split(";"):
            name, sep, value = part.strip().partition("=")
            if sep:
                jar[name] = value
        return all(jar.get(name) for name in names)

    def app_ok(self, headers, system):
        return self.has(headers, *APP_NAMES[system])


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def reply(self, status, body=b"", content_type="application/json", cookies=(), location=None):
        self.send_response(status)
        for cookie in cookies:
            self.send_header("Set-Cookie", cookie)
        if location:
            self.send_header("Location", location)
        if status != 302 or body:
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def json(self, status, payload, cookies=()):
        self.reply(status, json.dumps(payload).encode(), cookies=cookies)

    def redirect(self, location, cookies=()):
        self.reply(302, location=location, cookies=cookies)

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def read_body(self):
        length = int(self.headers.get("Content-Length", 0))
        return json.loads(self.rfile.read(length)) if length else {}

    def dispatch(self, method):
        raise NotImplementedError


def gateway_handler(world):
    class Gateway(Handler):

        def dispatch(self, method):
            url = urlsplit(self.path)
            w = world
            w.calls.append(("gateway", method, url.path))
            w.referers.append(("gateway", self.headers.get("Referer")))
            if w.down == "gateway":
                return self.reply(503)
            if method == "GET" and url.path == "/api/g/sso/login/api/authorize":
                q = parse_qs(url.query)
                target = q.get("redirect_uri", [""])[0].rsplit("/_/auth/callback", 1)[0]
                if (q.get("response_type") != ["code"] or q.get("redirect_uri") != [target + "/_/auth/callback"]
                        or q.get("state") != [q.get("state", [""])[0]] or "client_id" not in q):
                    return self.reply(400, b'{"errorCode":400}')
                ctx = {"from_host": target.split("//")[1], "from_uri": "/_/auth/callback", "state": "gw-ctx-%d" % len(w.calls)}
                if w.expire_protocol or not w.has(self.headers, "sy_sso_token"):
                    return self.redirect(w.origins["gateway"] + "/sso/login?" + urlencode(ctx))
                return self.redirect(w.origins["gateway"] + "/api/g/sso/login/system?" + urlencode(ctx))
            if method == "GET" and url.path == "/sso/login":
                return self.reply(200, b"<html>login</html>", "text/html")
            if method == "GET" and url.path == "/api/g/sso/login/system":
                if w.expire_protocol or not w.has(self.headers, "sy_sso_token"):
                    return self.reply(401)
                q = parse_qs(url.query)
                w.counter += 1
                code = "code-fixture-%d" % w.counter
                w.issued.add(code)
                return self.redirect("http://" + q["from_host"][0] + q["from_uri"][0] + "?" + urlencode({"code": code}))
            if method == "GET" and url.path == "/api/g/sso/login/success":
                logged = w.has(self.headers, "sy_sso_token") and not w.expire_protocol
                if w.gateway_unauthorized and not logged:
                    return self.json(401, {"errorCode": 401})
                extra = ["acw_tc=cdn-fixture; Path=/; HttpOnly"] if w.extra_gateway_cookie else []
                return self.json(200, {"errorCode": 0, "responseData": {"result": True} if logged else False}, cookies=extra)
            if method == "POST" and url.path == "/api/g/sso/login/fsqr":
                self.read_body()
                data = {"url": "https://open.feishu.cn/open-apis/authen/v1/index?" + urlencode({
                    "app_id": "cli_fixture", "redirect_uri": w.origins["gateway"] + "/api/g/sso/fscallback",
                    "state": "qr-fixture-state"}), "state": "qr-fixture-state", "expire_second": 60}
                return self.json(200, {"errorCode": 0, "responseData": data})
            if method == "POST" and url.path == "/api/g/sso/login/fsscan":
                self.read_body()
                if w.scanned["gateway"]:
                    return self.json(200, {"errorCode": 0, "responseData": {"ok": True, "wait": False}},
                                      cookies=["sy_sso_token=post-fixture; Path=/; HttpOnly", "acw_tc=cdn-fixture; Path=/; HttpOnly"])
                return self.json(200, {"errorCode": 0, "responseData": {"ok": False, "wait": True}})
            return self.reply(404)

    return Gateway


def sso_handler(world):
    class Sso(Handler):

        def dispatch(self, method):
            url = urlsplit(self.path)
            w = world
            w.calls.append(("sso", method, url.path))
            if w.down == "sso":
                return self.reply(503)
            logged = self.headers.get("oauth_token") in TOKENS and not w.expire_protocol
            if method == "GET" and url.path == "/generatefsqr":
                return self.json(200, {"code": 0, "payload": {
                    "url": "https://open.feishu.cn/open-apis/authen/v1/index?" + urlencode({
                        "app_id": "fixture-app", "state": "test-only-value",
                        "redirect_uri": "https://sso.sy.soyoung.com/fixture-callback"}), "instance": "issued-by-fixture"}},
                    cookies=["scan=fixture; Path=/; HttpOnly"])
            if method == "POST" and url.path == "/checkfsscan":
                self.read_body()
                if w.scanned["sso"]:
                    return self.json(200, {"code": 0, "payload": "finished:fixture-confirmed"})
                return self.json(200, {"code": 0, "payload": "scanned"})
            if method == "POST" and url.path == "/loginbyfsscan":
                self.read_body()
                return self.json(200, {"code": 0, "payload": {"oauth_token": TOKENS[0], "username": w.identity}})
            if method == "GET" and url.path == "/userinfo":
                if not logged:
                    return self.json(200, {"code": 100, "payload": None})
                return self.json(200, {"code": 0, "payload": {"username": w.identity, "oauth_token": TOKENS[1]}})
            if method == "GET" and url.path == "/authorize":
                q = parse_qs(url.query)
                target = q.get("redirect_uri", [""])[0].rsplit("/_/auth/callback", 1)[0]
                if not logged:
                    return self.redirect(w.origins["sso"] + "/user/login")
                if (q.get("response_type") != ["code"] or q.get("client_id") != ["wharf_sy_soyoung_com"]
                        or q.get("redirect_uri") != [target + "/_/auth/callback"]):
                    return self.reply(400)
                w.counter += 1
                code = "sso-code-fixture-%d" % w.counter
                w.issued.add(code)
                return self.redirect(target + "/_/auth/callback?" + urlencode({"code": code, "state": q["state"][0]}))
            return self.reply(404)

    return Sso


def app_handler(world, system):
    class App(Handler):

        def dispatch(self, method):
            url = urlsplit(self.path)
            w = world
            w.calls.append((system, method, url.path))
            w.referers.append((system, self.headers.get("Referer")))
            if w.down == system:
                return self.reply(503)
            if method == "GET" and url.path == "/_/auth/callback":
                code = parse_qs(url.query).get("code", [""])[0]
                if code not in w.issued:
                    return self.reply(403)
                w.issued.discard(code)
                return self.redirect(w.origins[system] + ENTRIES[system], CALLBACK_COOKIES[system])
            if method == "GET" and system == "sqlquery" and url.path == "/login/":
                if w.bootstrap == "off":
                    return self.reply(403)
                return self.redirect(w.origins[system] + "/authenticate?" + urlencode({"token": BOOTSTRAP_TOKEN}))
            if method == "GET" and system == "sqlquery" and url.path == "/authenticate":
                if w.bootstrap == "301":
                    return self.reply(302, location=w.origins[system] + "/authenticate/?" + urlencode({"token": BOOTSTRAP_TOKEN}))
                return self.reply(301, location=w.origins[system] + "/authenticate/?" + urlencode({"token": BOOTSTRAP_TOKEN}))
            if method == "GET" and system == "sqlquery" and url.path == "/authenticate/":
                if w.bootstrap == "token":
                    return self.redirect(w.origins[system] + "/sqlquery/?" + urlencode({"x": "1"}))
                if w.bootstrap == "landing":
                    return self.redirect(w.origins[system] + "/other/")
                return self.redirect(w.origins[system] + "/sqlquery/", cookies=BOOTSTRAP_COOKIES)
            if method == "GET" and url.path in (PM_ENTRY, "/sqlquery/") and system != "wharf":
                if w.app_ok(self.headers, system) and not w.expire_app:
                    if w.permission:
                        return self.reply(403)
                    if w.bad:
                        return self.reply(200, b"not html")
                    return self.reply(200, ("<html><title>%s</title></html>" % system).encode(), "text/html")
                if system == "sqlquery" and w.has(self.headers, "sy_sso_token"):
                    return self.redirect(w.origins[system] + "/login/")
                return self.redirect(w.origins["gateway"] + "/api/g/sso/login/api/authorize?" + urlencode({
                    "response_type": "code", "client_id": system + "_sy_soyoung_com", "score": "read",
                    "redirect_uri": w.origins[system] + "/_/auth/callback", "state": w.origins[system] + ENTRIES[system]}))
            if method == "GET" and url.path == "/dev/mp":
                if w.app_ok(self.headers, "wharf"):
                    return self.reply(200, b"<html>mp</html>", "text/html")
                return self.reply(401)
            if method == "POST" and url.path == "/api/issue/const":
                self.read_body()
                if w.expire_app or not w.app_ok(self.headers, "pm"):
                    return self.reply(401, b'{"code":401}')
                if w.permission:
                    return self.reply(200, b'{"code":403}')
                if w.pm_302_with_data:
                    return self.json(200, {"code": 302, "data": {"current_user": {"nick_name": ACCOUNT["pm"]}}})
                if w.bad:
                    return self.reply(200, b'not json')
                return self.json(200, {"code": 0, "data": {"current_user": {"name": "display only", "nick_name": w.pm_account}}},
                                 cookies=[w.pm_identity_cookie] if w.pm_identity_cookie else ())
            if method == "GET" and url.path == "/api/user/profile":
                if w.expire_app or not w.app_ok(self.headers, "wharf"):
                    return self.reply(401)
                if w.permission:
                    return self.reply(200, b'{"errorCode":403}')
                if w.wharf_302_with_data:
                    return self.json(200, {"errorCode": 302, "responseData": {"uid": ACCOUNT["wharf"]}})
                if w.bad:
                    return self.reply(200, b'{"errorCode":0}')
                return self.json(200, {"errorCode": 0, "responseData": {"uid": ACCOUNT["wharf"]}})
            return self.reply(404)

    return App


def start_world():
    world = World()
    world.start("gateway", gateway_handler(world))
    world.start("sso", sso_handler(world))
    for system in ("pm", "sqlquery", "wharf"):
        world.start(system, app_handler(world, system))
    return world
class AuthTest(unittest.TestCase):
    def setUp(self):
        self.world = start_world()
        self.addCleanup(self.world.stop)
        tmp = tempfile.TemporaryDirectory(prefix="sy-sso auth ")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.state = self.home / ".local/state/sy-sso"
        self.env = {"HOME": str(self.home), "TMPDIR": str(self.home), "PATH": "/usr/bin:/bin",
                    "PYTHONDONTWRITEBYTECODE": "1", "SY_SSO_QR_OPEN": "0",
                    "SY_SSO_GATEWAY_ORIGIN": self.world.origins["gateway"],
                    "SY_SSO_ORIGIN": self.world.origins["sso"], "SY_PM_ORIGIN": self.world.origins["pm"],
                    "SY_SQLQUERY_ORIGIN": self.world.origins["sqlquery"], "SY_WHARF_ORIGIN": self.world.origins["wharf"]}
        # In-process calls must see the loopback origins too, so nothing in this process can reach a real system.
        environ = patch.dict(os.environ, self.env, clear=True)
        environ.start()
        self.addCleanup(environ.stop)

    def cli(self, *args, env=None, timeout=20):
        return subprocess.run([sys.executable, "-B", "-S", str(ROOT / "bin/sy-sso"), *args], capture_output=True,
                              text=True, env=env or self.env, timeout=timeout)

    def scan(self, *args, confirm, driver=None):
        """Run a login that needs a QR; returns (process, outputs) after the fake confirms the scan."""
        process = subprocess.Popen(driver or [sys.executable, "-B", "-S", str(ROOT / "bin/sy-sso"), *args],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env)
        try:
            self.assertTrue(select.select([process.stderr], [], [], 5)[0], "QR path was not flushed")
            line = process.stderr.readline()
            self.assertTrue(line.startswith("二维码图片："), line)
            png = Path(line.partition("：")[2].strip())
            self.assertEqual(png.read_bytes()[:8], bytes.fromhex("89504e470d0a1a0a"))
            self.assertEqual(stat.S_IMODE(png.stat().st_mode), 0o600)
            self.assertIsNone(process.poll())
            confirm()
            out, err = process.communicate(timeout=15)
        finally:
            confirm()
            if process.poll() is None:
                process.kill()
                process.wait()
        return process, out, err, png

    def assert_no_secrets(self, *outputs):
        for secret in SECRETS + (QR_URL,):
            for output in outputs:
                self.assertNotIn(secret, output)

    def confirm(self, kind):
        self.world.scanned[kind] = True
        self.world.expire_protocol = False
        self.world.expire_app = False

    def calls(self, name, method=None, path=None):
        return [c for c in self.world.calls if c[0] == name and (method is None or c[1] == method) and (path is None or c[2] == path)]

    def state_files(self):
        return sorted(p.name for p in self.state.iterdir() if p.name != ".store.lock")

    # --- usage and exit codes -------------------------------------------------------------------

    def test_usage_requires_a_known_system(self):
        self.assertEqual(self.cli("--help").returncode, 0)
        for args in ((), ["status"], ["login"], ["status", "--system"], ["status", "other"], ["status", "--system", "pm", "x"],
                     ["gateway", "status"], ["status", "-s", "pm"], ["status", "--system", "pm", "--secret-fixture"]):
            with self.subTest(args=args):
                result = self.cli(*args)
                self.assertEqual(result.returncode, 2, args)
                self.assertFalse(result.stdout)
                self.assertEqual(json.loads(result.stderr)["code"], "INVALID_INPUT")
        self.assertEqual(self.world.calls, [])

    def test_status_without_session_is_auth_required_and_never_logs_in(self):
        for system in ("pm", "sqlquery", "wharf"):
            result = self.cli("status", "--system", system)
            self.assertEqual((result.returncode, json.loads(result.stderr)["code"]), (2, "AUTH_REQUIRED"))
            self.assertFalse(result.stdout)
            self.assertEqual(result.stderr.count("\n"), 1)
        self.assertEqual(self.world.calls, [])
        self.assertFalse(self.state.exists() and list(self.state.iterdir()))

    # --- the shared gateway session (A2) --------------------------------------------------------

    def test_pm_scan_then_sqlquery_reuses_the_gateway_without_a_qr(self):
        process, out, err, png = self.scan(confirm=lambda: self.confirm("gateway"), *LOGIN_PM)
        self.assertEqual((process.returncode, json.loads(out)), (0, {"ok": True, "code": "AUTHENTICATED", "system": "pm"}))
        self.assertEqual(err, "")
        self.assertFalse(png.exists())
        self.assert_no_secrets(out, err)
        self.assertEqual(len(self.calls("gateway", "POST", "/api/g/sso/login/fsqr")), 1)
        self.assertEqual(self.state_files(), ["app-pm.json", "gateway.json"])
        for name in ("gateway.json", "app-pm.json"):
            self.assertEqual(stat.S_IMODE((self.state / name).stat().st_mode), 0o600)
        gateway = json.loads((self.state / "gateway.json").read_text())
        self.assertEqual((gateway["version"], [c["name"] for c in gateway["cookies"]]), (1, ["sy_sso_token"]))
        app = json.loads((self.state / "app-pm.json").read_text())
        self.assertEqual((app["system"], app["user"], sorted(c["name"] for c in app["cookies"])), ("pm", "sample-account", ["secgate_token", "sy_sso_token"]))

        self.world.calls.clear()
        result = self.cli("login", "--system", "sqlquery")
        self.assertEqual((result.returncode, json.loads(result.stdout)), (0, {"ok": True, "code": "AUTHENTICATED", "system": "sqlquery"}))
        self.assertEqual(result.stderr, "")
        self.assertEqual(self.calls("gateway", "POST", "/api/g/sso/login/fsqr"), [])
        self.assertEqual(self.calls("gateway", "POST", "/api/g/sso/login/fsscan"), [])
        self.assertIn(("gateway", "GET", "/api/g/sso/login/system"), self.world.calls)
        self.assertEqual(self.state_files(), ["app-pm.json", "app-sqlquery.json", "gateway.json"])

        self.world.calls.clear()
        for system in ("pm", "sqlquery", "pm"):
            result = self.cli("status", "--system", system)
            self.assertEqual((result.returncode, json.loads(result.stdout), result.stderr),
                             (0, {"ok": True, "code": "AUTHENTICATED", "system": system,
                                  "user": ACCOUNT["pm"] if system == "pm" else "sqlquery"}, ""))
        self.assertEqual([c[1:] for c in self.world.calls if c[0] in ("gateway", "sso")], [])
        self.assert_no_secrets(*(self.cli("status", "--system", s).stdout + self.cli("status", "--system", s).stderr for s in ("pm", "sqlquery")))

    def test_status_after_gateway_expiry_reports_auth_required_without_renewal(self):
        self.world.scanned["gateway"] = True
        first = self.cli("login", "--system", "pm")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.world.expire_protocol = True
        self.world.calls.clear()
        result = self.cli("status", "--system", "pm")
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual([c[1:] for c in self.world.calls], [("POST", "/api/issue/const")])

    def test_app_session_renews_silently_when_the_gateway_session_is_still_valid(self):
        self.world.scanned["gateway"] = True
        self.assertEqual(self.cli("login", "--system", "pm").returncode, 0)
        (self.state / "app-pm.json").unlink()
        self.world.calls.clear()
        result = self.cli("login", "--system", "pm")
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertNotIn("二维码图片", result.stderr)
        self.assertEqual(self.calls("gateway", "POST", "/api/g/sso/login/fsqr"), [])
        self.assertIn(("gateway", "GET", "/api/g/sso/login/system"), self.world.calls)
        self.assertTrue((self.state / "app-pm.json").is_file())

    def test_expired_gateway_session_needs_a_new_scan(self):
        self.world.scanned["gateway"] = True
        self.assertEqual(self.cli("login", "--system", "pm").returncode, 0)
        self.world.expire_protocol = True
        self.world.expire_app = True
        self.world.scanned["gateway"] = False
        self.world.calls.clear()
        process, out, err, _ = self.scan(confirm=lambda: self.confirm("gateway"), *LOGIN_PM)
        self.assertEqual(process.returncode, 0, err)
        self.assertEqual(json.loads(out)["system"], "pm")
        self.assertEqual(len(self.calls("gateway", "POST", "/api/g/sso/login/fsqr")), 1)

    def test_login_reuses_valid_application_session_without_network_authorization(self):
        self.world.scanned["gateway"] = True
        self.assertEqual(self.cli("login", "--system", "pm").returncode, 0)
        self.world.calls.clear()
        for command in ("login", "status"):
            result = self.cli(command, "--system", "pm")
            self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual([c[1:] for c in self.world.calls], [("POST", "/api/issue/const")] * 2)

    # --- wharf through the general SSO (A2, D3) --------------------------------------------------

    def test_wharf_logs_in_through_the_general_sso_and_never_touches_the_gateway(self):
        process, out, err, png = self.scan(confirm=lambda: self.confirm("sso"), *LOGIN_WHARF)
        self.assertEqual((process.returncode, json.loads(out)), (0, {"ok": True, "code": "AUTHENTICATED", "system": "wharf"}))
        self.assertEqual(err, "")
        self.assertFalse(png.exists())
        self.assert_no_secrets(out, err)
        self.assertEqual(self.calls("gateway"), [])
        self.assertRegex(
            " ".join(c[2] for c in self.calls("sso")),
            r"\A/generatefsqr(?: /checkfsscan)+ /loginbyfsscan /userinfo /authorize\Z",
        )
        self.assertEqual([c[2] for c in self.calls("wharf")], ["/_/auth/callback", "/api/user/profile"])
        self.assertEqual(self.state_files(), ["app-wharf.json", "sso.json"])
        app = json.loads((self.state / "app-wharf.json").read_text())
        self.assertEqual((app["user"], sorted(c["name"] for c in app["cookies"])), ("sample-uid", ["secgate_token", "sy_infra_token"]))
        self.world.calls.clear()
        result = self.cli("status", "--system", "wharf")
        self.assertEqual((result.returncode, json.loads(result.stdout)["system"]), (0, "wharf"))
        self.assertEqual([c[1:] for c in self.world.calls], [("GET", "/api/user/profile")])
        self.assertFalse((self.state / "gateway.json").exists())

    def test_wharf_reauthorize_reuses_sso_session_without_a_qr(self):
        self.world.scanned["sso"] = True
        self.assertEqual(self.cli("login", "--system", "wharf").returncode, 0)
        (self.state / "app-wharf.json").unlink()
        self.world.calls.clear()
        result = self.cli("login", "--system", "wharf")
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertNotIn("二维码图片", result.stderr)
        self.assertEqual(self.calls("sso", "GET", "/generatefsqr"), [])
        self.assertEqual([c[2] for c in self.calls("sso")], ["/userinfo", "/authorize"])

    def test_wharf_requires_a_fresh_scan_when_the_sso_session_expired(self):
        self.world.scanned["sso"] = True
        self.assertEqual(self.cli("login", "--system", "wharf").returncode, 0)
        self.world.expire_protocol = True
        self.world.expire_app = True
        self.world.scanned["sso"] = False
        self.world.calls.clear()
        process, out, err, _ = self.scan(confirm=lambda: self.confirm("sso"), *LOGIN_WHARF)
        self.assertEqual(process.returncode, 0, err)
        self.assertEqual(self.calls("sso", "GET", "/generatefsqr"), [("sso", "GET", "/generatefsqr")])
        self.assertEqual(self.calls("gateway"), [])

    # --- classification (A3) --------------------------------------------------------------------

    def test_classification_of_expired_permission_and_bad_responses(self):
        self.world.scanned["gateway"] = True
        self.world.scanned["sso"] = True
        for system in ("pm", "sqlquery", "wharf"):
            self.assertEqual(self.cli("login", "--system", system).returncode, 0)
        self.world.calls.clear()
        cases = {
            "pm": ("POST", "/api/issue/const"), "wharf": ("GET", "/api/user/profile"), "sqlquery": ("GET", "/sqlquery/"),
        }
        for system, (method, path) in cases.items():
            self.world.expire_app = True
            result = self.cli("status", "--system", system)
            self.assertEqual((result.returncode, json.loads(result.stderr)["code"]), (2, "AUTH_REQUIRED"), system)
            self.world.expire_app = False
            self.world.permission = True
            result = self.cli("status", "--system", system)
            # A permission refusal follows each system's own reference: PM folds business code 403 into
            # "re-authorise" (pm/response.go:17-19), while Wharf and the page-based SQLQuery report a refusal.
            expected = (2, "AUTH_REQUIRED") if system == "pm" else (1, "PERMISSION_DENIED")
            self.assertEqual((result.returncode, json.loads(result.stderr)["code"]), expected, system)
            self.world.permission = False
            self.world.bad = True
            result = self.cli("status", "--system", system)
            self.assertEqual((result.returncode, json.loads(result.stderr)["code"]), (1, "REQUEST_ERROR"), system)
            self.world.bad = False
        self.assertEqual(self.calls("gateway", "POST", "/api/g/sso/login/fsqr"), [])
        self.assertEqual(self.calls("sso", "GET", "/generatefsqr"), [])

    def test_unconfirmed_scan_times_out_and_removes_the_image(self):
        driver = [sys.executable, "-B", "-S", "-c", DRIVER % "0.3", str(ROOT), *LOGIN_PM]
        process, out, err, png = self.scan(confirm=lambda: None, driver=driver)
        self.assertEqual((process.returncode, out), (3, ""))
        self.assertEqual(json.loads(err.splitlines()[-1])["code"], "AUTH_TIMEOUT")
        self.assertFalse(png.exists())
        self.assertNotIn(("gateway", "GET", "/api/g/sso/login/system"), self.world.calls)
        self.assertEqual(self.cli("status", "--system", "pm").returncode, 2)
        self.assertEqual(self.state_files(), [])

    def test_gateway_outage_is_request_error_not_a_login_prompt(self):
        self.world.scanned["gateway"] = True
        self.assertEqual(self.cli("login", "--system", "pm").returncode, 0)
        self.world.down = "pm"
        result = self.cli("status", "--system", "pm")
        self.assertEqual((result.returncode, json.loads(result.stderr)["code"]), (1, "REQUEST_ERROR"))
        self.world.down = "gateway"
        self.world.calls.clear()
        result = self.cli("login", "--system", "sqlquery")
        self.assertEqual((result.returncode, json.loads(result.stderr)["code"]), (1, "REQUEST_ERROR"))
        self.assertEqual(self.calls("gateway", "POST", "/api/g/sso/login/fsqr"), [])
        self.assertNotIn("二维码图片", result.stderr)
        self.world.down = "sso"
        result = self.cli("login", "--system", "wharf")
        self.assertEqual((result.returncode, json.loads(result.stderr)["code"]), (1, "REQUEST_ERROR"))

    def test_identity_mismatch_is_reported_and_keeps_the_previous_session(self):
        self.world.scanned["sso"] = True
        self.assertEqual(self.cli("login", "--system", "wharf").returncode, 0)
        before = (self.state / "app-wharf.json").read_bytes()
        (self.state / "app-wharf.json").unlink()
        self.world.identity = "different-employee"
        result = self.cli("login", "--system", "wharf")
        self.assertEqual((result.returncode, json.loads(result.stderr)["code"]), (1, "IDENTITY_MISMATCH"))
        self.assertNotIn("different-employee", result.stderr + result.stdout)
        self.assertFalse((self.state / "app-wharf.json").exists())

    # --- negotiation and isolation --------------------------------------------------------------

    def test_origins_are_negotiated_and_loopback_requires_a_loopback_protocol(self):
        env = dict(self.env, SY_PM_ORIGIN="https://pm.example.invalid", SY_SSO_GATEWAY_ORIGIN="https://gateway.example.invalid")
        result = self.cli("status", "--system", "pm", env=env)
        self.assertEqual(json.loads(result.stderr)["code"], "AUTH_REQUIRED")
        for value in ("http://pm.example.invalid", "https://pm.example.invalid/", "https://user@pm.example.invalid", "https://", "https://pm.example.invalid?x=1"):
            with self.subTest(value=value):
                result = self.cli("status", "--system", "pm", env=dict(self.env, SY_PM_ORIGIN=value))
                self.assertEqual((result.returncode, json.loads(result.stderr)["code"]), (1, "LOCAL_ERROR"))
                self.assertNotIn(value, result.stderr)
        result = self.cli("status", "--system", "pm", env=dict(self.env, SY_SSO_GATEWAY_ORIGIN="https://gateway.example.invalid"))
        self.assertEqual(json.loads(result.stderr)["code"], "LOCAL_ERROR")
        self.assertEqual(self.world.calls, [])

    def test_legacy_session_json_migrates_to_sso_json_on_read_and_never_rewrites_the_old_name(self):
        record = {"version": 1, "origin": self.world.origins["sso"], "user": "employee", "visitor": "1a" * 16,
                  "token": "test-only-rotated", "cookies": []}
        self.state.mkdir(parents=True, mode=0o700)
        (self.state / "session.json").write_text(json.dumps(record))
        (self.state / "session.json").chmod(0o600)
        self.world.scanned["sso"] = True
        result = self.cli("login", "--system", "wharf")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("二维码图片", result.stderr)
        self.assertEqual(self.calls("sso", "GET", "/generatefsqr"), [])
        self.assertTrue((self.state / "sso.json").is_file())
        self.assertTrue((self.state / "session.json").is_file())
        self.assertEqual(json.loads((self.state / "session.json").read_text()), record)
        self.assertEqual(json.loads((self.state / "sso.json").read_text())["user"], "employee")

    def test_output_only_ever_contains_the_contract_shape(self):
        self.world.scanned["gateway"] = True
        self.world.scanned["sso"] = True
        self.assertEqual(self.cli("login", "--system", "wharf").returncode, 0)
        for args in (("login", "--system", "pm"), ("status", "--system", "pm"), ("status", "--system", "wharf")):
            result = self.cli(*args)
            self.assertEqual(result.stdout.count("\n"), 1)
            payload = json.loads(result.stdout or result.stderr)
            shape = {"login": {"ok", "code", "system"}, "status": {"ok", "code", "system", "user"}}
            self.assertEqual(set(payload), shape[args[0]] if result.stdout else {"ok", "code", "message", "system"})
            self.assertRegex(payload["message"] if "message" in payload else "", r"^[^\x00-\x1f]*$")

    # --- reference alignment (sqlquery/client.go:62-153, service/gateway.go:63-73, secgate/client.go) ----

    def test_sqlquery_opens_its_session_through_the_bootstrap_chain_and_status_reuses_it(self):
        self.world.scanned["gateway"] = True
        self.assertEqual(self.cli("login", "--system", "pm").returncode, 0)
        self.world.calls.clear()
        result = self.cli("login", "--system", "sqlquery")
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual([c[1:] for c in self.calls("sqlquery")][:6], [
            ("GET", "/sqlquery/"), ("GET", "/_/auth/callback"), ("GET", "/sqlquery/"), ("GET", "/login/"),
            ("GET", "/authenticate"), ("GET", "/authenticate/")])
        app = json.loads((self.state / "app-sqlquery.json").read_text())
        self.assertEqual((app["user"], sorted(c["name"] for c in app["cookies"])),
                         ("sqlquery", ["csrftoken", "secgate_token", "sessionid", "sy_sso_token"]))
        self.world.calls.clear()
        for _ in range(2):
            result = self.cli("status", "--system", "sqlquery")
            self.assertEqual((result.returncode, json.loads(result.stdout)),
                             (0, {"ok": True, "code": "AUTHENTICATED", "system": "sqlquery", "user": "sqlquery"}))
        self.assertEqual([c[1:] for c in self.world.calls], [("GET", "/sqlquery/")] * 2)

    def test_bootstrap_chain_is_followed_exactly_once_with_the_same_token(self):
        self.world.scanned["gateway"] = True
        self.assertEqual(self.cli("login", "--system", "pm").returncode, 0)
        for broken in ("landing", "301", "token"):
            with self.subTest(broken=broken):
                self.world.bootstrap = broken
                (self.state / "app-sqlquery.json").unlink(missing_ok=True)
                result = self.cli("login", "--system", "sqlquery")
                self.assertEqual((result.returncode, json.loads(result.stderr)["code"]), (1, "REQUEST_ERROR"))
                self.assertFalse((self.state / "app-sqlquery.json").exists())
        self.world.bootstrap = "off"
        result = self.cli("login", "--system", "sqlquery")
        self.assertEqual((result.returncode, json.loads(result.stderr)["code"]), (2, "AUTH_REQUIRED"))
        self.assertTrue((self.state / "gateway.json").is_file())

    def test_pm_302_with_data_is_a_request_error_not_a_login_prompt(self):
        self.world.scanned["gateway"] = True
        self.assertEqual(self.cli("login", "--system", "pm").returncode, 0)
        self.world.pm_302_with_data = True
        result = self.cli("status", "--system", "pm")
        self.assertEqual((result.returncode, json.loads(result.stderr)["code"]), (1, "REQUEST_ERROR"))
        self.world.pm_302_with_data = False
        self.world.scanned["sso"] = True
        self.assertEqual(self.cli("login", "--system", "wharf").returncode, 0)
        self.world.wharf_302_with_data = True
        result = self.cli("status", "--system", "wharf")
        self.assertEqual((result.returncode, json.loads(result.stderr)["code"]), (1, "REQUEST_ERROR"))

    def test_gateway_persists_only_the_host_only_sy_sso_token(self):
        self.world.scanned["gateway"] = True
        self.world.extra_gateway_cookie = True
        self.assertEqual(self.cli("login", "--system", "pm").returncode, 0)
        gateway = json.loads((self.state / "gateway.json").read_text())
        self.assertEqual([(c["name"], c["domain"], c["path"]) for c in gateway["cookies"]], [("sy_sso_token", None, "/")])
        self.assertNotIn("cdn-fixture", (self.state / "gateway.json").read_text())

    def test_confirmed_gateway_authorization_survives_a_failing_application_verification(self):
        self.world.scanned["gateway"] = True
        self.world.bad = True
        result = self.cli("login", "--system", "pm")
        self.assertEqual((result.returncode, json.loads(result.stderr.splitlines()[-1])["code"]), (1, "REQUEST_ERROR"))
        self.assertTrue((self.state / "gateway.json").is_file())
        self.assertFalse((self.state / "app-pm.json").exists())
        self.world.bad = False
        self.world.scanned["gateway"] = False
        self.world.calls.clear()
        result = self.cli("login", "--system", "pm")
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(self.calls("gateway", "POST", "/api/g/sso/login/fsqr"), [])

    def test_status_reverifies_even_after_app_session_in_the_same_process(self):
        self.world.scanned["gateway"] = True
        self.assertEqual(self.cli("login", "--system", "pm").returncode, 0)
        self.world.calls.clear()
        self.assertEqual(auth.app_session("pm").user, "sample-account")
        self.world.expire_app = True
        with self.assertRaises(Failure) as caught:
            auth.status("pm")
        self.assertEqual(caught.exception.code, "AUTH_REQUIRED")
        self.assertEqual([c[1:] for c in self.world.calls], [("POST", "/api/issue/const"), ("POST", "/api/issue/const")])

    def test_verification_persists_the_current_identity_and_rotated_cookie(self):
        self.world.scanned["gateway"] = True
        self.assertEqual(self.cli("login", "--system", "pm").returncode, 0)
        self.assertEqual(auth.app_session("pm").user, "sample-account")
        self.world.pm_account = "current-account"
        self.world.pm_identity_cookie = "secgate_token=fixture-rotated; Path=/; HttpOnly"
        result = self.cli("status", "--system", "pm")
        self.assertEqual((result.returncode, json.loads(result.stdout)["user"]), (0, "current-account"))
        self.assertNotIn("fixture-rotated", result.stdout + result.stderr)
        self.world.pm_identity_cookie = None
        session = auth.app_session("pm")
        self.assertEqual(session.user, "current-account")
        self.assertIn("fixture-rotated", session.cookie_values())

    def test_status_does_not_conflict_with_a_login_waiting_for_a_scan(self):
        self.world.scanned["sso"] = True
        self.assertEqual(self.cli("login", "--system", "wharf").returncode, 0)
        process = subprocess.Popen([sys.executable, "-B", "-S", str(ROOT / "bin/sy-sso"), *LOGIN_PM],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env)
        try:
            self.assertTrue(select.select([process.stderr], [], [], 5)[0])
            process.stderr.readline()
            result = self.cli("status", "--system", "wharf", timeout=5)
            self.assertEqual((result.returncode, json.loads(result.stdout)["system"]), (0, "wharf"))
        finally:
            self.confirm("gateway")
            process.communicate(timeout=15)

    def test_referer_is_sent_to_the_application_only(self):
        self.world.scanned["gateway"] = True
        self.assertEqual(self.cli("login", "--system", "pm").returncode, 0)
        app = [r for name, r in self.world.referers if name == "pm" and r]
        self.assertTrue(app and all(r == self.world.origins["pm"] + PM_ENTRY for r in app))
        self.assertEqual([r for name, r in self.world.referers if name == "gateway" and r], [])

    def test_gateway_401_on_the_login_check_means_not_logged_in(self):
        self.world.scanned["gateway"] = True
        self.world.gateway_unauthorized = True
        self.assertEqual(self.cli("login", "--system", "pm").returncode, 0)
        self.assertEqual(self.calls("gateway", "POST", "/api/g/sso/login/fsqr"), [("gateway", "POST", "/api/g/sso/login/fsqr")])
