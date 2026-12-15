"""Loopback end-to-end: sy-sso logs in once against a fake gateway, then sy-pm reuses that session."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

SKILLS = Path(__file__).resolve().parents[2]
PM = SKILLS / "sy-pm/bin/sy-pm"
SSO = SKILLS / "sy-sso/bin/sy-sso"
SSO_AUTH = SKILLS / "sy-sso/sy_sso/auth.py"
ENTRY = "/pages/project/main/list/index"
COOKIE_SECRETS = ("post-fixture", "pm-one-fixture", "pm-two-fixture", "code-fixture")


def auth_loadable():
    """The sso-auth task delivers sy_sso.auth and sy_sso.bridge; until then the end-to-end case is skipped, not failed."""
    if not SSO_AUTH.is_file() or not (SSO_AUTH.parent / "bridge.py").is_file():
        return False
    home = str(SSO_AUTH.parents[1])
    try:
        if home not in sys.path:
            sys.path.insert(0, home)
        from sy_sso import auth, bridge  # loaded as a package submodule so its relative imports resolve
        return callable(getattr(auth, "app_session", None)) and callable(getattr(bridge, "output", None))
    except Exception:
        return False


class FakeServers:
    """Fake security gateway, fake SSO QR flow and fake PM on 127.0.0.1; synthetic data only."""

    def __init__(self):
        self.pm_origin = self.gateway_origin = None
        self.scanned = False
        self.issued = set()
        self.gateway_calls = []
        self.pm_calls = []
        self.pm_headers = []
        self.counter = 0

    def start(self):
        self.gateway = ThreadingHTTPServer(("127.0.0.1", 0), self.gateway_handler())
        self.pm = ThreadingHTTPServer(("127.0.0.1", 0), self.pm_handler())
        self.gateway_origin = "http://127.0.0.1:%d" % self.gateway.server_port
        self.pm_origin = "http://127.0.0.1:%d" % self.pm.server_port
        for server in (self.gateway, self.pm):
            threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def stop(self):
        for server in (self.gateway, self.pm):
            server.shutdown()
            server.server_close()

    def logged(self, headers):
        return "sy_sso_token=post-" in headers.get("Cookie", "")

    def app_cookies(self, headers):
        cookie = headers.get("Cookie", "")
        return "sy_sso_token=pm-one-" in cookie and "secgate_token=pm-two-" in cookie

    def reply(self, handler, status, body=b"", content_type="application/json", cookies=()):
        handler.send_response(status)
        for cookie in cookies:
            handler.send_header("Set-Cookie", cookie)
        if status != 302:
            handler.send_header("Content-Type", content_type)
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        if body:
            handler.wfile.write(body)

    def gateway_handler(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                outer.gateway_calls.append(("GET", self.path.split("?")[0]))
                url = urlsplit(self.path)
                query = parse_qs(url.query)
                if url.path == "/api/g/sso/login/api/authorize":
                    target = "http://127.0.0.1:%d" % outer.pm.server_port
                    if query["redirect_uri"] != [target + "/_/auth/callback"] or query["response_type"] != ["code"] \
                            or query["state"] != [target + ENTRY]:
                        outer.reply(self, 400, b'{"errorCode":400}')
                    elif outer.logged(self.headers):
                        self.redirect(outer.gateway_origin + "/api/g/sso/login/system?" + urlencode(
                            {"from_host": "127.0.0.1:%d" % outer.pm.server_port, "from_uri": "/_/auth/callback",
                             "state": "gw-logged-state"}))
                    else:
                        self.redirect(outer.gateway_origin + "/sso/login?" + urlencode(
                            {"from_host": "127.0.0.1:%d" % outer.pm.server_port, "from_uri": "/_/auth/callback",
                             "state": "gw-login-state"}))
                    return
                if url.path == "/sso/login":
                    outer.reply(self, 200, b"<html>login</html>", "text/html")
                    return
                if url.path == "/api/g/sso/login/system":
                    if not outer.logged(self.headers):
                        outer.reply(self, 401)
                        return
                    outer.counter += 1
                    code = "code-fixture-%d" % outer.counter
                    outer.issued.add(code)
                    self.redirect(outer.pm_origin + "/_/auth/callback?" + urlencode({"code": code}))
                    return
                if url.path == "/api/g/sso/login/success":
                    data = {"result": True} if outer.logged(self.headers) else False
                    outer.reply(self, 200, json.dumps({"errorCode": 0, "responseData": data}).encode())
                    return
                outer.reply(self, 404)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                json.loads(self.rfile.read(length) or b"{}")
                outer.gateway_calls.append(("POST", self.path))
                if self.path == "/api/g/sso/login/fsqr":
                    data = {"url": "https://open.feishu.cn/open-apis/authen/v1/index?" + urlencode(
                        {"app_id": "cli_fixture", "redirect_uri": outer.gateway_origin + "/api/g/sso/fscallback",
                         "state": "qr-fixture-state"}), "state": "qr-fixture-state", "expire_second": 60}
                    outer.reply(self, 200, json.dumps({"errorCode": 0, "responseData": data}).encode())
                elif self.path == "/api/g/sso/login/fsscan":
                    if outer.scanned:
                        outer.reply(self, 200, b'{"errorCode":0,"responseData":{"ok":true,"wait":false}}',
                                    cookies=["sy_sso_token=post-fixture; Path=/; HttpOnly"])
                    else:
                        outer.reply(self, 200, b'{"errorCode":0,"responseData":{"ok":false,"wait":true}}')
                else:
                    outer.reply(self, 404)

            def redirect(self, location):
                self.send_response(302)
                self.send_header("Location", location)
                self.send_header("Content-Length", "0")
                self.end_headers()

        return Handler

    def pm_handler(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                url = urlsplit(self.path)
                if url.path == ENTRY:
                    if outer.app_cookies(self.headers):
                        outer.reply(self, 200, b"<html>pm</html>", "text/html")
                    else:
                        self.send_response(302)
                        self.send_header("Location", outer.gateway_origin + "/api/g/sso/login/api/authorize?" + urlencode(
                            {"redirect_uri": outer.pm_origin + "/_/auth/callback", "response_type": "code",
                             "state": outer.pm_origin + ENTRY}))
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                    return
                if url.path == "/_/auth/callback":
                    code = parse_qs(url.query).get("code", [""])[0]
                    if code not in outer.issued:
                        outer.reply(self, 403)
                        return
                    outer.issued.discard(code)
                    self.send_response(302)
                    self.send_header("Set-Cookie", "sy_sso_token=pm-one-fixture; Path=/; HttpOnly")
                    self.send_header("Set-Cookie", "secgate_token=pm-two-fixture; Path=/; HttpOnly")
                    self.send_header("Location", outer.pm_origin + ENTRY)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                outer.reply(self, 404)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                self.rfile.read(length)
                path = urlsplit(self.path).path
                outer.pm_calls.append(path)
                outer.pm_headers.append({k: v for k, v in self.headers.items()})
                if path not in ("/api/issue/const", "/api/statistics/get-user-gannt"):
                    outer.reply(self, 404)
                elif not outer.app_cookies(self.headers):
                    outer.reply(self, 401, b'{"code":401}')
                elif path == "/api/statistics/get-user-gannt":
                    outer.reply(self, 200, b'{"code":0,"data":[]}')
                else:
                    outer.reply(self, 200, b'{"code":0,"data":{"current_user":{"nick_name":"sample-account"}}}')

        return Handler


@unittest.skipUnless(auth_loadable(), "sy_sso.auth / sy_sso.bridge 尚未交付：端到端回环用例等待 sso 子任务落盘")
class GatewayLoginTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.servers = FakeServers()
        self.servers.start()
        self.addCleanup(self.servers.stop)
        self.env = {"HOME": str(self.home), "TMPDIR": str(self.home), "PATH": "/usr/bin:/bin",
                    "PYTHONDONTWRITEBYTECODE": "1", "SY_SSO_HOME": str(SKILLS / "sy-sso"),
                    "SY_SSO_ORIGIN": self.servers.gateway_origin, "SY_SSO_GATEWAY_ORIGIN": self.servers.gateway_origin,
                    "SY_PM_ORIGIN": self.servers.pm_origin}

    def cli(self, *args):
        return subprocess.run([str(a) for a in args], capture_output=True, text=True, env=self.env, timeout=30)

    def test_scan_once_then_sy_pm_reuses_the_sy_sso_session(self):
        sso_state = self.home / ".local/state/sy-sso"
        status = self.cli(SSO, "status", "--system", "pm")
        self.assertEqual((status.returncode, json.loads(status.stderr)["code"]), (2, "AUTH_REQUIRED"))
        self.assertNotIn(("POST", "/api/g/sso/login/fsqr"), self.servers.gateway_calls)

        process = subprocess.Popen([str(SSO), "login", "--system", "pm"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, env=self.env)
        try:
            line = process.stderr.readline()
            self.assertTrue(line.startswith("二维码图片："), line)
            png = Path(line.partition("：")[2].strip())
            self.assertEqual(png.read_bytes()[:8], bytes.fromhex("89504e470d0a1a0a"))
            self.servers.scanned = True
            out, err = process.communicate(timeout=20)
        finally:
            self.servers.scanned = True
            if process.poll() is None:
                process.kill()
        self.assertEqual(process.returncode, 0, err)
        self.assertEqual(json.loads(out), {"ok": True, "code": "AUTHENTICATED", "system": "pm"})
        self.assertFalse(png.exists())
        for secret in COOKIE_SECRETS:
            self.assertNotIn(secret, out + err)
        gateway_file = sso_state / "gateway.json"
        self.assertEqual(json.loads(gateway_file.read_text())["cookies"][0]["name"], "sy_sso_token")
        self.assertFalse((self.home / ".local/state/sy-pm").exists() and list((self.home / ".local/state/sy-pm").glob("*.json")))

        status = self.cli(SSO, "status", "--system", "pm")
        self.assertEqual((status.returncode, json.loads(status.stdout)),
                         (0, {"ok": True, "code": "AUTHENTICATED", "system": "pm", "user": "sample-account"}))
        self.servers.gateway_calls.clear()
        self.servers.pm_calls.clear()
        for entry in (PM,):
            pm_status = self.cli(entry, "status")
            self.assertEqual((pm_status.returncode, json.loads(pm_status.stdout), pm_status.stderr),
                             (0, {"ok": True, "code": "AUTHENTICATED", "system": "pm", "user": "sample-account"}, ""))
            for secret in COOKIE_SECRETS:
                self.assertNotIn(secret, pm_status.stdout + pm_status.stderr)
        self.assertEqual(self.servers.gateway_calls, [], "reusing a session must not touch the gateway")
        self.assertEqual(self.servers.pm_calls, ["/api/issue/const"])
        self.servers.pm_calls.clear()
        gantt = self.cli(PM, "user-gantt", "--mine", "--start", "2026-01-05", "--end", "2026-01-11")
        self.assertEqual(gantt.returncode, 0, gantt.stderr)
        self.assertEqual(self.servers.pm_calls[-1], "/api/statistics/get-user-gannt", "--mine reuses the verified user without a const call")
        headers = self.servers.pm_headers[-1]
        self.assertEqual((headers.get("Origin"), headers.get("Referer"), headers.get("Authorization")),
                         (self.servers.pm_origin, self.servers.pm_origin + ENTRY, None))
        self.assertIn("sy_sso_token=pm-one-fixture", headers.get("Cookie", ""))
        self.assertNotIn("pm-one-fixture", gantt.stdout + gantt.stderr)

    def test_status_never_starts_a_login(self):
        r = self.cli(PM, "status")
        self.assertEqual((r.returncode, r.stdout, json.loads(r.stderr)["code"]), (2, "", "AUTH_REQUIRED"))
        self.assertNotIn("二维码", r.stderr)
        self.assertEqual(self.servers.gateway_calls, [])


if __name__ == "__main__":
    unittest.main()
