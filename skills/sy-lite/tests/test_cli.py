"""命令行端到端：退出码、单行 JSON、脱敏与会话文件权限，全部走回环假服务。"""

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support  # noqa: E402

BIN = support.ROOT / "bin" / "sy-lite"


class CliTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.sso = support.write_fake_sso(self.home / "fake-sso")
        self.lite = support.FakeLite().start()
        self.addCleanup(self.lite.stop)

    def run_cli(self, *args, gateway_token=support.GATEWAY_TOKEN, sso_home=None):
        env = {"HOME": str(self.home), "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
               "SY_SSO_HOME": str(sso_home or self.sso), "SY_LITE_ORIGIN": self.lite.app_origin,
               "PYTHONDONTWRITEBYTECODE": "1"}
        if gateway_token:
            env["SY_LITE_FIXTURE_GATEWAY"] = gateway_token
        return subprocess.run([sys.executable, "-B", "-S", str(BIN), *args], capture_output=True, env=env, timeout=60)

    def assert_no_secret(self, *payloads):
        for payload in payloads:
            for secret in support.FIXTURE_SECRETS:
                self.assertNotIn(secret, payload)

    def session_file(self):
        return self.home / ".local/state/sy-lite" / "session.json"

    def test_status_without_session_does_not_authorize(self):
        result = self.run_cli("status")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, b"")
        payload = json.loads(result.stderr)
        self.assertEqual((payload["ok"], payload["code"]), (False, "AUTH_REQUIRED"))
        self.assertEqual(payload["hint"], "sy-sso login --system pm")
        self.assertEqual(self.lite.gateway_calls, [])

    def test_login_then_status(self):
        login = self.run_cli("login")
        self.assertEqual(login.returncode, 0, login.stderr)
        payload = json.loads(login.stdout)
        self.assertEqual((payload["ok"], payload["code"], payload["system"], payload["user"]),
                         (True, "AUTHENTICATED", "lite", "fixture-user"))
        self.assertEqual(login.stdout.count(b"\n"), 1)
        self.assertEqual(stat.S_IMODE(self.session_file().stat().st_mode), 0o600)
        status = self.run_cli("status")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertTrue(json.loads(status.stdout)["ok"])
        self.assert_no_secret(login.stdout.decode(), login.stderr.decode(),
                              status.stdout.decode(), status.stderr.decode())
        self.assertNotIn("/api/g/sso/login/fsqr", self.lite.gateway_paths())

    def test_get_page_body_and_output_summary(self):
        page = self.run_cli("get", "/proto/page.html")
        self.assertEqual(page.returncode, 0, page.stderr)
        self.assertEqual(page.stdout, support.PAGE)
        target = self.home / "page.html"
        summary = self.run_cli("get", "/proto/page.html", "--output", str(target))
        self.assertEqual(summary.returncode, 0, summary.stderr)
        payload = json.loads(summary.stdout)
        self.assertEqual((payload["ok"], payload["status"], payload["bytes"]), (True, 200, len(support.PAGE)))
        self.assertIn("text/html", payload["content_type"])
        self.assertTrue(payload["output"].endswith("page.html"))
        self.assertEqual(Path(payload["output"]).read_bytes(), support.PAGE)
        self.assert_no_secret(summary.stdout.decode(), summary.stderr.decode())

    def test_get_relative_asset(self):
        script = self.run_cli("get", "./app.js?v=fixture", "--base", "/proto/page.html")
        self.assertEqual(script.returncode, 0, script.stderr)
        self.assertEqual(script.stdout, support.APP_JS)
        style = self.run_cli("get", "styles.css", "--base", self.lite.app_origin + "/proto/page.html")
        self.assertEqual(style.returncode, 0, style.stderr)
        self.assertEqual(style.stdout, support.STYLES)

    def test_get_follows_same_origin_redirect(self):
        result = self.run_cli("get", "/loop")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, support.PAGE)

    def test_get_reports_http_errors(self):
        missing = self.run_cli("get", "/missing")
        self.assertEqual(missing.returncode, 1)
        self.assertEqual(missing.stdout, b"")
        self.assertEqual(json.loads(missing.stderr)["code"], "HTTP_ERROR")
        self.assertEqual(json.loads(missing.stderr)["status"], 404)
        elsewhere = self.run_cli("get", "/elsewhere")
        self.assertEqual(elsewhere.returncode, 1)
        payload = json.loads(elsewhere.stderr)
        self.assertEqual((payload["code"], payload["status"], payload["location_path"]), ("HTTP_ERROR", 302, "/other"))

    def test_get_without_session_reuses_auth_responses(self):
        result = self.run_cli("get", "/proto/page.html")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, support.PAGE)
        self.assertEqual([call.split("?")[0] for call in self.lite.app_calls],
                         ["/proto/page.html", "/_/auth/callback", "/proto/page.html"])

    def test_login_with_lite_down_is_not_success(self):
        self.assertEqual(self.run_cli("login").returncode, 0)
        self.lite.down = True
        for command in ("login", "status"):
            result = self.run_cli(command)
            self.assertEqual(result.returncode, 1, command)
            self.assertEqual(json.loads(result.stderr)["code"], "REQUEST_ERROR")

    def test_get_reauthorizes_expired_session(self):
        self.assertEqual(self.run_cli("login").returncode, 0)
        record = json.loads(self.session_file().read_text())
        for row in record["cookies"]:
            row["value"] = "expired-fixture"
        self.session_file().write_text(json.dumps(record))
        result = self.run_cli("get", "/proto/page.html")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, support.PAGE)

    def test_login_without_gateway_session_never_scans(self):
        result = self.run_cli("login", gateway_token="")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stderr)["code"], "AUTH_REQUIRED")
        self.assertEqual(self.lite.gateway_calls, [])
        self.lite.gateway_logged_in = False
        scanned = self.run_cli("login")
        self.assertEqual(scanned.returncode, 2)
        self.assertEqual(json.loads(scanned.stderr)["code"], "AUTH_REQUIRED")
        self.assertNotIn("/api/g/sso/login/fsqr", self.lite.gateway_paths())
        self.assertNotIn("/api/g/sso/login/fsscan", self.lite.gateway_paths())

    def test_invalid_input(self):
        for args in (("get", "./app.js"), ("get", "https://other.example/x"), ("get", "/a#frag"), ("get", ""), ()):
            result = self.run_cli(*args)
            self.assertEqual(result.returncode, 2, args)
            self.assertEqual(result.stdout, b"")
            self.assertEqual(json.loads(result.stderr)["code"], "INVALID_INPUT", args)

    def test_missing_sso_is_dependency_missing(self):
        empty = self.home / "empty"
        empty.mkdir()
        result = self.run_cli("status", sso_home=empty)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stderr)["code"], "DEPENDENCY_MISSING")

    def test_loose_session_file_is_local_error(self):
        self.assertEqual(self.run_cli("login").returncode, 0)
        os.chmod(self.session_file(), 0o644)
        result = self.run_cli("status")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stderr)["code"], "LOCAL_ERROR")
