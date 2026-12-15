"""Unit coverage of the general-SSO flow split out of auth.py (reference internal/wharf/client.go:280-384, sso/login.go)."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sy_sso.common import Failure  # noqa: E402
from sy_sso.gateway import _Http  # noqa: E402
from sy_sso import legacy, qr  # noqa: E402
from sy_sso.legacy import _Legacy  # noqa: E402


SPEC = {"entry_path": "/dev/mp", "callback_path": "/_/auth/callback", "app_cookies": ("secgate_token", "sy_infra_token")}
BASE = "https://wharf.sy.soyoung.com"
SSO = "https://sso.sy.soyoung.com"


class FakeSso:
    def __init__(self, status, location):
        self.origin, self.status, self.location, self.sent = SSO, status, location, None
        self.requests = 0

    def redirect(self, path, headers=None):
        self.requests += 1
        self.sent = (path, headers)
        return self.status, self.location


def flow(sso, cookies=()):
    app = _Http(BASE, referer=BASE + "/dev/mp")
    app.managed = lambda: list(cookies)
    return _Legacy(SPEC, app, sso, None), app


class AuthorizeTest(unittest.TestCase):
    def test_authorize_sends_the_token_header_and_the_registered_parameters(self):
        sso = FakeSso(302, BASE + "/_/auth/callback?code=c&state=" + BASE + "/dev/mp")
        f, _ = flow(sso)
        self.assertEqual(f.authorize("tok"), BASE + "/_/auth/callback?code=c&state=" + BASE + "/dev/mp")
        path, headers = sso.sent
        self.assertEqual(headers, {"Oauth_token": "tok"})
        for key, value in (("response_type", "code"), ("client_id", "wharf_sy_soyoung_com"), ("score", "read"),
                           ("redirect_uri", BASE + "/_/auth/callback"), ("state", BASE + "/dev/mp")):
            self.assertIn(key + "=" + legacy.urlencode({key: value}).split("=")[1], path)

    def test_401_and_the_login_page_redirect_are_auth_required(self):
        for status, location in ((401, None), (302, SSO + "/user/login"), (302, SSO + "/user/login?x=1")):
            with self.subTest(status=status, location=location):
                sso = FakeSso(status, location)
                with self.assertRaises(Failure) as caught:
                    flow(sso)[0].authorize("tok")
                self.assertEqual(caught.exception.code, "AUTH_REQUIRED")

    def test_other_statuses_are_request_errors(self):
        for status, location in ((500, None), (200, BASE + "/x"), (303, BASE + "/_/auth/callback")):
            with self.subTest(status=status):
                with self.assertRaises(Failure) as caught:
                    flow(FakeSso(status, location))[0].authorize("tok")
                self.assertEqual(caught.exception.code, "REQUEST_ERROR")


class ExchangeTest(unittest.TestCase):
    """validateCallback of wharf/client.go:365-384 and the gateway cookie requirement at 358-360."""

    def callback(self, cookies=(("secgate_token", "g"),)):
        f, app = flow(FakeSso(302, None), [{"name": n, "value": v} for n, v in cookies])
        app.step = lambda method, target: (302, BASE + "/dev/mp", b"")
        return f

    def test_valid_callback_follows_to_the_entry_page_with_the_gateway_cookie(self):
        self.callback().exchange(BASE + "/_/auth/callback?code=c")
        self.callback().exchange(BASE + "/_/auth/callback?code=c&state=" + BASE + "/dev/mp")

    def test_callback_shape_is_validated(self):
        for url in ("https://evil.example/_/auth/callback?code=c", BASE + "/other?code=c", BASE + "/_/auth/callback?code=c&x=1",
                    BASE + "/_/auth/callback?code=c&state=other", BASE + "/_/auth/callback?code=c&error=x", BASE + "/_/auth/callback?code=",
                    BASE + "/_/auth/callback?code=c&code=d", BASE + "/_/auth/callback?code=%ZZ"):
            with self.subTest(url=url):
                with self.assertRaises(Failure) as caught:
                    self.callback().exchange(url)
                self.assertEqual(caught.exception.code, "REQUEST_ERROR")

    def test_missing_gateway_cookie_after_the_callback_is_auth_required(self):
        with self.assertRaises(Failure) as caught:
            self.callback(cookies=()).exchange(BASE + "/_/auth/callback?code=c")
        self.assertEqual(caught.exception.code, "AUTH_REQUIRED")


class ScanRetryTest(unittest.TestCase):
    """WaitForScan tolerates at most two retryable failures (sso/login.go:22-31, 59-66)."""

    def test_poll_failures_are_retried_twice_then_surface(self):
        attempts = []

        class Client:
            origin = SSO

            def __init__(self, *args, **kwargs):
                pass

            def start(self):
                return "https://open.feishu.cn/x", "instance"

            def poll(self, instance):
                attempts.append(1)
                if len(attempts) < 3:
                    raise Failure("REQUEST_ERROR")
                return "finished:grant"

            def exchange(self, grant, visitor):
                return None, "issued"

            def identity(self, token):
                return "user", None

            def cookies(self):
                return []

        with patch.object(legacy, "Client", Client), patch.object(qr, "show_qr", lambda url, output: _noop()), \
                patch.object(qr.time, "sleep", lambda s: None):
            saved = legacy.scan(FakeSso(0, None), None, interval=0, timeout=5, output=None, confirm=lambda *a: None)
        self.assertEqual((len(attempts), saved["user"], saved["token"]), (3, "user", "issued"))

    def test_a_third_poll_failure_is_reported(self):
        class Client:
            origin = SSO

            def __init__(self, *args, **kwargs):
                pass

            def start(self):
                return "https://open.feishu.cn/x", "instance"

            def poll(self, instance):
                raise Failure("REQUEST_ERROR")

        with patch.object(legacy, "Client", Client), patch.object(qr, "show_qr", lambda url, output: _noop()), \
                patch.object(qr.time, "sleep", lambda s: None):
            with self.assertRaises(Failure) as caught:
                legacy.scan(FakeSso(0, None), None, interval=0, timeout=5, output=None, confirm=lambda *a: None)
        self.assertEqual(caught.exception.code, "REQUEST_ERROR")

    def test_non_request_errors_are_not_retried(self):
        class Client:
            origin = SSO

            def __init__(self, *args, **kwargs):
                pass

            def start(self):
                return "https://open.feishu.cn/x", "instance"

            def poll(self, instance):
                raise Failure("AUTH_REQUIRED")

        with patch.object(legacy, "Client", Client), patch.object(qr, "show_qr", lambda url, output: _noop()):
            with self.assertRaises(Failure) as caught:
                legacy.scan(FakeSso(0, None), None, interval=0, timeout=5, output=None, confirm=lambda *a: None)
        self.assertEqual(caught.exception.code, "AUTH_REQUIRED")


class _noop:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


if __name__ == "__main__":
    unittest.main()
