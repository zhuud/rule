import io
import os
import stat
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sy_sso.common import Failure
from sy_sso import qr
from sy_sso.qr import show_qr, wait_for_scan


URL = "https://example.invalid/scan?state=fixture-only"


class QrTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"SY_SSO_QR_OPEN": "0"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_private_png_is_ready_and_flushed_before_yield(self):
        stream = io.StringIO()
        with mock.patch.object(stream, "flush", wraps=stream.flush) as flush:
            with show_qr(URL, stream):
                prefix = "二维码图片："
                line = stream.getvalue()
                path = Path(line.removeprefix(prefix).rstrip("\n"))
                self.assertEqual(line, f"{prefix}{path}\n")
                self.assertNotIn("fixture-only", line)
                flush.assert_called_once_with()
                self.assertTrue(path.is_absolute())
                self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                self.assert_png(path.read_bytes())
        self.assertFalse(path.parent.exists())

    def assert_png(self, png):
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        pos, chunks = 8, []
        while pos < len(png):
            size, kind = struct.unpack_from(">I4s", png, pos)
            data = png[pos + 8:pos + 8 + size]
            self.assertEqual(zlib.crc32(kind + data), struct.unpack_from(">I", png, pos + 8 + size)[0])
            chunks.append((kind, data))
            pos += size + 12
        self.assertEqual(pos, len(png))
        self.assertEqual([kind for kind, _ in chunks], [b"IHDR", b"IDAT", b"IEND"])
        w, h, *format_fields = struct.unpack(">IIBBBBB", chunks[0][1])
        self.assertEqual(format_fields, [1, 0, 0, 0, 0])
        self.assertEqual(w, h)
        stride = (w + 7) // 8 + 1
        image = zlib.decompress(chunks[1][1])
        self.assertEqual(len(image), stride * h)
        for y in range(h):
            row = image[y * stride:(y + 1) * stride]
            self.assertEqual(row[0], 0)
            self.assertEqual(row[1:5] + row[-4:], b"\xff" * 8)
            if y < 32 or y >= h - 32:
                self.assertEqual(row[1:], b"\xff" * (stride - 1))
        # The first dark row starts at the finder pattern after the 4-module border.
        self.assertEqual(image[32 * stride + 5:32 * stride + 12], bytes(7))

    def test_caller_errors_and_interrupts_propagate_after_cleanup(self):
        for error in (Failure("AUTH_TIMEOUT"), ValueError("poll"), KeyboardInterrupt()):
            with self.subTest(error=type(error)), self.assertRaises(type(error)) as caught:
                with show_qr(URL, io.StringIO()) as path:
                    raise error
            self.assertIs(caught.exception, error)
            self.assertFalse(Path(path).parent.exists())

    def test_failed_publication_is_private_and_leaves_nothing(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.object(tempfile, "tempdir", root):
            faulty = io.StringIO()
            with mock.patch.object(faulty, "flush", side_effect=OSError(URL)):
                for payload, stream in ((URL, faulty), (URL * 300, io.StringIO())):
                    with self.subTest(length=len(payload)), self.assertRaises(Failure) as caught:
                        with show_qr(payload, stream):
                            self.fail("failed publication entered waiting phase")
                    self.assertEqual(str(caught.exception), "LOCAL_ERROR")
                    self.assertNotIn(URL, stream.getvalue())
                    self.assertEqual(os.listdir(root), [])

    def test_wait_for_scan_returns_the_first_answer_and_times_out_without_another_poll(self):
        answers = iter([None, None, "grant"])
        with mock.patch.object(qr.time, "sleep", lambda s: None):
            self.assertEqual(wait_for_scan(URL, io.StringIO(), lambda: next(answers), interval=0, timeout=5), "grant")
        polls = []
        with self.assertRaises(Failure) as caught:
            wait_for_scan(URL, io.StringIO(), lambda: polls.append(1), interval=0, timeout=0)
        self.assertEqual((caught.exception.code, polls), ("AUTH_TIMEOUT", []))

    def test_reveal_opens_the_png_locally_and_can_be_switched_off(self):
        calls = []
        with mock.patch.object(qr.subprocess, "run", lambda argv, **kwargs: calls.append(argv)), \
                mock.patch.object(qr.sys, "platform", "darwin"), \
                mock.patch.dict(os.environ, {}, clear=True):
            qr._reveal("/tmp/qr.png")
            self.assertEqual(calls, [["open", "/tmp/qr.png"]])
            os.environ["SY_SSO_QR_OPEN"] = "0"
            qr._reveal("/tmp/qr.png")
            self.assertEqual(calls, [["open", "/tmp/qr.png"]])
        with mock.patch.object(qr.subprocess, "run", mock.Mock(side_effect=OSError("no opener"))), \
                mock.patch.object(qr.sys, "platform", "darwin"), \
                mock.patch.dict(os.environ, {}, clear=True):
            qr._reveal("/tmp/qr.png")
