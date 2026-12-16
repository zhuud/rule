"""Publish a private PNG only while the caller is waiting for a scan."""

import os
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from contextlib import contextmanager

from ._vendor.qrcodegen import QrCode
from .common import Failure, _require


def _chunk(kind, data):
    body = kind + data
    return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))


def _png(url):
    if not isinstance(url, str) or not 0 < len(url) <= 7089:
        raise ValueError("invalid QR payload")
    code = QrCode.encode_text(url, QrCode.Ecc.MEDIUM)
    cells = range(-4, code.get_size() + 4)  # Four white modules on every side.
    side = len(cells) * 8
    header = struct.pack(">IIBBBBB", side, side, 1, 0, 0, 0, 0)
    rows = bytearray()
    for y in cells:
        # With 1-bit grayscale, one byte paints eight pixels of a module.
        row = bytes(0 if code.get_module(x, y) else 255 for x in cells)
        rows.extend((b"\0" + row) * 8)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", header)
            + _chunk(b"IDAT", zlib.compress(rows)) + _chunk(b"IEND", b""))


def _reveal(path):
    """Open the PNG with the local desktop viewer: best effort, never raises, never uploads or forwards it."""
    if os.environ.get("SY_SSO_QR_OPEN", "1").strip().lower() in ("0", "false", "no", "off"):
        return
    opener = "open" if sys.platform == "darwin" else "xdg-open" if sys.platform.startswith("linux") else None
    if opener is None:
        return
    try:
        subprocess.run([opener, path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=5, check=False)
    except Exception:
        pass


@contextmanager
def show_qr(url, stream):
    try:
        tmp = tempfile.TemporaryDirectory(prefix="sy-sso-qr-")
    except OSError:
        raise Failure("LOCAL_ERROR") from None
    try:
        try:
            os.chmod(tmp.name, 0o700)
            with tempfile.NamedTemporaryFile(dir=tmp.name, suffix=".png", delete=False) as image:
                os.fchmod(image.fileno(), 0o600)
                image.write(_png(url))
                path = os.path.abspath(image.name)
            print("二维码图片：" + path, file=stream, flush=True)
            _reveal(path)
        except Exception:
            raise Failure("LOCAL_ERROR") from None
        yield path
    finally:
        # Cleanup must never mask the outcome in flight (AUTH_TIMEOUT, CANCELED); the OS reclaims what is left.
        try:
            tmp.cleanup()
        except OSError:
            pass


def wait_for_scan(url, stream, poll, *, interval, timeout):
    """Show the QR, then call poll() until it returns a value; AUTH_TIMEOUT once timeout seconds have passed."""
    until = time.monotonic() + timeout
    with show_qr(url, stream):
        while True:
            _require(time.monotonic() < until, "AUTH_TIMEOUT")
            result = poll()
            if result is not None:
                return result
            time.sleep(min(interval, max(0.0, until - time.monotonic())))
