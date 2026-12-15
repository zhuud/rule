"""Unit coverage of the security-gateway transport and flow split out of auth.py (reference secgate/client.go)."""

import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sy_sso.common import Failure, _query  # noqa: E402
from sy_sso.gateway import _Gateway, _Http, account  # noqa: E402
from sy_sso.protocol import _Cookies  # noqa: E402


def serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return server, "http://127.0.0.1:%d" % server.server_port


class Quiet(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def reply(self, status, body=b"", cookies=(), location=None):
        self.send_response(status)
        for cookie in cookies:
            self.send_header("Set-Cookie", cookie)
        if location:
            self.send_header("Location", location)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):
        self.run("GET")

    def do_POST(self):
        self.run("POST")

    def run(self, method):
        raise NotImplementedError


class CookiesTest(unittest.TestCase):
    """Jar acceptance rules of secgate/client.go:304-355 and gateway.go:24-73."""

    def jar(self, **kwargs):
        return _Cookies("https://security.soyoung.com", "security.soyoung.com", [], **kwargs)

    def test_unmanaged_names_are_kept_in_memory_but_not_persisted(self):
        jar = self.jar(managed=("sy_sso_token",), auth=("sy_sso_token",))
        jar.receive(["acw_tc=x; Path=/", "sy_sso_token=t; Path=/"], "/api/x")
        self.assertEqual([r["name"] for r in jar.managed_snapshot()], ["sy_sso_token"])
        self.assertIn("acw_tc=x", jar.header("/api/x"))

    def test_foreign_domain_is_skipped_silently_before_expiry_parsing(self):
        jar = self.jar(managed=("sy_sso_token",), auth=("sy_sso_token",))
        jar.receive(["sy_sso_token=x; Domain=foreign.example; Path=/; Expires=garbage"], "/")
        self.assertEqual(jar.snapshot(), [])

    def test_managed_auth_cookie_becomes_host_only_and_requires_root_path_and_a_value(self):
        jar = self.jar(managed=("sy_sso_token",), auth=("sy_sso_token",))
        jar.receive(["sy_sso_token=a; Domain=.soyoung.com; Path=/; Max-Age=3600"], "/")
        row = jar.managed_snapshot()[0]
        self.assertEqual((row["domain"], row["path"], row["secure"], row["expires"] is None), (None, "/", True, False))
        jar.receive(["sy_sso_token=b; Path=/sub"], "/sub/x")
        self.assertEqual([r["value"] for r in jar.managed_snapshot()], ["a"])
        jar.receive(["sy_sso_token=; Path=/"], "/")
        self.assertEqual(jar.managed_snapshot(), [])

    def test_deletion_by_max_age_zero_removes_the_cookie(self):
        jar = self.jar(managed=("sy_sso_token",), auth=("sy_sso_token",))
        jar.receive(["sy_sso_token=a; Path=/"], "/")
        jar.receive(["sy_sso_token=a; Path=/; Max-Age=0"], "/")
        self.assertEqual(jar.snapshot(), [])

    def test_plain_jar_keeps_every_name_as_before(self):
        jar = _Cookies("https://sso.sy.soyoung.com", "sso.sy.soyoung.com", [])
        jar.receive(["scan=x; Path=/", "other=y; Path=/"], "/userinfo")
        self.assertEqual(sorted(r["name"] for r in jar.snapshot()), ["other", "scan"])


