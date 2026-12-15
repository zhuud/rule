"""The command-line entry point: argument shape, exit codes and the contract-shaped output."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sy_sso import cli  # noqa: E402
from sy_sso.common import MESSAGES, Failure  # noqa: E402

USAGE = "用法：sy-sso login|status --system pm|sqlquery|wharf"


class ParseTest(unittest.TestCase):
    def test_only_login_or_status_with_a_registered_system_parse(self):
        self.assertEqual(cli.parse(["login", "--system", "pm"]), ("login", "pm"))
        self.assertEqual(cli.parse(["status", "--system", "wharf"]), ("status", "wharf"))
        for argv in ([], ["login"], ["status", "pm"], ["status", "--system"], ["status", "--system", ""], ["status", "--system", "PM"],
                     ["status", "--system", "pm", "extra"], ["login", "--system", "pm", "--interactive"], ["logout", "--system", "pm"],
                     ["gateway", "status"], ["status", "-s", "pm"], ["login", "--system=pm"], ["--help", "login"]):
            with self.subTest(argv=argv):
                with self.assertRaises(Failure) as caught:
                    cli.parse(argv)
                self.assertEqual(caught.exception.code, "INVALID_INPUT")


class HelpTest(unittest.TestCase):
    def test_help_prints_usage_and_calls_nothing(self):
        import io
        from contextlib import redirect_stdout
        for argv in (["-h"], ["--help"]):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(cli.main(argv), 0)
            self.assertEqual(out.getvalue().strip(), USAGE)


class ExitCodeTest(unittest.TestCase):
    def codes(self):
        return {"AUTH_REQUIRED": 2, "INVALID_INPUT": 2, "CONFIG_ERROR": 2, "DEPENDENCY_MISSING": 2, "AUTH_TIMEOUT": 3,
                "UNSUPPORTED_EVENT": 4, "UNSUPPORTED": 4, "CANCELED": 130, "REQUEST_ERROR": 1, "LOCAL_ERROR": 1,
                "IDENTITY_MISMATCH": 1, "SESSION_CONFLICT": 1, "PERMISSION_DENIED": 1}

    def test_failures_map_to_contract_exit_codes_with_chinese_messages_only(self):
        import io
        from contextlib import redirect_stderr
        from unittest.mock import patch
        for code, expected in self.codes().items():
            with self.subTest(code=code):
                err = io.StringIO()
                with patch("sy_sso.cli.auth.status", side_effect=Failure(code)), redirect_stderr(err):
                    self.assertEqual(cli.main(["status", "--system", "pm"]), expected)
                payload = json.loads(err.getvalue())
                self.assertEqual((payload["ok"], payload["code"], payload["system"]), (False, code, "pm"))
                self.assertTrue(payload["message"] and all(ord(ch) < 128 or ch.isprintable() for ch in payload["message"]))
                if code == "PERMISSION_DENIED":
                    self.assertNotEqual(payload["message"], MESSAGES["REQUEST_ERROR"])
                for forbidden in ("http", "://", "Cookie", "=", "pm.sy", "fixture"):
                    self.assertNotIn(forbidden, payload["message"])

    def test_invalid_arguments_fail_with_a_json_error_and_no_echo_of_values(self):
        import io
        from contextlib import redirect_stderr
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(cli.main(["status", "--system", "secret-fixture"]), 2)
            self.assertEqual(cli.main(["status", "--secret-fixture"]), 2)
        for line in err.getvalue().splitlines():
            payload = json.loads(line)
            self.assertEqual((payload["ok"], payload["code"]), (False, "INVALID_INPUT"))
            self.assertNotIn("secret-fixture", line)

    def test_cancellation_and_os_errors(self):
        import io
        from contextlib import redirect_stderr
        from unittest.mock import patch
        for exc, code, status in ((KeyboardInterrupt(), "CANCELED", 130), (OSError("private path"), "LOCAL_ERROR", 1)):
            err = io.StringIO()
            with patch("sy_sso.cli.auth.login", side_effect=exc), redirect_stderr(err):
                self.assertEqual(cli.main(["login", "--system", "sqlquery"]), status)
            payload = json.loads(err.getvalue())
            self.assertEqual(payload["code"], code)
            self.assertNotIn("private path", err.getvalue())

    def test_success_prints_one_json_line(self):
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch
        out = io.StringIO()
        with patch("sy_sso.cli.auth.login", return_value={"ok": True, "code": "AUTHENTICATED", "system": "pm"}), redirect_stdout(out):
            self.assertEqual(cli.main(["login", "--system", "pm"]), 0)
        self.assertEqual(out.getvalue(), '{"ok": true, "code": "AUTHENTICATED", "system": "pm"}\n')


class NativeEntryTest(unittest.TestCase):
    def test_bin_entry_runs_under_isolation_and_reports_usage(self):
        env = {"HOME": tempfile.mkdtemp(), "PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"}
        native = subprocess.run([sys.executable, "-B", "-S", str(ROOT / "bin/sy-sso"), "--help"], capture_output=True, text=True, env=env, timeout=15)
        self.assertEqual((native.returncode, native.stdout.strip(), native.stderr), (0, USAGE, ""))
        result = subprocess.run([sys.executable, "-B", "-S", str(ROOT / "bin/sy-sso"), "status", "--system", "wharf"],
                                capture_output=True, text=True, env=env, timeout=15)
        self.assertEqual((result.returncode, result.stdout, json.loads(result.stderr)["code"]), (2, "", "AUTH_REQUIRED"))
