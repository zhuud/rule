"""用临时业务项目和假工具验证全量 lint 命令。"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().with_name("lint.py")
TEMPLATE = SCRIPT.parents[1] / "lint" / "golangci.yml"


class LintTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "my app"
        self.local = self.root / "node_modules" / ".bin"
        self.local.mkdir(parents=True)
        self.bin = self.root.parent / "bin"
        self.bin.mkdir()
        self.env = dict(os.environ, PATH=str(self.bin))
        self.env.pop("GOMAXPROCS", None)

    def tool(self, path, code=0):
        path.write_text(
            "#!/bin/sh\n"
            'printf "%s|%s|%s\\n" "${0##*/}" "${GOMAXPROCS-unset}" "$*"\n'
            f'echo "${{0##*/}} diagnostic" >&2\nexit {code}\n'
        )
        path.chmod(0o755)

    def lint(self):
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT)], cwd=self.root, env=self.env, capture_output=True, text=True
        )

    def test_mixed_project_runs_all_checks(self):
        for name in ("go.mod", "package.json", "tsconfig.json"):
            (self.root / name).touch()
        self.tool(self.bin / "golangci-lint")
        for name in ("eslint", "vue-tsc", "tsc"):
            self.tool(self.local / name)
        result = self.lint()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            f"golangci-lint|2|run -c {TEMPLATE} ./...",
            "eslint|unset|.",
            "vue-tsc|unset|--noEmit",
        ])

    def test_go_prefers_nearest_config_and_preserves_concurrency(self):
        (self.root / "go.mod").touch()
        self.tool(self.bin / "golangci-lint")
        self.env["GOMAXPROCS"] = "6"
        for config in (self.root.parent / ".golangci.yml", self.root / ".golangci.toml"):
            with self.subTest(config=config):
                config.touch()
                result = self.lint()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), f"golangci-lint|6|run -c {config} ./...")

    def test_frontend_only_checks_types_with_tsconfig(self):
        (self.root / "package.json").touch()
        self.tool(self.local / "eslint")
        self.tool(self.local / "tsc")
        result = self.lint()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["eslint|unset|."])
        (self.root / "tsconfig.json").touch()
        result = self.lint()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ["eslint|unset|.", "tsc|unset|--noEmit"])

    def test_no_target_in_working_directory(self):
        (self.root.parent / "go.mod").touch()
        self.tool(self.bin / "golangci-lint")
        (self.root / "web").mkdir()
        (self.root / "web" / "package.json").touch()
        result = self.lint()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("go.mod", result.stderr)
        self.assertIn("package.json", result.stderr)

    def test_missing_tools_never_fall_back_to_global_node_tools(self):
        for name in ("go.mod", "package.json", "tsconfig.json"):
            (self.root / name).touch()
        for name in ("eslint", "vue-tsc", "tsc"):
            self.tool(self.bin / name)
        result = self.lint()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        for name in ("golangci-lint", "eslint", "vue-tsc", "tsc"):
            self.assertIn(name, result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_missing_or_failing_type_checker_blocks_even_when_eslint_passes(self):
        (self.root / "package.json").touch()
        (self.root / "tsconfig.json").touch()
        self.tool(self.local / "eslint")
        self.assertNotEqual(self.lint().returncode, 0)
        self.tool(self.local / "vue-tsc", code=8)
        self.tool(self.local / "tsc")
        result = self.lint()
        self.assertEqual(result.returncode, 8)
        self.assertIn("vue-tsc diagnostic", result.stderr)
        self.assertNotIn("\ntsc|", result.stdout)

    def test_failure_preserves_diagnostics_and_is_not_masked_by_later_success(self):
        (self.root / "go.mod").touch()
        (self.root / "package.json").touch()
        self.tool(self.bin / "golangci-lint", code=7)
        self.tool(self.local / "eslint")
        result = self.lint()
        self.assertEqual(result.returncode, 7)
        self.assertIn("golangci-lint|", result.stdout)
        self.assertIn("golangci-lint diagnostic", result.stderr)
        self.assertIn("eslint|unset|.", result.stdout)
