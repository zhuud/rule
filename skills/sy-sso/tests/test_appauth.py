"""AppSession wire behaviour over loopback: one connection per request, redirects never followed, bounded reads."""

import base64
import hashlib
import json
import socket
import sys
import threading
import time
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sy_sso.appauth import MAX_BODY, WS_GUID, AppSession, Socket  # noqa: E402
from sy_sso.common import Failure  # noqa: E402

COOKIE = {"origin": None, "name": "sy_sso_token", "value": "fixture-app-one", "domain": None, "path": "/",
          "expires": None, "secure": False, "http_only": True, "same_site": None}


def record(origin, **change):
    return dict(COOKIE, origin=origin, **change)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def reply(self, status, body=b"", content_type="application/json", cookies=(), location=None, length=None):
        self.send_response(status)
        for cookie in cookies:
            self.send_header("Set-Cookie", cookie)
        if location:
            self.send_header("Location", location)
        if content_type:
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body) if length is None else length))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):
        self.serve("GET")

    def do_POST(self):
        self.serve("POST")

    def serve(self, method):
        path = self.path.split("?")[0]
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.requests.append((method, self.path, dict(self.headers), body, self.client_address[1]))
        script = self.server.script.pop(0) if self.server.script else ("ok",)
        kind = script[0]
        if kind == "ok":
            self.reply(200, json.dumps({"method": method, "path": self.path}).encode())
        elif kind == "echo":
            self.reply(200, body, self.headers.get("Content-Type"))
        elif kind == "redirect":
            self.reply(302, location=script[1], cookies=("leak=fixture; Path=/",))
        elif kind == "status":
            self.reply(script[1], b'{"code":%d}' % script[1])
        elif kind == "cookies":
            self.reply(200, b"{}", cookies=script[1:])
        elif kind == "slow":
            time.sleep(script[1])
            self.reply(200, b"{}")
        elif kind == "drip":
            self.send_response(200)
            self.send_header("Content-Length", "400")
            self.end_headers()
            try:
                for _ in range(4):
                    self.wfile.write(b"x" * 100)
                    self.wfile.flush()
                    time.sleep(0.05)
            except OSError:
                pass
        elif kind == "huge":
            self.send_response(200)
            self.send_header("Content-Length", str(script[1]))
            self.end_headers()
            try:
                self.wfile.write(b"x" * script[1])
            except OSError:
                pass
        elif kind == "upgrade":
            self.upgrade()
        elif kind == "close":
            self.close_connection = True
            self.reply(200, b"{}")


def upgrade(handler, status=101, accept=None):
    key = handler.headers.get("Sec-WebSocket-Key", "")
    expected = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
    handler.server.upgrades.append((handler.path, dict(handler.headers), handler.client_address[1]))
    handler.send_response(status)
    if status == 101:
        handler.send_header("Upgrade", "websocket")
        handler.send_header("Connection", "Upgrade")
        handler.send_header("Sec-WebSocket-Accept", accept or expected)
        handler.end_headers()
        handler.wfile.flush()
        handler.close_connection = True
        try:
            handler.connection.settimeout(2)
            data = handler.connection.recv(4096)
            handler.server.received.append(data)
            handler.connection.sendall(b"\x81\x05hello")
        except OSError:
            pass
    else:
        if status in (301, 302, 303, 307, 308):
            handler.send_header("Location", "/elsewhere")
        handler.send_header("Content-Length", "0")
        handler.end_headers()


Handler.upgrade = lambda self: upgrade(self)


class FakeWebSocket:
    module = None
    instances = []

    def __init__(self):
        self.sent = []
        self.closed = False
        FakeWebSocket.instances.append(self)

    def settimeout(self, timeout):
        self.timeout = timeout

    def recv(self):
        data = self.sock.recv(4096)
        if not data:
            raise ConnectionError("closed")
        return data[2:]

    def send_binary(self, data):
        self.sent.append(bytes(data))
        self.sock.sendall(b"\x82" + bytes([len(data)]) + bytes(data))

    def send_text(self, text):
        self.sent.append(text)
        self.sock.sendall(b"\x81" + bytes([len(text)]) + text.encode())

    def close(self):
        self.closed = True
        self.sock.close()