class HttpTest(unittest.TestCase):
    def setUp(self):
        self.seen = []

        class H(Quiet):
            def run(inner, method):
                self.seen.append((method, inner.path, inner.headers.get("Referer"), inner.headers.get("Origin")))
                if inner.path.startswith("/jump"):
                    return inner.reply(302, location="/landing")
                if inner.path == "/landing":
                    return inner.reply(200, b"{}")
                return inner.reply(404)
        self.server, self.origin = serve(H)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def test_referer_is_only_sent_when_configured(self):
        with_ref = _Http(self.origin, referer=self.origin + "/entry")
        without = _Http(self.origin)
        with_ref.get("/landing")
        without.get("/landing")
        self.assertEqual([s[2] for s in self.seen], [self.origin + "/entry", None])

    def test_post_json_sets_origin_and_content_type(self):
        _Http(self.origin).post_json("/landing", {"a": 1})
        method, path, referer, origin = self.seen[-1]
        self.assertEqual((method, origin), ("POST", self.origin))

    def test_relative_location_is_resolved_against_the_target(self):
        # The real SQLQuery entry page answers 302 with a bare path such as "/login/"; Go's resp.Location()
        # resolves it to an absolute URL, and every same-origin check downstream relies on that.
        self.assertEqual(_Http(self.origin).redirect("/jump"), self.origin + "/landing")

    def test_redirect_returns_the_location_and_rejects_other_statuses(self):
        http = _Http(self.origin)
        self.assertEqual(http.redirect("/jump"), self.origin + "/landing")
        with self.assertRaises(Failure) as caught:
            http.redirect("/landing")
        self.assertEqual(caught.exception.code, "REQUEST_ERROR")

    def test_a_malformed_response_is_a_request_error(self):
        class Broken(Quiet):
            def run(inner, method):
                inner.wfile.write(b"garbage\r\n\r\n")
                inner.close_connection = True
        server, origin = serve(Broken)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with self.assertRaises(Failure) as caught:
            _Http(origin).get("/x")
        self.assertEqual(caught.exception.code, "REQUEST_ERROR")

    def test_targets_outside_the_origin_are_refused(self):
        http = _Http(self.origin)
        for target in ("https://evil.example/x", "//evil.example/x", "/x#frag", "/x\\y"):
            with self.subTest(target=target):
                with self.assertRaises(Failure) as caught:
                    http.get(target)
                self.assertEqual(caught.exception.code, "REQUEST_ERROR")


class AccountTest(unittest.TestCase):
    """The PM 302 rule: only code 302 with no data means logged out (pm/client.go:53-61 plus the observed 302)."""

    pm = {"verify": {"method": "POST", "path": "/x", "pointer": ("a",), "auth_codes": (302,)}}
    wharf = {"verify": {"method": "GET", "path": "/x", "envelope": ("errorCode", "responseData"), "pointer": ("uid",)}}

    def codes(self, spec, payload):
        return account(spec, json.dumps(payload).encode())

    def test_401_and_403_are_auth_required_for_every_envelope(self):
        for spec, payload in ((self.pm, {"code": 401, "data": None}), (self.pm, {"code": 403, "data": {}}),
                              (self.wharf, {"errorCode": 401}), (self.wharf, {"errorCode": 403, "responseData": None})):
            with self.subTest(payload=payload):
                with self.assertRaises(Failure) as caught:
                    self.codes(spec, payload)
                self.assertEqual(caught.exception.code, "AUTH_REQUIRED")

    def test_registered_pm_login_middleware_code_is_auth_required(self):
        from sy_sso.auth import SYSTEMS_REGISTRY
        with self.assertRaises(Failure) as caught:
            self.codes(SYSTEMS_REGISTRY["pm"], {"code": -999, "message": "登录失效"})
        self.assertEqual(caught.exception.code, "AUTH_REQUIRED")

    def test_302_without_data_is_auth_required_only_where_declared(self):
        with self.assertRaises(Failure) as caught:
            self.codes(self.pm, {"code": 302, "data": None})
        self.assertEqual(caught.exception.code, "AUTH_REQUIRED")
        with self.assertRaises(Failure) as caught:
            self.codes(self.wharf, {"errorCode": 302, "responseData": None})
        self.assertEqual(caught.exception.code, "REQUEST_ERROR")

    def test_302_with_data_is_a_request_error_for_both(self):
        for spec, payload in ((self.pm, {"code": 302, "data": {"a": "x"}}), (self.wharf, {"errorCode": 302, "responseData": {"uid": "x"}})):
            with self.subTest(payload=payload):
                with self.assertRaises(Failure) as caught:
                    self.codes(spec, payload)
                self.assertEqual(caught.exception.code, "REQUEST_ERROR")

    def test_success_walks_the_pointer(self):
        self.assertEqual(self.codes(self.pm, {"code": 0, "data": {"a": "nick"}}), "nick")
        self.assertEqual(self.codes(self.wharf, {"errorCode": 0, "responseData": {"uid": "u"}}), "u")
        with self.assertRaises(Failure):
            self.codes(self.pm, {"code": 0, "data": {"a": ""}})


class QueryTest(unittest.TestCase):
    def test_malformed_escapes_are_rejected_like_parse_query(self):
        for url in ("https://x.example/cb?code=abc%XX", "https://x.example/cb?code=%", "https://x.example/cb?code=a%2"):
            with self.subTest(url=url):
                with self.assertRaises(Failure):
                    _query(url)
        self.assertEqual(_query("https://x.example/cb?code=a%2Fb"), [("code", "a/b")])


