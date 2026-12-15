"""HTTP 层与地址解析：只发本域 Cookie，不跟随重定向，形状不合法即拒绝。"""

import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support  # noqa: E402

from sy_lite.common import LiteError  # noqa: E402
from sy_lite.http import Client, Jar, absolute, origin_of, resolve  # noqa: E402

ORIGIN = "https://lite.example.invalid"


class JarTest(unittest.TestCase):
    def test_receives_host_only_cookies(self):
        jar = Jar(ORIGIN)
        jar.receive(["sy_sso_token=one; Path=/; HttpOnly",
                     "secgate_token=two; Path=/; Expires=Wed, 01 Jan 2031 00:00:00 GMT"], "/_/auth/callback")
        self.assertEqual(sorted(row["name"] for row in jar.snapshot()), ["secgate_token", "sy_sso_token"])
        self.assertEqual(set(jar.header("/chengzhao/x").split("; ")), {"sy_sso_token=one", "secgate_token=two"})
        self.assertEqual(sorted(jar.values()), ["one", "two"])
        self.assertTrue(jar.has("sy_sso_token", "secgate_token"))

    def test_foreign_domain_and_empty_value(self):
        jar = Jar(ORIGIN)
        jar.receive(["evil=1; Domain=other.example", "sy_sso_token=one; Path=/"], "/x")
        self.assertEqual([row["name"] for row in jar.snapshot()], ["sy_sso_token"])
        jar.receive(["sy_sso_token=; Path=/"], "/x")
        self.assertEqual(jar.snapshot(), [])

    def test_expired_cookie_is_dropped(self):
        jar = Jar(ORIGIN, [{"name": "sy_sso_token", "value": "one", "path": "/", "expires": 1}])
        self.assertEqual(jar.snapshot(), [])
        self.assertEqual(jar.values(), [])

    def test_path_scope(self):
        jar = Jar(ORIGIN, [{"name": "a", "value": "1", "path": "/proto", "expires": None}])
        self.assertEqual(jar.header("/proto/app.js"), "a=1")
        self.assertEqual(jar.header("/other"), "")

    def test_bad_row_is_local_error(self):
        with self.assertRaises(LiteError) as ctx:
            Jar(ORIGIN, [{"name": "a", "value": "bad value", "path": "/", "expires": None}])
        self.assertEqual(ctx.exception.code, "LOCAL_ERROR")


class TargetTest(unittest.TestCase):
    def test_origin_rules(self):
        self.assertEqual(origin_of(ORIGIN), ORIGIN)
        self.assertEqual(origin_of("http://127.0.0.1:8080"), "http://127.0.0.1:8080")
        for bad in ("http://lite.example.invalid", "https://lite.example.invalid/x", "", None, 7):
            with self.assertRaises(LiteError) as ctx:
                origin_of(bad)
            self.assertEqual(ctx.exception.code, "CONFIG_ERROR")

    def test_absolute_accepts_path_and_own_url(self):
        self.assertEqual(absolute("/a/b?c=1", ORIGIN), "/a/b?c=1")
        self.assertEqual(absolute(ORIGIN + "/a/b?c=1", ORIGIN), "/a/b?c=1")

    def test_absolute_rejects_foreign_and_odd_shapes(self):
        for value in ("https://other.example/x", "//other.example/x", "/a#frag", "/a\\b", "/a%zz", "/a b", "", "a/b",
                      "https://user@lite.example.invalid/x", "/a" * 5000):
            self.assertIsNone(absolute(value, ORIGIN), value)

    def test_resolve_relative_against_base(self):
        self.assertEqual(resolve("./app.js?v=1", "/proto/page.html?phase=none", ORIGIN), "/proto/app.js?v=1")
        self.assertEqual(resolve("styles.css", ORIGIN + "/proto/page.html", ORIGIN), "/proto/styles.css")

    def test_resolve_requires_base_for_relative(self):
        with self.assertRaises(LiteError) as ctx:
            resolve("./app.js", None, ORIGIN)
        self.assertEqual(ctx.exception.code, "INVALID_INPUT")

    def test_resolve_rejects_foreign_url(self):
        with self.assertRaises(LiteError) as ctx:
            resolve("https://other.example/x", None, ORIGIN)
        self.assertEqual(ctx.exception.code, "INVALID_INPUT")


class ClientTest(unittest.TestCase):
    def setUp(self):
        seen = self.cookie_headers = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                seen.append(self.headers.get("Cookie"))
                if self.path == "/page":
                    body = b"<html>ok</html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Set-Cookie", "sy_sso_token=one; Path=/")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path == "/jump":
                    self.send_response(302)
                    self.send_header("Location", "/page")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                elif self.path == "/huge":
                    self.send_response(200)
                    self.send_header("Content-Length", str(64 << 20))
                    self.end_headers()
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.origin = "http://127.0.0.1:%d" % self.server.server_port

    def test_get_returns_body_and_keeps_cookies(self):
        jar = Jar(self.origin)
        response = Client(self.origin).get("/page", jar)
        self.assertEqual((response.status, response.body), (200, b"<html>ok</html>"))
        self.assertEqual(response.content_type, "text/html; charset=utf-8")
        self.assertEqual(jar.values(), ["one"])

    def test_redirect_is_not_followed(self):
        response = Client(self.origin).get("/jump")
        self.assertEqual(response.status, 302)
        self.assertEqual(response.location, self.origin + "/page")

    def test_no_jar_sends_no_cookie(self):
        Client(self.origin).get("/page")
        self.assertEqual(self.cookie_headers, [None])

    def test_oversized_body_is_rejected(self):
        with self.assertRaises(LiteError) as ctx:
            Client(self.origin).get("/huge")
        self.assertEqual(ctx.exception.code, "REQUEST_ERROR")
