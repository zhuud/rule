"""Loopback end-to-end through the real sy_sso.auth: Wharf logs in over the general SSO, then sy-wharf reuses that session."""
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

SKILLS = Path(__file__).resolve().parents[2]
SSO = SKILLS / "sy-sso/bin/sy-sso"
WHARF = SKILLS / "sy-wharf/bin/sy-wharf"
SSO_AUTH = SKILLS / "sy-sso/sy_sso/auth.py"
ENTRY = "/dev/mp"
INFRA = "wharf-infra-fixture-e2e"
GATE = "wharf-gate-fixture-e2e"
ISSUED = "test-only-issued-e2e"
ROTATED = "test-only-rotated-e2e"
SECRETS = (INFRA, GATE, ISSUED, ROTATED, "sso-code-fixture-e2e")
COMMIT = "a" * 40


def real_sso_loadable():
    """The real sy_sso.auth drives the general SSO; until it lands the end-to-end case is skipped, not failed."""
    if not SSO_AUTH.is_file():
        return False
    home = str(SSO_AUTH.parents[1])
    try:
        if home not in sys.path:
            sys.path.insert(0, home)
        from sy_sso import auth  # loaded as a package submodule so its relative imports resolve
        return callable(getattr(auth, "app_session", None))
    except Exception:
        return False