class AppAuthTest(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.requests, self.server.script, self.server.upgrades, self.server.received = [], [], [], []
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.origin = "http://127.0.0.1:%d" % self.server.server_port
        self.script(*[])
        FakeWebSocket.instances = []
        self.websocket = types.ModuleType("websocket")
        self.websocket.WebSocket = FakeWebSocket
        patcher = patch.dict(sys.modules, {"websocket": self.websocket})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.session = self.make()

    def script(self, *items):
        self.server.script = list(items)

    def make(self, cookies=(), **kwargs):
        return AppSession(self.origin, entry_path="/pages/x", cookies=cookies, app_cookies=("sy_sso_token", "secgate_token"), user="sample-account", **kwargs)

    def fails(self, code, call, *args, **kwargs):
        with self.assertRaises(Failure) as caught:
            call(*args, **kwargs)
        self.assertEqual((caught.exception.code, str(caught.exception)), (code, code))
        return caught.exception

    # --- origin negotiation ---------------------------------------------------------------------

    def test_origin_must_be_https_or_loopback(self):
        for origin in ("http://localhost:1", "https://pm.example.invalid/path", "https://user@pm.example.invalid", "https://pm.example.invalid#x", None, 1):
            with self.subTest(origin=origin):
                self.fails("CONFIG_ERROR", AppSession, origin, entry_path="/")

    # --- get / post_json / post_multipart ------------------------------------------------------

    def test_get_sends_cookies_query_and_returns_bytes_on_a_fresh_connection(self):
        self.session = self.make([record(self.origin)])
        self.script(("ok",), ("ok",))
        raw = self.session.get("/api/issue/const", params={"project": "PM", "page": 2})
        self.assertEqual(json.loads(raw), {"method": "GET", "path": "/api/issue/const?project=PM&page=2"})
        raw = self.session.get("/api/issue/const")
        method, path, headers, body, port = self.server.requests[-1]
        self.assertEqual((method, path, body), ("GET", "/api/issue/const", b""))
        self.assertEqual(headers["Cookie"], "sy_sso_token=fixture-app-one")
        self.assertEqual(headers["Accept"], "application/json, text/plain, */*")
        self.assertEqual(headers["Referer"], self.origin + "/pages/x")
        self.assertNotIn("Origin", headers)
        self.assertNotEqual(self.server.requests[0][4], self.server.requests[1][4])

    def test_post_json_wire_format(self):
        self.script(("echo",))
        raw = self.session.post_json("/api/issue/const", {"project": "PM", "nested": {"a": [1, 2.5, None, True]}})
        self.assertEqual(json.loads(raw), {"project": "PM", "nested": {"a": [1, 2.5, None, True]}})
        method, path, headers, body, _ = self.server.requests[-1]
        self.assertEqual((method, path, body), ("POST", "/api/issue/const", b'{"project":"PM","nested":{"a":[1,2.5,null,true]}}'))
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(headers["Origin"], self.origin)
        self.assertEqual(headers["Referer"], self.origin + "/pages/x")
        for bad in ({"x": object()}, {"x": float("nan")}, [1], "s", {str(i): i for i in range(300)}):
            self.fails("INVALID_INPUT", self.session.post_json, "/x", bad)

    def test_post_multipart_wire_format(self):
        self.script(("echo",))
        fields = {"b": "2", "a": "one"}
        files = [("file", "note.txt", b"hello world"), ("file", "raw.bin", bytes(range(256)))]
        raw = self.session.post_multipart("/api/issue/create-issue", fields, files)
        method, path, headers, body, _ = self.server.requests[-1]
        self.assertEqual((method, path), ("POST", "/api/issue/create-issue"))
        content_type = headers["Content-Type"]
        self.assertRegex(content_type, r"^multipart/form-data; boundary=sy-sso-[0-9a-f]{32}$")
        boundary = content_type.rsplit("=", 1)[1]
        text = raw.decode("utf-8", "replace")
        self.assertEqual(raw.count(("--" + boundary + "\r\n").encode()), 4)
        self.assertLess(text.index('name="a"'), text.index('name="b"'))
        self.assertIn('Content-Disposition: form-data; name="a"\r\n\r\none\r\n', text)
        self.assertIn('Content-Disposition: form-data; name="b"\r\n\r\n2\r\n', text)
        self.assertIn('Content-Disposition: form-data; name="file"; filename="note.txt"\r\nContent-Type: application/octet-stream\r\n\r\nhello world\r\n', text)
        self.assertIn(b"\x00\x01\x02", raw)
        self.assertTrue(raw.endswith(("--" + boundary + "--\r\n").encode()))
        self.assertEqual(headers["Origin"], self.origin)
        for bad_fields, bad_files in (({"a": 1}, []), ({'a"': "x"}, []), ({"a": "x"}, [("f", 'n"x', b"y")]), ({"a": "x"}, [("f", "n", "str")]), ("x", [])):
            self.fails("INVALID_INPUT", self.session.post_multipart, "/x", bad_fields, bad_files)

    def test_cookies_from_the_application_are_scoped_and_replayed(self):
        self.script(("cookies", "secgate_token=second; Path=/; HttpOnly", "other=ignored; Path=/"), ("echo",))
        self.session.get("/api/first")
        self.session.post_json("/api/second", {"x": 1})
        headers = self.server.requests[-1][2]
        self.assertEqual(headers["Cookie"], "secgate_token=second")
        self.assertEqual([c["name"] for c in self.session.cookies()], ["secgate_token"])

    def test_redaction_keeps_the_outgoing_cookie_after_rotation(self):
        self.session = self.make([record(self.origin)])
        self.script(("cookies", "sy_sso_token=fixture-new; Path=/"))
        self.session.get("/api/rotate")
        self.assertEqual([row["value"] for row in self.session.cookies()], ["fixture-new"])
        self.assertEqual(self.session.redact(["fixture-app-one", "fixture-new"]), ["[redacted]", "[redacted]"])

    # --- refusal classification -------------------------------------------------------------------

    def test_redirects_and_auth_statuses_are_auth_required_and_never_followed(self):
        self.session = self.make([record(self.origin)])
        for kind in ("redirect", "status"):
            statuses = (301, 302, 303, 307, 308) if kind == "redirect" else (401,)
            for status in statuses:
                with self.subTest(kind=kind, status=status):
                    item = (kind, status) if kind == "status" else (kind, self.origin + "/other")
                    self.script(item, item)
                    self.fails("AUTH_REQUIRED", self.session.get, "/api/protected")
                    self.fails("AUTH_REQUIRED", self.session.post_json, "/api/protected", {"x": 1})
        self.assertEqual({r[1] for r in self.server.requests}, {"/api/protected"})
        self.assertEqual(sorted(c["name"] for c in self.session.cookies()), ["sy_sso_token"])

    def test_other_statuses_and_unreadable_bodies_are_request_errors(self):
        for status in (400, 404, 429, 500, 503):
            with self.subTest(status=status):
                self.script(("status", status))
                self.fails("REQUEST_ERROR", self.session.get, "/api/x")
        with patch.object(Handler, "reply", lambda h, *a, **k: (BaseHTTPRequestHandler.send_response(h, 200), h.send_header("Content-Length", "999"), h.end_headers(), h.wfile.write(b"{}")) and None):
            self.script(("ok",))
            self.fails("REQUEST_ERROR", self.session.get, "/api/x")

    def test_response_body_is_bounded_at_eight_mibibytes(self):
        self.script(("huge", MAX_BODY))
        self.assertEqual(len(self.session.get("/api/big")), MAX_BODY)
        self.script(("huge", MAX_BODY + 1))
        self.fails("REQUEST_ERROR", self.session.get, "/api/big")
        self.script(("huge", 2048))
        with patch("sy_sso.appauth.MAX_BODY", 1024):
            self.fails("REQUEST_ERROR", self.session.get, "/api/small")

    def test_requests_time_out_at_ten_seconds_even_when_the_body_keeps_moving(self):
        self.script(("slow", 0.4))
        with patch("sy_sso.appauth.TIMEOUT", 0.1):
            self.fails("REQUEST_ERROR", self.session.get, "/api/slow")
        self.script(("drip",))
        with patch("sy_sso.appauth.TIMEOUT", 0.12):
            started = time.monotonic()
            self.fails("REQUEST_ERROR", self.session.get, "/api/drip")
        self.assertLess(time.monotonic() - started, 2)

    def test_paths_and_headers_are_validated_before_connecting(self):
        for path in ("relative", "//elsewhere.invalid/x", "/x#frag", "/x\\y", "/x\n", "/" + "a" * 9000, "/%zz", "/x?a=1#b"):
            with self.subTest(path=path):
                self.fails("INVALID_INPUT", self.session.get, path)
        for params in ({"a": object()}, {"a": True}, {"a": None}, {"": "x"}, {"a\n": "x"}, {str(i): i for i in range(100)}, "x"):
            self.fails("INVALID_INPUT", self.session.get, "/x", params=params)
        for headers in ({"Cookie": "x=y"}, {"Host": "x"}, {"Content-Length": "1"}, {"X-A": "a\r\nb"}, {"X-A": 1}):
            self.fails("INVALID_INPUT", self.session.get, "/x", headers=headers)
        self.assertEqual(self.server.requests, [])

    # --- identity guard -------------------------------------------------------------------------

    def test_identity_guard_compares_the_verified_account(self):
        self.assertEqual((self.session.origin, self.session.user), (self.origin, "sample-account"))
        self.session.identity_guard("sample-account")
        self.fails("IDENTITY_MISMATCH", self.session.identity_guard, "other-account")
        self.fails("INVALID_INPUT", self.session.identity_guard, "")
        self.fails("INVALID_INPUT", self.session.identity_guard, 1)

    # --- websocket handshake ----------------------------------------------------------------------

    def test_websocket_handshake_is_same_origin_with_whitelisted_parameters(self):
        self.session = self.make([record(self.origin)])
        self.script(("upgrade",))
        params = {"cluster": "prod-a", "namespace": "ns-1", "pod": "web-0.abc", "container": "app", "entrypoint": "sh"}
        sock = self.session.websocket("/api/webshell/pod", params=params, timeout=5)
        self.addCleanup(sock.close)
        path, headers, _ = self.server.upgrades[0]
        query = dict(part.split("=", 1) for part in path.split("?")[1].split("&"))
        self.assertEqual(path.split("?")[0], "/api/webshell/pod")
        self.assertEqual(query, params)
        self.assertEqual((headers["Origin"], headers["Upgrade"], headers["Connection"], headers["Sec-WebSocket-Version"]), (self.origin, "websocket", "Upgrade", "13"))
        self.assertRegex(headers["Sec-WebSocket-Key"], r"^[A-Za-z0-9+/]{22}==$")
        self.assertEqual(headers["Cookie"], "sy_sso_token=fixture-app-one")
        self.assertEqual(FakeWebSocket.instances[0].timeout, 5)
        sock.write(b"\x00\x01")
        deadline = time.monotonic() + 5
        while not self.server.received:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)
        self.assertIn(b"\x82\x02\x00\x01", self.server.received)
        self.assertEqual(sock.read(), b"hello")
        sock.close()
        self.assertTrue(FakeWebSocket.instances[0].closed)

    def test_websocket_refuses_other_paths_parameters_and_handshake_statuses(self):
        for path in ("/api/webshell/pod/", "/api/other", "/"):
            self.fails("UNSUPPORTED", self.session.websocket, path, params={"cluster": "c", "namespace": "n", "pod": "p", "container": "x"}, timeout=1)
        base = {"cluster": "c", "namespace": "n", "pod": "p", "container": "x"}
        for change in ({"pod": ""}, {"pod": ".."}, {"pod": "A"}, {"pod": "p" * 254}, {"container": "a.b"}, {"container": "x" * 64},
                       {"cluster": "c d"}, {"extra": "1"}, {"entrypoint": "sh\n"}, {"namespace": 1}, {"entrypoint": ["sh"]}):
            with self.subTest(change=change):
                self.script(("upgrade",))
                self.fails("INVALID_INPUT", self.session.websocket, "/api/webshell/pod", params=dict(base, **change), timeout=1)
        for missing in ("cluster", "namespace", "pod", "container"):
            params = {k: v for k, v in base.items() if k != missing}
            self.script(("upgrade",))
            self.fails("INVALID_INPUT", self.session.websocket, "/api/webshell/pod", params=params, timeout=1)
        for timeout in (0, -1, 3601, True, "5"):
            self.script(("upgrade",))
            self.fails("INVALID_INPUT", self.session.websocket, "/api/webshell/pod", params=base, timeout=timeout)
        self.assertEqual(self.server.upgrades, [])
        for status in (301, 302, 303, 307, 308, 401, 403):
            with self.subTest(status=status):
                self.script(("upgrade",))
                with patch.object(Handler, "upgrade", lambda h, s=status: upgrade(h, status=s)):
                    self.fails("AUTH_REQUIRED", self.session.websocket, "/api/webshell/pod", params=base, timeout=1)
        self.script(("upgrade",))
        with patch.object(Handler, "upgrade", lambda h: upgrade(h, status=500)):
            self.fails("REQUEST_ERROR", self.session.websocket, "/api/webshell/pod", params=base, timeout=1)
        self.script(("upgrade",))
        with patch.object(Handler, "upgrade", lambda h: upgrade(h, accept="wrong")):
            self.fails("REQUEST_ERROR", self.session.websocket, "/api/webshell/pod", params=base, timeout=1)
        self.script(("status", 401))
        self.fails("AUTH_REQUIRED", self.session.websocket, "/api/webshell/pod", params=base, timeout=1)

    def test_websocket_without_the_frame_dependency_is_dependency_missing(self):
        with patch.dict(sys.modules, {"websocket": None}):
            self.fails("DEPENDENCY_MISSING", self.session.websocket, "/api/webshell/pod",
                       params={"cluster": "c", "namespace": "n", "pod": "p", "container": "x"}, timeout=1)
        self.assertEqual(self.server.upgrades, [])

    def test_socket_read_errors_are_request_errors(self):
        self.script(("upgrade",), ("upgrade",))
        sock = self.session.websocket("/api/webshell/pod", params={"cluster": "c", "namespace": "n", "pod": "p", "container": "x"}, timeout=1)
        self.fails("REQUEST_ERROR", sock.read)
        sock.close()


