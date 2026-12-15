import io
import json
import os
import ssl
import sys
import threading
import time
import unittest
from contextlib import redirect_stderr
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sy_sso.common import ORIGIN, Failure
from sy_sso.protocol import Client


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        count = int(self.headers.get("Content-Length", "0"))
        self.server.events.append((self.command, self.path, self.headers, self.rfile.read(count)))
        status, body, headers = self.server.replies.pop(0) if self.server.replies else (500, b"", ())
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        try:
            if callable(body):
                body(self.wfile)
            else:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    do_POST = do_GET


class ProtocolTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.origin = "http://127.0.0.1:%d" % cls.server.server_port
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        self.server.events, self.server.replies = [], []
        self.client = Client(self.origin)

    def raw(self, body, *, status=200, headers=()):
        self.server.replies.append((status, body, headers))

    def reply(self, payload, *, code=0, reason="", status=200, headers=()):
        self.raw(json.dumps({"code": code, "reason": reason, "payload": payload}).encode(),
                 status=status, headers=headers)

    def fails(self, code, action, *args):
        buf = io.StringIO()
        with redirect_stderr(buf), self.assertRaises(Failure) as caught:
            action(*args)
        self.assertEqual((caught.exception.code, str(caught.exception), buf.getvalue()), (code, code, ""))

    def test_exchange_flow_and_wire_format(self):
        url = "https://open.feishu.cn/open-apis/authen/v1/index?" + urlencode(
            {"app_id": "app-local", "state": "instance-id", "redirect_uri": ORIGIN + "/fscallback"})
        for payload in ({"url": url, "instance": "instance-id"}, "init:instance-id", "scanned", "finished:grant-value",
                        {"oauth_token": "issued-token"}, {"username": "用户甲", "oauth_token": "rotated-token"},
                        {"username": "用户甲"}):
            self.reply(payload)
        # Shadows all environment proxy settings; no request may consult or contact a proxy.
        proxy = "http://127.0.0.1:1"
        with patch.dict(os.environ, {"no_proxy": "", "NO_PROXY": "", "http_proxy": proxy, "https_proxy": proxy,
                                     "HTTP_PROXY": proxy, "HTTPS_PROXY": proxy}):
            self.assertEqual(self.client.start(), (url, "instance-id"))
            self.assertIsNone(self.client.poll("instance-id"))
            self.assertIsNone(self.client.poll("instance-id"))
            grant = self.client.poll("instance-id")
            self.assertEqual(grant, "grant-value")
            self.assertEqual(self.client.exchange(grant, "visitor-id"), (None, "issued-token"))
            self.assertEqual(self.client.identity("issued-token"), ("用户甲", "rotated-token"))
            self.assertEqual(self.client.identity("rotated-token"), ("用户甲", None))
        self.assertEqual([(m, p) for m, p, _, _ in self.server.events],
                         [("GET", "/generatefsqr"), *(("POST", "/checkfsscan"),) * 3,
                          ("POST", "/loginbyfsscan"), ("GET", "/userinfo"), ("GET", "/userinfo")])
        for index, (method, path, headers, body) in enumerate(self.server.events):
            self.assertEqual(headers.get("Host"), self.origin[7:])
            self.assertEqual(headers.get("Accept"), "application/json")
            self.assertEqual(headers.get("oauth_token"), {5: "issued-token", 6: "rotated-token"}.get(index))
            if method == "POST":
                self.assertEqual(headers.get("Content-Type"), "application/json")
                self.assertEqual(json.loads(body), {"instance": "instance-id"} if path == "/checkfsscan" else
                                 {"r": grant, "visitor": "visitor-id", "hash": ""})
            else:
                self.assertEqual((body, headers.get("Content-Type")), (b"", None))

    def test_only_fixed_origin_or_explicit_loopback(self):
        self.assertEqual(Client().origin, ORIGIN)
        for origin in ("http://localhost:80", "http://127.0.0.1", "http://127.0.0.1:65536", self.origin + "/",
                       self.origin + "?query", "https://elsewhere.invalid", ORIGIN + ":443", None):
            with self.subTest(origin=origin):
                self.fails("LOCAL_ERROR", Client, origin)
        self.assertFalse(self.server.events)

    def test_tls_requires_hostname_and_certificate_without_keylog(self):
        with patch.dict(os.environ, {"SSLKEYLOGFILE": os.devnull, "SSL_CERT_FILE": os.devnull}), \
                patch("sy_sso.protocol.http.client.HTTPSConnection", side_effect=OSError("private")) as connect:
            client = Client()
            self.fails("REQUEST_ERROR", client.identity, "fixture-token")
            self.fails("REQUEST_ERROR", client.identity, "fixture-token")
        args, kwargs = connect.call_args
        self.assertIs(connect.call_args_list[0].kwargs["context"], kwargs["context"])
        self.assertEqual(args, (urlsplit(ORIGIN).hostname, 443))
        self.assertTrue(kwargs["context"].check_hostname)
        self.assertEqual(kwargs["context"].verify_mode, ssl.CERT_REQUIRED)
        self.assertIsNone(getattr(kwargs["context"], "keylog_filename", None))
        self.assertTrue(0 < kwargs["timeout"] <= 15)

    def test_qr_url_validated_and_never_fetched(self):
        for url in (self.origin + "/not-fetched", "http://open.feishu.cn/a", "https://open.feishu.cn.other/a",
                    "https://open.feishu.cn@elsewhere.invalid/a", "https://user@open.feishu.cn/a",
                    "https://open.feishu.cn:444/a", "https://open.feishu.cn/\\elsewhere.invalid",
                    "https://open.feishu.cn/\nterm", "https://open.feishu.cn./a", "https://["):
            with self.subTest(url=url):
                self.reply({"url": url, "instance": "demo"})
                self.fails("REQUEST_ERROR", self.client.start)
        self.assertEqual({path for _, path, _, _ in self.server.events}, {"/generatefsqr"})

    def test_qr_requires_single_production_callback_on_observed_feishu_path(self):
        target = "https://open.feishu.cn/open-apis/authen/v1/index"
        host = urlsplit(ORIGIN).hostname
        valid = ORIGIN + "/fscallback"
        for callback in (valid, ORIGIN + ":443/fscallback"):
            auth = target + "?" + urlencode({"redirect_uri": callback})
            self.reply({"url": auth, "instance": "fixture"})
            self.assertEqual(self.client.start(), (auth, "fixture"))
        query = "?" + urlencode({"redirect_uri": valid})
        wrong_urls = [target, target + "?redirect_uri=", target + query + "&redirect%5Furi=" + valid,
                      target + query + "&redirect_uri=https://elsewhere.invalid", target + query + ";redirect_uri=x",
                      target + query + "#fragment", target + "/not-the-index" + query]
        for wrong in ("http://" + host, self.origin, ORIGIN + ".elsewhere.invalid/x", "https://user@" + host + "/x",
                      ORIGIN + "@elsewhere.invalid/x", ORIGIN + ":8443/x", ORIGIN + ":0443/x", ORIGIN + ":/x",
                      ORIGIN + ":n/a", valid + "\\other", valid + "%5Cother", valid + "\r\n", valid + "#fragment"):
            wrong_urls.append(target + "?" + urlencode({"redirect_uri": wrong}))
        for index, auth in enumerate(wrong_urls):
            with self.subTest(case=index):
                self.reply({"url": auth, "instance": "fixture"})
                self.fails("REQUEST_ERROR", self.client.start)
        self.assertEqual({path for _, path, _, _ in self.server.events}, {"/generatefsqr"})

    def test_authentication_errors_require_positive_evidence(self):
        for status, business, reason, expected in (
                (401, 0, "details", "AUTH_REQUIRED"), (200, 100, "", "AUTH_REQUIRED"),
                (200, 401, "", "AUTH_REQUIRED"), (200, 404, "未登录", "AUTH_REQUIRED"),
                (200, 404, "not authenticated", "AUTH_REQUIRED"), (200, 404, "not authenticated!", "REQUEST_ERROR"),
                (200, 403, "未登录", "REQUEST_ERROR"), (403, 401, "未登录", "REQUEST_ERROR"),
                (500, 100, "not authenticated", "REQUEST_ERROR"), (404, 404, "未登录", "REQUEST_ERROR")):
            with self.subTest(status=status, code=business, reason=reason):
                self.reply(None, status=status, code=business, reason=reason)
                self.fails(expected, self.client.identity, "test-only-token")

    def test_redirect_is_not_followed_even_on_same_origin(self):
        for status in (301, 302, 303, 307, 308):
            for location in ("/other-path", self.origin + "/other", "http://127.0.0.1:1/foreign"):
                with self.subTest(status=status, location=location):
                    self.raw(b"redirection", status=status, headers=(("Location", location), ("Set-Cookie", "x=secret")))
                    self.fails("REQUEST_ERROR", self.client.identity, "test-only-token")
        self.assertEqual([path for _, path, _, _ in self.server.events], ["/userinfo"] * 15)
        self.assertEqual(self.client.cookies(), [])

    def test_invalid_envelope_and_bounded_response_length(self):
        for body, headers in ((b"not JSON", ()), (b"{\"reason\":\"private\"}", ()), (b'{"code":false}', ()),
                              (b'{"code":401,"code":0,"payload":{"username":"alice"}}', ()),
                              (b'{"code":"0","payload":{}}', ()), (b'{"code":0}', ()), (b'\xff', ()),
                              (b" " * (1048576 + 1), ()), (b"", (("Content-Length", "1048577"),)),
                              (b'{"code":0,"payload":{"username":"alice"}}', (("Content-Length", "800"),))):
            self.raw(body, headers=headers)
            self.fails("REQUEST_ERROR", self.client.identity, "test-only-token")

    def test_slow_body_expires_even_when_each_read_makes_progress(self):
        def drip(stream):
            for char in b'{"code":0,"payload":{"username":"alice"}}':
                stream.write(bytes([char]))
                time.sleep(0.006)

        self.raw(drip)
        with patch("sy_sso.protocol._TIMEOUT", 0.05):
            self.fails("REQUEST_ERROR", self.client.identity, "fixture")

    def test_unknown_poll_or_invalid_account_payload_never_completes(self):
        for payload in ("unseen:grant-value", "finished:x", "", 1, "finished:bad\nvalue"):
            self.reply(payload)
            self.fails("REQUEST_ERROR", self.client.poll, "instance-id")
        for payload in ({"oauth_token": ""}, {"username": "alice", "oauth_token": "bad\r\nvalue"}, []):
            self.reply(payload)
            self.fails("REQUEST_ERROR", self.client.exchange, "grant-value", "visitor-id")
        for payload in ({"username": None}, {"username": "\n"}, {"username": "alice", "oauth_token": 0}, None):
            self.reply(payload)
            self.fails("REQUEST_ERROR", self.client.identity, "test-only-token")
        self.reply({"username": "alice", "oauth_token": "test-only-token"})
        self.assertEqual(self.client.exchange("grant-value", "visitor-id"), ("alice", "test-only-token"))
        self.fails("REQUEST_ERROR", self.client.identity, "bad\r\nvalue")

    def test_cookie_restore_scope_priority_and_removal(self):
        deadline = int(time.time()) + 3600
        self.reply("scanned", headers=[("Set-Cookie", v) for v in (
            "sid=one; Max-Age=1200; Path=/; HttpOnly; SameSite=Lax; Priority=Medium",
            "sid=two; Path=/userinfo; Expires=" + formatdate(deadline, usegmt=True),
            'quoted="abc"; Path=/', "protected=secret; Path=/; Secure", "other=v; Path=/user", "narrow=v; Path=//",
            "gone=old; Max-Age=0; Path=/", "portcookie=yes; Domain=127.0.0.1; Path=/")])
        self.assertIsNone(self.client.poll("demo"))
        rows = json.loads(json.dumps(self.client.cookies()))
        self.assertEqual({r["name"] for r in rows}, {"sid", "quoted", "protected", "other", "narrow", "portcookie"})
        root = next(r for r in rows if r["value"] == "one")
        self.assertEqual((root["domain"], root["path"], root["secure"], root["http_only"], root["same_site"]),
                         (None, "/", False, True, "lax"))
        self.assertTrue(time.time() < root["expires"] <= time.time() + 1200)
        self.assertEqual(next(r for r in rows if r["value"] == "two")["expires"], deadline)
        restored = Client(self.origin, rows)
        rows[0]["value"] = "copy-only"
        self.reply({"username": "alice"}, headers=(("Set-Cookie", "sid=; Max-Age=0; Path=/userinfo"),))
        restored.identity("test-only-token")
        self.assertEqual(self.server.events[-1][2]["Cookie"], 'sid=two; sid=one; quoted="abc"; portcookie=yes')
        self.reply("scanned")
        restored.poll("demo")
        self.assertEqual(self.server.events[-1][2]["Cookie"], 'sid=one; quoted="abc"; portcookie=yes')
        expired = dict(root, expires=int(time.time()) - 1)
        self.assertEqual(Client(self.origin, [expired]).cookies(), [])

    def test_secure_cookies_follow_https_origins_instead_of_a_constant(self):
        row = {"origin": ORIGIN, "name": "__Secure-sid", "value": "v", "domain": None, "path": "/", "expires": None,
               "secure": True, "http_only": True, "same_site": None}
        self.assertEqual([c["name"] for c in Client().cookies()] if False else [c["name"] for c in Client(ORIGIN, [row]).cookies()], ["__Secure-sid"])
        self.fails("LOCAL_ERROR", Client, ORIGIN, [dict(row, secure=False)])
        loopback_row = dict(row, origin=self.origin)
        self.fails("LOCAL_ERROR", Client, self.origin, [loopback_row])
        self.fails("LOCAL_ERROR", Client, self.origin, [dict(loopback_row, name="__Host-sid")])
        kept = Client(self.origin, [dict(row, name="sid", origin=self.origin), dict(row, name="plain", origin=self.origin, secure=False)])
        self.assertEqual(sorted(c["name"] for c in kept.cookies()), ["plain", "sid"])
        self.assertEqual(kept._cookies.header("/userinfo"), "plain=v")
        secure_only = Client(self.origin, [dict(row, name="sid", origin=self.origin)])
        self.assertEqual(secure_only._cookies.header("/userinfo"), "")
        production = Client(ORIGIN, [dict(row, name="__Secure-sid"), dict(row, name="plain", secure=False)])
        self.assertEqual(production._cookies.header("/userinfo"), "__Secure-sid=v; plain=v")
        self.assertEqual(Client(ORIGIN, [row])._cookies.header("/userinfo"), "__Secure-sid=v")
        self.reply("scanned", headers=(("Set-Cookie", "__Secure-sid=secret; Path=/; Secure"), ("Set-Cookie", "plain=1; Path=/")))
        self.fails("REQUEST_ERROR", self.client.poll, "demo")
        self.assertEqual(self.client.cookies(), [])

    def test_redirect_step_returns_the_target_and_keeps_same_origin_cookies(self):
        self.raw(b"", status=302, headers=(("Location", "/user/login"), ("Set-Cookie", "sid=step; Path=/; HttpOnly")))
        self.assertEqual(self.client.redirect("/authorize?x=1"), (302, "/user/login"))
        self.raw(b"", status=302, headers=(("Location", self.origin + "/user/login"),))
        self.assertEqual(self.client.redirect("/authorize?x=1", {"Oauth_token": "test-only-token"}), (302, self.origin + "/user/login"))
        method, path, headers, _ = self.server.events[-1]
        self.assertEqual((method, path, headers["Cookie"], headers["Oauth_token"]), ("GET", "/authorize?x=1", "sid=step", "test-only-token"))
        for bad in ("https://elsewhere.invalid/x", "//elsewhere.invalid/x", "/x#f", "/x\\r\\n", 1, None):
            self.fails("REQUEST_ERROR", self.client.redirect, bad)
        self.fails("REQUEST_ERROR", self.client.redirect, "/authorize", {"Cookie": "a=b"})
        self.fails("REQUEST_ERROR", self.client.redirect, "/authorize", {"X": "bad value"})
        self.reply({"username": "alice"})
        self.assertEqual(self.client.identity("test-only-token"), ("alice", None))
        self.assertEqual(self.server.events[-1][2]["Cookie"], "sid=step")

    def test_reject_invalid_saved_cookie_before_connect(self):
        self.reply({"username": "fixture"}, headers=(("Set-Cookie", "session=fixture; Path=/userinfo"),))
        self.client.identity("test-only-token")
        row = self.client.cookies()[0]
        for change in ({"origin": self.origin + "0"}, {"domain": "elsewhere.invalid"}, {"domain": ".127.0.0.1"},
                       {"path": "relative"}, {"value": "fixture; injected=yes"}, {"value": "fixture\r\n"},
                       {"name": "X: x"}, {"secure": 1}, {"expires": True}, {"expires": "future"},
                       {"same_site": {}}, {"origin": ORIGIN}, {"unexpected": 5}):
            self.fails("LOCAL_ERROR", Client, self.origin, [dict(row, **change)])
        for invalid in ({}, None, [None], [dict(row, origin=self.origin, expires=-1)]):
            self.fails("LOCAL_ERROR", Client, self.origin, invalid)
        self.assertEqual(len(self.server.events), 1)

    def test_invalid_response_cookie_is_not_partially_installed(self):
        for header in ("sid=bad; Domain=elsewhere.invalid", "sid=bad; Domain=com", "broken-no-value",
                       "sid=new; Max-Age=abc", "__Host-unsafe=x; Secure"):
            self.reply("scanned", headers=(("Set-Cookie", "valid=fixture"), ("Set-Cookie", header)))
            self.fails("REQUEST_ERROR", self.client.poll, "fixture")
            self.assertEqual(self.client.cookies(), [])