class FakeWorld:
    """Fake general SSO and fake Wharf on 127.0.0.1; synthetic data only, no real domain is contacted."""

    def __init__(self):
        self.origin = {}
        self.scanned = False
        self.issued = set()
        self.counter = 0
        self.wharf_calls = []
        self.authorizations = []
        self.profile_authorizations = []

    def start(self):
        for name, handler in (("sso", self.sso_handler()), ("wharf", self.wharf_handler())):
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
            self.origin[name] = "http://127.0.0.1:%d" % server.server_port
            setattr(self, name, server)

    def stop(self):
        for server in (self.sso, self.wharf):
            server.shutdown()
            server.server_close()

    @staticmethod
    def reply(handler, status, body=b"", content_type="application/json", cookies=(), location=None):
        handler.send_response(status)
        for cookie in cookies:
            handler.send_header("Set-Cookie", cookie)
        if location:
            handler.send_header("Location", location)
        if status != 302 or body:
            handler.send_header("Content-Type", content_type)
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        if body:
            handler.wfile.write(body)

    def json(self, handler, status, payload, cookies=()):
        self.reply(handler, status, json.dumps(payload).encode(), cookies=cookies)

    def logged(self, headers):
        return headers.get("oauth_token") in (ISSUED, ROTATED)

    def has(self, headers, *names):
        jar = {}
        for part in headers.get("Cookie", "").split(";"):
            name, sep, value = part.strip().partition("=")
            if sep:
                jar[name] = value
        return all(jar.get(name) for name in names)

    def sso_handler(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_):
                pass

            def body(self):
                length = int(self.headers.get("Content-Length", 0))
                return self.rfile.read(length) if length else b""

            def do_GET(self):
                url = urlsplit(self.path)
                if url.path == "/generatefsqr":
                    return outer.json(self, 200, {"code": 0, "payload": {
                        "url": "https://open.feishu.cn/open-apis/authen/v1/index?" + urlencode({
                            "app_id": "fixture-app", "state": "test-only-value-e2e",
                            "redirect_uri": "https://sso.sy.soyoung.com/fixture-callback"}), "instance": "issued-by-fixture-e2e"}},
                        cookies=["scan=fixture-e2e; Path=/; HttpOnly"])
                if url.path == "/userinfo":
                    if not outer.logged(self.headers):
                        return outer.json(self, 200, {"code": 100, "payload": None})
                    return outer.json(self, 200, {"code": 0, "payload": {"username": "employee", "oauth_token": ROTATED}})
                if url.path == "/authorize":
                    q = parse_qs(url.query)
                    target = q.get("redirect_uri", [""])[0].rsplit("/_/auth/callback", 1)[0]
                    if (not outer.logged(self.headers) or q.get("response_type") != ["code"] or q.get("client_id") != ["wharf_sy_soyoung_com"]
                            or q.get("score") != ["read"] or q.get("redirect_uri") != [target + "/_/auth/callback"]
                            or q.get("state") != [target + ENTRY]):
                        return outer.reply(self, 400)
                    outer.counter += 1
                    code = "sso-code-fixture-e2e-%d" % outer.counter
                    outer.issued.add(code)
                    return outer.reply(self, 302, location=target + "/_/auth/callback?" + urlencode({"code": code, "state": q["state"][0]}))
                return outer.reply(self, 404)

            def do_POST(self):
                url = urlsplit(self.path)
                self.body()
                if url.path == "/checkfsscan":
                    return outer.json(self, 200, {"code": 0, "payload": "finished:fixture-confirmed" if outer.scanned else "scanned"})
                if url.path == "/loginbyfsscan":
                    return outer.json(self, 200, {"code": 0, "payload": {"oauth_token": ISSUED, "username": "employee"}})
                return outer.reply(self, 404)

        return Handler

    def wharf_handler(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_):
                pass

            def do_GET(self):
                url = urlsplit(self.path)
                q = {k: v if len(v) > 1 else v[0] for k, v in parse_qs(url.query).items()}
                outer.wharf_calls.append((url.path, q))
                if url.path == "/_/auth/callback":
                    code = parse_qs(url.query).get("code", [""])[0]
                    if code not in outer.issued:
                        return outer.reply(self, 403)
                    outer.issued.discard(code)
                    return outer.reply(self, 302, location=outer.origin["wharf"] + ENTRY,
                                       cookies=["secgate_token=%s; Path=/; HttpOnly" % GATE, "sy_infra_token=%s; Path=/; HttpOnly" % INFRA])
                if url.path == "/dev/mp":
                    return outer.reply(self, 200, b"<html>mp</html>", "text/html") if outer.has(self.headers, "secgate_token") else outer.reply(self, 401)
                if url.path == "/api/user/profile":
                    # profile 只带 Cookie，不带 Authorization；sy-sso 用它验证身份并重建 sy_infra_token。
                    outer.profile_authorizations.append(self.headers.get("Authorization"))
                    if self.headers.get("Authorization"):
                        return outer.reply(self, 401)
                    if not outer.has(self.headers, "secgate_token"):
                        return outer.reply(self, 401)
                    return outer.json(self, 200, {"errorCode": 0, "responseData": {"uid": "sample-uid"}},
                                      cookies=["sy_infra_token=%s; Path=/; HttpOnly" % INFRA])
                # 业务请求：Authorization 必须是 sy_infra_token 原值，无 Bearer；否则 401。
                outer.authorizations.append((url.path, self.headers.get("Authorization")))
                if self.headers.get("Authorization") != INFRA or self.headers.get("Authorization", "").startswith("Bearer"):
                    return outer.reply(self, 401)
                if url.path == "/api/dev/app/list":
                    rows = [{"uuid": "app", "name": "示例应用", "business": {"uuid": "qzy", "name": "示例业务"},
                             "gitrepo_http": "https://gitlab.sy.soyoung.com/grp/repo.git", "gitrepo": "git@gitlab.sy.soyoung.com:grp/repo.git"}]
                    page, size = int(q["page"]), int(q["pagesize"])
                    return outer.json(self, 200, {"errorCode": 0, "responseData": {"page": page, "pagesize": size, "total": len(rows), "data": rows[(page - 1) * size:page * size]}})
                if url.path == "/api/dev/app/info":
                    return outer.json(self, 200, {"errorCode": 0, "responseData": {"app": {"uuid": "app", "name": "示例应用", "business": {"uuid": "qzy"},
                                                                                          "gitrepo": {"repo_src": "git@gitlab.sy.soyoung.com:grp/repo.git"}, "config": {}}}})
                if url.path == "/api/dev/instance/list":
                    rows = [{"instance": "test-rpc", "env": {"name": "test", "label": "测试"}, "cluster": {"cluster": "test", "name": "测试集群"},
                             "ns": "go-rpc", "workload": "Deployment", "status": 1, "version": {"branch": "master", "commit_id": COMMIT}, "updated_at": 1}]
                    page, size = int(q["page"]), int(q["pagesize"])
                    return outer.json(self, 200, {"errorCode": 0, "responseData": {"page": page, "pagesize": size, "total": len(rows), "data": rows[(page - 1) * size:page * size]}})
                return outer.reply(self, 404)

        return Handler