def websocket_client_loadable():
    try:
        import websocket  # noqa: F401
        return True
    except ImportError:
        return False


@unittest.skipUnless(websocket_client_loadable(), "需要 websocket-client")
class FirstFrameTest(unittest.TestCase):
    """A frame sent in the same segment as the 101 must reach the real frame parser, not an HTTP buffer."""

    def serve(self, server, frames):
        conn, _ = server.accept()
        with conn:
            raw = b""
            while b"\r\n\r\n" not in raw:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                raw += chunk
            key = next(line.split(b":", 1)[1].strip() for line in raw.split(b"\r\n") if line.lower().startswith(b"sec-websocket-key:"))
            accept = base64.b64encode(hashlib.sha1(key + WS_GUID.encode()).digest())
            conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                         b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n" + frames)
            conn.settimeout(5)
            try:
                while conn.recv(1024):
                    pass
            except OSError:
                pass

    def test_frames_sent_right_after_the_101_are_not_lost(self):
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        server.settimeout(5)
        self.addCleanup(server.close)
        worker = threading.Thread(target=self.serve, args=(server, b"\x81\x04sh$ \x81\x02ok"), daemon=True)
        worker.start()
        session = AppSession("http://127.0.0.1:%d" % server.getsockname()[1], entry_path="/pages/x", app_cookies=("sy_sso_token",), user="sample-account")
        sock = session.websocket("/api/webshell/pod", params={"cluster": "c", "namespace": "n", "pod": "p", "container": "x"}, timeout=5)
        self.assertTrue(sock.readable)
        self.assertEqual((sock.read(), sock.read()), ("sh$ ", "ok"))
        self.assertFalse(sock.readable)
        sock.close()
        worker.join(5)
