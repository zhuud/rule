"""sy_sso.bridge: the frozen contract business Skills code against (reference.md, 业务 Skill 契约)."""

import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sy_sso import bridge  # noqa: E402
from sy_sso.bridge import FailureMapper, encode, redact, state_dir  # noqa: E402
from sy_sso.common import Failure  # noqa: E402


class BusinessError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


class RedactTest(unittest.TestCase):
    def test_walks_nested_containers_and_strings_and_returns_a_new_object(self):
        original = {"rows": [{"uid": "ab-12", "note": "ok"}], "name": "ab", "count": 3, "none": None, "flag": True}
        out = redact(original, ["ab-12", "ab"])
        self.assertEqual(out, {"rows": [{"uid": "[redacted]", "note": "ok"}], "name": "[redacted]", "count": 3, "none": None, "flag": True})
        self.assertEqual(original["name"], "ab")
        self.assertEqual(redact(("ab", 1), ["ab"]), ["[redacted]", 1])

    def test_empty_values_are_ignored_and_longer_values_win_over_substrings(self):
        self.assertEqual(redact("abc", ["", "x"]), "abc")
        self.assertEqual(redact({"k": "xx1"}, ["xx1", "xx"]), {"k": "[redacted]"})
        # Leftmost match wins; equal-length secrets give one stable answer regardless of set iteration order.
        for _ in range(20):
            self.assertEqual(redact("abcde", ["cde", "abc"]), "[redacted]de")
            self.assertEqual(redact("abcde", ["bcd", "cde"]), "a[redacted]e")
            self.assertEqual(redact("xaybx", ["bx", "ay"]), "x[redacted][redacted]")
        self.assertEqual(redact({"ab": "ab"}, ["ab"]), {"[redacted]": "[redacted]"})
        self.assertEqual(redact("[redacted]", ["[redacted]"]), "[redacted]")
        self.assertEqual(redact("secret", ["se", "cret", "secret"]), "[redacted]")

    def test_output_encodes_after_redaction(self):
        self.assertEqual(json.loads(bridge.output({"token": "secret-1"}, secrets=["secret-1"])), {"token": "[redacted]"})
        self.assertEqual(encode({"中文": "é"}), '{"中文":"é"}'.encode("utf-8"))
        with self.assertRaises(Failure):
            encode(float("nan"))


class FailureMapperTest(unittest.TestCase):
    def test_translates_codes_but_never_the_original_message(self):
        mapper = FailureMapper(BusinessError, {"AUTH_REQUIRED": "请先登录"})

        def boom():
            raise Failure("AUTH_REQUIRED")

        def other():
            raise Failure("REQUEST_ERROR")

        def fine():
            return "ok"

        with self.assertRaises(BusinessError) as caught:
            mapper(boom)
        self.assertEqual((caught.exception.code, caught.exception.message), ("AUTH_REQUIRED", "请先登录"))
        self.assertIsNone(caught.exception.__cause__)
        with self.assertRaises(BusinessError) as caught:
            mapper(other)
        self.assertEqual((caught.exception.code, caught.exception.message), ("REQUEST_ERROR", bridge.DEFAULT_MESSAGE))
        self.assertEqual(mapper(lambda *a, **k: (a, k), 1, key=2), ((1,), {"key": 2}))

    def test_other_exceptions_pass_through(self):
        def boom():
            raise ValueError("x")
        with self.assertRaises(ValueError):
            FailureMapper(BusinessError, {})(boom)


class StateDirTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = patch.dict(os.environ, {"HOME": str(self.home)}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_creates_a_private_directory_and_rejects_symlinks(self):
        path = state_dir("sy-fixture")
        self.assertEqual((path, stat.S_IMODE(path.stat().st_mode)), (self.home / ".local/state/sy-fixture", 0o700))
        (self.home / ".local/state/sy-fixture").rename(self.home / "moved")
        (self.home / ".local/state/sy-fixture").symlink_to(self.home / "moved")
        with self.assertRaises(Failure) as caught:
            state_dir("sy-fixture")
        self.assertEqual(caught.exception.code, "LOCAL_ERROR")

    def test_rejects_foreign_owner_and_group_access(self):
        state_dir("sy-fixture")
        with patch("sy_sso.store.os.geteuid", return_value=os.geteuid() + 1):
            with self.assertRaises(Failure) as caught:
                state_dir("sy-fixture")
        self.assertEqual(caught.exception.code, "LOCAL_ERROR")
        (self.home / ".local/state/sy-fixture").chmod(0o750)
        with self.assertRaises(Failure) as caught:
            state_dir("sy-fixture")
        self.assertEqual(caught.exception.code, "LOCAL_ERROR")

    def test_rejects_path_like_names(self):
        for name in ("", "a/b", ".", "..", None):
            with self.subTest(name=name):
                with self.assertRaises(Failure):
                    state_dir(name)


class LoadSsoTest(unittest.TestCase):
    def test_missing_home_is_dependency_missing(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"SY_SSO_HOME": tmp}, clear=True):
            with self.assertRaises(Failure) as caught:
                bridge.load_sso()
        self.assertEqual(caught.exception.code, "DEPENDENCY_MISSING")

    def test_explicit_home_imports_the_package(self):
        home = str(Path(__file__).resolve().parents[1])
        with patch.dict(os.environ, {"SY_SSO_HOME": home}, clear=True):
            module = bridge.load_sso()
        self.assertEqual(module.__name__, "sy_sso")
        self.assertTrue(hasattr(module, "auth"))


class AppSessionRedactTest(unittest.TestCase):
    def test_app_session_redacts_with_its_own_cookie_values(self):
        from sy_sso.appauth import AppSession
        session = AppSession("https://pm.sy.soyoung.com", entry_path="/e", cookies=[
            {"origin": "https://pm.sy.soyoung.com", "name": "sy_sso_token", "value": "cookie-one", "domain": None, "path": "/",
             "expires": None, "secure": True, "http_only": True, "same_site": None}])
        self.assertEqual(session.cookie_values(), ["cookie-one"])
        self.assertEqual(session.redact({"header": "Cookie: sy_sso_token=cookie-one; x=1"}), {"header": "Cookie: sy_sso_token=[redacted]; x=1"})
        self.assertEqual(bridge.output({"a": "cookie-one"}, secrets=session.cookie_values()), b'{"a":"[redacted]"}')


class ExitCodesTest(unittest.TestCase):
    def test_every_contract_code_is_listed_and_others_default_to_one(self):
        self.assertEqual(bridge.EXIT_CODES, {"INVALID_INPUT": 2, "AUTH_REQUIRED": 2, "AUTH_TIMEOUT": 3, "CONFIG_ERROR": 2,
                                            "DEPENDENCY_MISSING": 2, "UNSUPPORTED": 4, "UNSUPPORTED_EVENT": 4,
                                            "PERMISSION_DENIED": 1, "CANCELED": 130})


if __name__ == "__main__":
    unittest.main()