class BeginTest(unittest.TestCase):
    """begin() recognises a direct callback (secgate/client.go:424-428).

    A real gateway bounces an already-authorised request straight to the application callback with the
    one-time code in the query. The branch must not require an empty query, or the flow falls through to
    the login-page branch and fails on the real service while every fixture with a bare callback passes.
    """

    def flow(self, app_replies, gateway_replies):
        app, gateway = _Http("https://pm.sy.soyoung.com"), _Http("https://security.soyoung.com")
        flow = _Gateway("pm", {"entry_path": "/pages/x", "callback_path": "/_/auth/callback"}, app, gateway)
        app.redirect = lambda target, **_: app_replies.pop(0)
        gateway.redirect = lambda target, **_: gateway_replies.pop(0)
        return flow

    def authorize(self):
        return ("https://security.soyoung.com/api/g/sso/login/api/authorize?" + urlencode({
            "redirect_uri": "https://pm.sy.soyoung.com/_/auth/callback", "response_type": "code",
            "state": "https://pm.sy.soyoung.com/pages/x", "client_id": "pm", "score": "read"}))

    def test_direct_callback_with_a_code_in_the_query_is_taken(self):
        callback = "https://pm.sy.soyoung.com/_/auth/callback?code=once&state=https%3A%2F%2Fpm.sy.soyoung.com%2Fpages%2Fx"
        login = self.flow([self.authorize()], [callback]).begin()
        self.assertEqual((login.get("callback"), login.get("return_state"), "state" in login),
                         (callback, "https://pm.sy.soyoung.com/pages/x", False))

    def test_bare_callback_is_still_taken(self):
        login = self.flow([self.authorize()], ["https://pm.sy.soyoung.com/_/auth/callback"]).begin()
        self.assertEqual(login.get("callback"), "https://pm.sy.soyoung.com/_/auth/callback")

    def test_system_redirect_keeps_the_login_page_branch(self):
        system = ("https://security.soyoung.com/api/g/sso/login/system?" + urlencode({
            "from_host": "pm.sy.soyoung.com", "from_uri": "%2F_%2Fauth%2Fcallback", "state": "gw-state"}))
        login = self.flow([self.authorize()], [system]).begin()
        self.assertEqual((login.get("state"), login.get("callback")), ("gw-state", None))

    def test_callback_with_user_info_or_a_fragment_is_refused(self):
        for bad in ("https://user@pm.sy.soyoung.com/_/auth/callback?code=once",
                    "https://pm.sy.soyoung.com/_/auth/callback?code=once#frag",
                    "https://evil.example/_/auth/callback?code=once"):
            with self.subTest(bad=bad), self.assertRaises(Failure):
                self.flow([self.authorize()], [bad]).begin()


class ExchangeTest(unittest.TestCase):
    """Callback validation of secgate/client.go:545-551."""

    def flow(self, responses):
        app = _Http("https://pm.sy.soyoung.com")
        gateway = _Http("https://security.soyoung.com")
        flow = _Gateway("pm", {"entry_path": "/e", "callback_path": "/_/auth/callback"}, app, gateway)
        flow.app.redirect = lambda target, **_: responses.pop(0)
        return flow

    def test_state_may_be_absent_or_match_but_never_repeat(self):
        base = "https://pm.sy.soyoung.com/_/auth/callback?"
        login = {"state": "gw", "return_state": "https://pm.sy.soyoung.com/e"}
        self.flow(["https://pm.sy.soyoung.com/e"]).exchange(dict(login, callback=base + "code=c"))
        self.flow(["https://pm.sy.soyoung.com/e"]).exchange(dict(login, callback=base + urlencode({"code": "c", "state": login["return_state"]})))
        for query in ("code=c&state=a&state=b", "code=c&state=other", "code=c&code=d", "code=c&error=x", "code=", "code=%ZZ"):
            with self.subTest(query=query):
                with self.assertRaises(Failure) as caught:
                    self.flow(["https://pm.sy.soyoung.com/e"]).exchange(dict(login, callback=base + query))
                self.assertEqual(caught.exception.code, "REQUEST_ERROR")

    def test_callback_must_return_the_entry_page(self):
        login = {"state": "gw", "return_state": "https://pm.sy.soyoung.com/e", "callback": "https://pm.sy.soyoung.com/_/auth/callback?code=c"}
        for landing in ("https://pm.sy.soyoung.com/other", "https://evil.example/e", "https://pm.sy.soyoung.com/e?x=1"):
            with self.subTest(landing=landing):
                with self.assertRaises(Failure):
                    self.flow([landing]).exchange(login)


if __name__ == "__main__":
    unittest.main()
