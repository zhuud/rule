"""回环授权链路：用 sy-sso 的网关会话静默换取 Lite 应用会话，绝不弹码。"""

import os
import stat
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support  # noqa: E402

from sy_sso.common import Failure  # noqa: E402
from sy_lite import auth as lite_auth  # noqa: E402
from sy_lite import store  # noqa: E402
from sy_lite.auth import Session, logged_out  # noqa: E402
from sy_lite.common import LiteError  # noqa: E402
from sy_lite.http import Jar  # noqa: E402


class GatewaySession:
    def __init__(self, token):
        self.origin = "https://app.example.invalid"
        self.user = "fixture-user"
        self.token = token

    def cookies(self):
        if not self.token:
            return []
        return [{"name": "sy_sso_token", "value": self.token, "path": "/", "expires": None}]

    def cookie_values(self):
        return [row["value"] for row in self.cookies()]


class FlowTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.lite = support.FakeLite().start()
        self.addCleanup(self.lite.stop)
        env = patch.dict(os.environ, HOME=str(self.home), SY_LITE_ORIGIN=self.lite.app_origin, SY_SSO_HOME="")
        env.start()
        self.addCleanup(env.stop)
        self.token = support.GATEWAY_TOKEN
        self.systems = []
        self.failure = None
        sso = patch.object(lite_auth, "load_sso", self._sso)
        sso.start()
        self.addCleanup(sso.stop)
        self.session = Session()

    def _sso(self):
        def app_session(system):
            self.systems.append(system)
            if self.failure is not None:
                raise Failure(self.failure)
            return GatewaySession(self.token)
        return types.SimpleNamespace(auth=types.SimpleNamespace(app_session=app_session))

    def session_file(self):
        return self.home / ".local/state/sy-lite" / store.FILE

    def test_authorize_exchanges_gateway_session(self):
        jar, user, _, _ = self.session.authorize("/proto/page.html")
        self.assertEqual(user, "fixture-user")
        self.assertTrue(jar.has("sy_sso_token", "secgate_token"))
        record = store.load(self.lite.app_origin)
        self.assertEqual(record["origin"], self.lite.app_origin)
        self.assertEqual(sorted(row["name"] for row in record["cookies"]), ["secgate_token", "sy_sso_token"])
        self.assertEqual(stat.S_IMODE(self.session_file().stat().st_mode), 0o600)
        self.assertEqual(self.lite.gateway_paths(), ["/api/g/sso/login/api/authorize", "/api/g/sso/login/system"])
        self.assertNotIn("/api/g/sso/login/fsqr", self.lite.gateway_paths())
        for secret in support.FIXTURE_SECRETS:
            self.assertTrue(any(secret in value for value in self.session.secrets), secret)

    def test_scan_required_only_reports_hint(self):
        self.lite.gateway_logged_in = False
        with self.assertRaises(LiteError) as ctx:
            self.session.authorize("/proto/page.html")
        self.assertEqual(ctx.exception.code, "AUTH_REQUIRED")
        self.assertEqual(ctx.exception.details.get("hint"), "sy-sso login --system pm")
        self.assertNotIn("/api/g/sso/login/fsqr", self.lite.gateway_paths())
        self.assertNotIn("/api/g/sso/login/fsscan", self.lite.gateway_paths())
        self.assertIsNone(store.load(self.lite.app_origin))

    def test_missing_gateway_token_needs_login(self):
        self.token = ""
        with self.assertRaises(LiteError) as ctx:
            self.session.authorize("/proto/page.html")
        self.assertEqual(ctx.exception.code, "AUTH_REQUIRED")
        self.assertEqual(self.lite.gateway_calls, [])
        self.assertEqual(self.systems, ["pm", "sqlquery"])

    def test_falls_back_to_sqlquery(self):
        def mixed():
            def app_session(system):
                self.systems.append(system)
                if system == "pm":
                    raise Failure("AUTH_REQUIRED")
                return GatewaySession(self.token)
            return types.SimpleNamespace(auth=types.SimpleNamespace(app_session=app_session))
        with patch.object(lite_auth, "load_sso", mixed):
            jar, _, _, _ = self.session.authorize("/proto/page.html")
        self.assertTrue(jar.has("sy_sso_token", "secgate_token"))
        self.assertEqual(self.systems, ["pm", "sqlquery"])

    def test_other_sso_failure_is_not_swallowed(self):
        self.failure = "REQUEST_ERROR"
        with self.assertRaises(LiteError) as ctx:
            self.session.authorize("/proto/page.html")
        self.assertEqual(ctx.exception.code, "REQUEST_ERROR")
        self.assertEqual(self.systems, ["pm"])

    def test_sso_without_app_session_is_dependency_missing(self):
        with patch.object(lite_auth, "load_sso", lambda: types.SimpleNamespace(auth=types.SimpleNamespace())):
            with self.assertRaises(LiteError) as ctx:
                self.session.authorize("/proto/page.html")
        self.assertEqual(ctx.exception.code, "DEPENDENCY_MISSING")

    def test_session_without_cookies_is_dependency_missing(self):
        with patch.object(lite_auth, "load_sso", lambda: types.SimpleNamespace(
                auth=types.SimpleNamespace(app_session=lambda system: object()))):
            with self.assertRaises(LiteError) as ctx:
                self.session.authorize("/proto/page.html")
        self.assertEqual(ctx.exception.code, "DEPENDENCY_MISSING")

    def test_malformed_callback_is_protocol_error(self):
        self.lite.malformed_callback = True
        with self.assertRaises(LiteError) as ctx:
            self.session.authorize("/proto/page.html")
        self.assertEqual(ctx.exception.code, "REQUEST_ERROR")

    def test_stored_session_is_reused_without_gateway(self):
        self.session.authorize("/proto/page.html")
        calls = len(self.lite.gateway_calls)
        jar, user = self.session.jar()
        self.assertEqual(user, "fixture-user")
        self.assertFalse(logged_out(self.session.probe("/", jar)))
        self.assertTrue(logged_out(self.session.probe("/", Jar(self.lite.app_origin))))
        self.assertEqual(len(self.lite.gateway_calls), calls)

    def test_session_of_another_origin_is_ignored(self):
        self.session.authorize("/proto/page.html")
        self.assertEqual(Session(origin="https://other.example.invalid").jar(), (None, ""))

    def test_session_file_must_stay_private(self):
        self.session.authorize("/proto/page.html")
        os.chmod(self.session_file(), 0o644)
        with self.assertRaises(LiteError) as ctx:
            self.session.jar()
        self.assertEqual(ctx.exception.code, "LOCAL_ERROR")