@unittest.skipUnless(real_sso_loadable(), "sy_sso.auth 不可加载：端到端回环用例等待 sy-sso 子任务落盘")
class SsoLoginTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.world = FakeWorld()
        self.world.start()
        self.addCleanup(self.world.stop)
        self.env = {"HOME": str(self.home), "TMPDIR": str(self.home), "PATH": "/usr/bin:/bin",
                    "PYTHONDONTWRITEBYTECODE": "1", "SY_SSO_HOME": str(SKILLS / "sy-sso"),
                    "SY_SSO_ORIGIN": self.world.origin["sso"], "SY_WHARF_ORIGIN": self.world.origin["wharf"]}

    def cli(self, *args):
        return subprocess.run([str(a) for a in args], capture_output=True, text=True, env=self.env, timeout=30)

    def login_once(self, entry=SSO):
        status = self.cli(SSO, "status", "--system", "wharf")
        self.assertEqual((status.returncode, json.loads(status.stderr)["code"]), (2, "AUTH_REQUIRED"))
        argv = [str(entry), "login"] + (["--system", "wharf"] if entry == SSO else [])
        process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env)
        try:
            line = process.stderr.readline()
            self.assertTrue(line.startswith("二维码图片："), line)
            self.world.scanned = True
            out, err = process.communicate(timeout=20)
        finally:
            self.world.scanned = True
            if process.poll() is None:
                process.kill()
        self.assertEqual(process.returncode, 0, err)
        self.assertEqual(json.loads(out), {"ok": True, "code": "AUTHENTICATED", "system": "wharf"})
        for secret in SECRETS:
            self.assertNotIn(secret, out + err)

    def test_real_sy_sso_session_sends_raw_authorization_to_wharf(self):
        self.login_once(WHARF)
        calls = [(p, q) for p, q in self.world.wharf_calls if p == "/api/user/profile"]
        self.assertEqual(len(calls), 1, "login verifies identity exactly once via profile")

        self.world.wharf_calls.clear()
        self.world.authorizations.clear()
        self.world.profile_authorizations.clear()
        located = self.cli(WHARF, "locate", "--git-url", "git@gitlab.sy.soyoung.com:grp/repo.git")
        self.assertEqual(located.returncode, 0, located.stderr)
        out = json.loads(located.stdout)
        self.assertEqual((out["match"], out["applications"][0]["app"]), ("repository", "app"))
        # 参考 client.go:386-402：除 profile 外的每个业务请求都带 Authorization: <sy_infra_token 原值>。
        # locate 与参考一致只走 app/list + instance/list，不额外请求 app/info。
        self.assertEqual({p for p, _ in self.world.authorizations}, {"/api/dev/app/list", "/api/dev/instance/list"})
        self.assertEqual({auth for _, auth in self.world.authorizations}, {INFRA})
        self.assertFalse(any((auth or "").startswith("Bearer ") for _, auth in self.world.authorizations))
        # 新进程复用会话时 sy-sso 只做一次 profile 验证（不带 Authorization），不触碰 SSO。
        self.assertEqual(self.world.profile_authorizations, [None])
        for secret in SECRETS:
            self.assertNotIn(secret, located.stdout + located.stderr)

        # sy-sso 签发的应用 token 过期后，profile 用有效的 secgate_token 重建它；业务请求随之恢复。
        state = self.home / ".local/state/sy-sso"
        for name in state.glob("app-wharf*.json"):
            record = json.loads(name.read_text())
            record["cookies"] = [c for c in record["cookies"] if c["name"] != "sy_infra_token"] + [
                dict(next(c for c in record["cookies"] if c["name"] == "secgate_token"), name="sy_infra_token", value=INFRA, expires=1)]
            name.write_text(json.dumps(record))
        self.world.authorizations.clear()
        self.world.profile_authorizations.clear()
        again = self.cli(WHARF, "locate", "--git-url", "git@gitlab.sy.soyoung.com:grp/repo.git")
        # 过期的 sy_infra_token 被跳过后，profile 用有效的 secgate_token 重建它（docs/wharf-sso-login-flow.md）。
        self.assertEqual(self.world.profile_authorizations, [None])
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual({auth for _, auth in self.world.authorizations}, {INFRA})
        for secret in SECRETS:
            self.assertNotIn(secret, again.stdout + again.stderr)

    def test_status_only_performs_the_sy_sso_profile_check(self):
        self.login_once()
        self.world.wharf_calls.clear()
        status = self.cli(WHARF, "status")
        self.assertEqual((status.returncode, json.loads(status.stdout), status.stderr),
                         (0, {"ok": True, "code": "AUTHENTICATED", "system": "wharf", "user": "sample-uid"}, ""), status.stderr)
        self.assertEqual([path for path, _ in self.world.wharf_calls], ["/api/user/profile"])


if __name__ == "__main__":
    unittest.main()
