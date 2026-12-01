import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class SySsoTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="sy-sso test ")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

    def test_sy_sso_commands_from_installed_skill(self):
        shutil.copytree(Path(__file__).resolve().parents[1], self.directory / ".agents/skills/sy-sso")
        commands = self.directory / ".agents/skills/sy-sso/bin"
        backend = self.directory / ".local/bin/sso-cli"
        tools = self.directory / "tools"
        tools.mkdir()
        (tools / "python3").symlink_to(sys.executable)
        env = dict(os.environ, HOME=str(self.directory), PATH=os.pathsep.join(map(str, (commands, tools))))

        def invoke(*args, **overrides):
            return subprocess.run(["sy-sso", *args], cwd=self.directory, env=dict(env, **overrides),
                                  capture_output=True, text=True)

        self.assertEqual(invoke("--help").returncode, 0)
        self.assertEqual(invoke("status").returncode, 127)
        self.assertNotEqual(invoke("login", "extra").returncode, 0)
        backend.parent.mkdir(parents=True)
        backend.write_text("#!/bin/sh\n"
                           'printf "%s\\n" "$*" >> "$HOME/calls"\n'
                           'case "$*" in\n'
                           '  "auth status") printf "%s" "$OUT"; printf "%s" "$ERR" >&2; exit "$RC";;\n'
                           '  "auth login") printf "QR event" >&2; exit 3;;\n'
                           '  *) exit 64;;\nesac\n')
        backend.chmod(0o755)
        calls = self.directory / "calls"
        for command, code, stdout, stderr, scan in (
                ("status", 2, "", '{"code":"AUTH_REQUIRED"}', False),
                ("login", 0, '{"ok":true,"code":"AUTHENTICATED"}', "", False),
                ("login", 1, "", '{"code":"REQUEST_ERROR"}', False),
                ("login", 2, "", "unexpected", False),
                ("login", 2, "", '{"code":"AUTH_REQUIRED"}', True)):
            with self.subTest(command=command, code=code, scan=scan):
                calls.write_text("")
                result = invoke(command, RC=str(code), OUT=stdout, ERR=stderr)
                self.assertEqual(calls.read_text().splitlines(), ["auth status"] + (["auth login"] if scan else []))
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (3, "", "QR event") if scan else (code, stdout, stderr))
