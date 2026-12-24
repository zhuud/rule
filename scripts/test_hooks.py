"""四端格式化事件与共享文件筛选。"""

import io
import json
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

HOOKS = Path(__file__).resolve().parents[1] / "hooks"
with patch.object(sys, "path", [str(HOOKS.parent), *sys.path]):
    from hooks import lib


class HookTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        state = patch.object(lib, "STATE_DIR", self.root / "state")
        state.start()
        self.addCleanup(state.stop)

    def run_format(self, client, **payload):
        output = io.StringIO()
        stdin = io.StringIO(json.dumps(payload))
        with patch.dict(sys.modules, lib=lib), patch.multiple(
            sys, path=sys.path[:], dont_write_bytecode=True, stdin=stdin, stdout=output
        ):
            runpy.run_path(str(HOOKS / client / "format.py"), run_name="__main__")
        self.assertEqual(output.getvalue().strip(), "" if client == "codex" else "{}")

    def test_read_only_and_missing_input(self):
        source = self.root / "unchanged.js"
        source.touch()
        for tool, data in (
            ("str_replace_editor", {"path": str(source), "command": "view"}),
            ("str_replace_editor", {"path": str(source)}),
            ("str_replace_editor", {"path": str(source), "command": "unknown"}),
            ("read", {"file_path": str(source)}),
            ("write", None), ("bash", {}), ("apply_patch", []),
        ):
            with self.subTest(tool=tool, data=data), patch.object(lib, "format_file") as format_file:
                self.run_format("deepseek", session_id="session", tool_name=tool, tool_input=data)
                format_file.assert_not_called()
        self.assertFalse(lib.STATE_DIR.exists())

    def setup_package(self):
        (self.root / "package.json").write_text("{}")
        (self.root / "tsconfig.json").write_text("{}")
        tools = self.root / "node_modules/.bin"
        tools.mkdir(parents=True)
        for name in ("prettier", "eslint", "tsc"):
            (tools / name).touch()
        return tools / "prettier"

    @patch.object(lib, "run")
    def test_format_only_by_client(self, run):
        prettier = self.setup_package()
        source = self.root / "app.ts"
        source.touch()
        for client, payload in (
            ("cursor", {"conversation_id": "session", "file_path": source.name, "workspace_roots": [str(self.root)]}),
            ("codex", {"tool_input": {"file_path": source.name}}),
            ("claude", {"tool_name": "Edit", "tool_input": {"filePath": source.name}}),
            ("deepseek", {"tool_name": "write", "tool_input": {"file_path": source.name}}),
        ):
            with self.subTest(client=client):
                run.reset_mock()
                if client != "cursor":
                    payload.update(session_id="session", cwd=str(self.root))
                self.run_format(client, **payload)
                run.assert_called_once_with([str(prettier), "--write", "--log-level", "silent", str(source)],
                                            cwd=self.root)
                self.assertFalse(lib.STATE_DIR.exists())

    def paths(self, tool, **data):
        payload = {"cwd": str(self.root), "tool_name": tool, "tool_input": data}
        return [str(path.relative_to(self.root)) for path in lib.edited_paths(payload)]

    def test_editor_writes(self):
        self.assertEqual(self.paths(None, command="view", path="app.ts"), [])
        for command in ("create", "insert", "str_replace"):
            self.assertEqual(self.paths("str_replace_editor", command=command, path="app.ts"), ["app.ts"])

    def test_patch_uses_move_destination_and_ignores_body(self):
        text = ("*** Begin Patch\n*** Update File: old.ts\n*** Move to: new name.ts\n@@\n"
                "-old\n+// > other.js\n*** Add File: style.css\n*** Update File: app.vue\n"
                "*** Delete File: deleted.go\n*** End Patch")
        expected = ["new name.ts", "style.css", "app.vue"]
        self.assertEqual(self.paths("apply_patch", input=text), expected)
        self.assertEqual(self.paths("apply_patch", command=text), expected)
        command = f"apply_patch <<'PATCH'\n{text}\nPATCH\ncat <<EOF\n*** Add File: unrelated.js\nEOF"
        self.assertEqual(self.paths("Bash", command=command), expected)

    def test_shell_outputs_only(self):
        for command in ("echo result > out.js", "echo result >>out.js", "cat > out.js <<EOF\ndata\nEOF",
                        "cat <<EOF > out.js\ndata\nEOF", 'printf "%s\\n" x > "out.js" 2>&1'):
            with self.subTest(command=command):
                self.assertEqual(self.paths("bash", command=command), ["out.js"])
        for command in ("echo 'example > not.js'", 'echo "example > not.js"', "echo ok # > not.js",
                        "cat <<EOF\n> not.js\nEOF", r"echo \> not.js", "[[ a > not.js ]]", "cat not.js",
                        "cat <> not.js", "cat <<EOF\n*** Update File: not.js\nEOF"):
            with self.subTest(command=command):
                self.assertEqual(self.paths("Bash", command=command), [])
        self.assertEqual(self.paths("Edit", file_path="app.js", command="echo result > not.js"), ["app.js"])

    @patch.object(lib, "run")
    @patch.object(lib, "tool", return_value="golangci-lint")
    def test_go_format_only(self, tool, run):
        (self.root / "go.mod").touch()
        config = self.root / ".golangci.yml"
        config.touch()
        source = self.root / "main.go"
        source.touch()
        lib.format_edited_files({"tool_input": {"file_path": str(source)}})
        tool.assert_called_once_with("golangci-lint")
        run.assert_called_once_with(["golangci-lint", "fmt", "-c", str(config), str(source)], cwd=self.root)
        self.assertFalse(lib.STATE_DIR.exists())

    @patch.object(lib, "run")
    def test_module_suffixes(self, run):
        prettier = self.setup_package()
        for suffix in ("mjs", "cjs", "mts", "cts", "vue", "css", "scss", "sass", "less"):
            with self.subTest(suffix=suffix):
                source = self.root / f"mod.{suffix}"
                source.touch()
                run.reset_mock()
                lib.format_edited_files({"tool_input": {"file_path": str(source)}})
                run.assert_called_once_with([str(prettier), "--write", "--log-level", "silent", str(source)],
                                            cwd=self.root)
        self.assertEqual(self.paths("Write", file_path="tsconfig.json"), [])


if __name__ == "__main__":
    unittest.main()
