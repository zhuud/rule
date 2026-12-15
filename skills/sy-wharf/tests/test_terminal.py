"""pod-terminal: argument gating, and the real handshake through sy-sso against a loopback WebSocket server."""
import argparse
import base64
import hashlib
import json
import os
import socket
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))
sys.path.insert(0, str(HERE.parents[1] / "sy-sso"))
from sy_wharf import terminal
from sy_wharf.common import WharfError

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
SSO = HERE.parents[1] / "sy-sso"


def real_sso_loadable():
    """The handshake goes through the real sy_sso.appauth; without it these cases skip instead of failing."""
    try:
        import sy_sso.appauth  # noqa: F401
        return True
    except Exception:
        return False


def websocket_client_loadable():
    try:
        import websocket  # noqa: F401
        return True
    except ImportError:
        return False


def ws_frame(payload):
    data = payload.encode() if isinstance(payload, str) else payload
    header = bytearray([0x81])
    n = len(data)
    if n < 126:
        header.append(0x80 | n)
    elif n < 65536:
        header.append(0x80 | 126); header += struct.pack(">H", n)
    else:
        header.append(0x80 | 127); header += struct.pack(">Q", n)
    mask = os.urandom(4)
    return bytes(header + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))


def upgrade_once(server, seen):
    """Accept one HTTP upgrade, answer 101, send one text frame, echo nothing back, close."""
    conn, _ = server.accept()
    try:
        raw = b""
        while b"\r\n\r\n" not in raw:
            chunk = conn.recv(4096)
            if not chunk:
                return
            raw += chunk
        head = raw.decode("latin1")
        lines = head.split("\r\n")
        seen["request"] = lines[0]
        seen["headers"] = {k.strip().lower(): v.strip() for k, _, v in (l.partition(":") for l in lines[1:] if ":" in l)}
        key = seen["headers"].get("sec-websocket-key", "")
        accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
        conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      "Sec-WebSocket-Accept: %s\r\n\r\n" % accept).encode() + b"\x81\x04sh$ ")  # first frame in the same segment as the 101
        # 等服务端读到对端关闭再收尾：提前 shutdown 会让 RST 抢在客户端读帧之前，造成偶发 REQUEST_ERROR。
        conn.settimeout(8)
        try:
            while conn.recv(1024):
                pass
        except OSError:
            pass
    finally:
        try:
            conn.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        conn.close()


class TerminalTest(unittest.TestCase):
    def test_timeout_and_name_gates(self):
        for value in ("0s", "121s", "abc", "", "5x"):
            with self.subTest(value=value), self.assertRaises(WharfError):
                terminal._seconds(value)
        self.assertEqual(terminal._seconds("15s"), 15)
        self.assertEqual(terminal._seconds("2m"), 120)

    def test_run_refuses_without_a_tty_before_any_network(self):
        class Spy:
            def websocket(self, *a, **k):
                raise AssertionError("must not connect")
        with self.assertRaises(WharfError) as err:
            terminal.run(Spy(), argparse.Namespace(timeout="15s"))
        self.assertEqual(err.exception.code, "UNSUPPORTED")

    def test_terminal_delegates_to_wharf_session_with_resolved_parameters(self):
        from sy_wharf.client import Session
        api = Session()
        params = {"cluster": "test", "namespace": "ns", "pod": "pod", "container": "app"}
        failure = WharfError("REQUEST_FAILED", "握手失败")
        with patch.multiple(terminal, sys=Mock(), import_module=Mock(), resolve=Mock(return_value=("test", params))):
            with patch.object(terminal.termios, "tcgetattr"), self.assertRaises(WharfError), \
                    patch.object(Session, "websocket", autospec=True, side_effect=failure) as connect:
                terminal.run(api, argparse.Namespace(timeout="15s"))
        connect.assert_called_once_with(api, params, timeout=15)

    @unittest.skipUnless(real_sso_loadable() and websocket_client_loadable(), "需要真实 sy_sso.appauth 与 websocket-client")
    def test_real_handshake_sends_wharf_params_and_reads_the_first_frame(self):
        from sy_sso.appauth import AppSession

        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("127.0.0.1", 0)); server.listen(1); server.settimeout(5)
        self.addCleanup(server.close)
        seen = {}
        params = {"cluster": "k8s-test", "namespace": "ns-a", "pod": "app-7d9f-abcde", "container": "go-rpc", "entrypoint": "sh"}

        import threading
        worker = threading.Thread(target=upgrade_once, args=(server, seen), daemon=True); worker.start()
        session = AppSession("http://127.0.0.1:%d" % server.getsockname()[1], entry_path="/dev/mp",
                             cookies=(), app_cookies=("secgate_token", "sy_infra_token"), user="tester")
        sock = session.websocket("/api/webshell/pod", params=params, timeout=5)
        first = sock.read()
        sock.close(); worker.join(5)

        self.assertEqual(first, "sh$ ")
        method, target, _ = seen["request"].split(" ")
        self.assertEqual(method, "GET")
        url = urlsplit(target)
        self.assertEqual(url.path, "/api/webshell/pod")
        self.assertEqual(parse_qs(url.query), {k: [v] for k, v in params.items()})
        self.assertEqual(seen["headers"].get("origin"), session.origin)
        self.assertEqual(seen["headers"].get("upgrade", "").lower(), "websocket")

    @unittest.skipUnless(real_sso_loadable(), "需要真实 sy_sso.appauth")
    def test_handshake_rejects_params_outside_the_whitelist(self):
        from sy_sso.appauth import AppSession
        from sy_sso.common import Failure
        session = AppSession("http://127.0.0.1:9", entry_path="/dev/mp", cookies=(), app_cookies=(), user="tester")
        for path, bad in (("/api/other", {"cluster": "a", "namespace": "b", "pod": "c", "container": "d"}),
                          ("/api/webshell/pod", {"cluster": "a", "namespace": "b", "pod": "c", "container": "d", "cmd": "rm -rf /"})):
            with self.subTest(path=path, bad=bad), self.assertRaises(Failure):
                session.websocket(path, params=bad, timeout=5)
