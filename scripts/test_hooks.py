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

    @patch.object(lib, "format_file")
    def test_format_and_state_by_client(self, format_file):
        source = self.root / "cursor.js"
        source.touch()
        self.run_format("cursor", conversation_id="session", file_path=source.name, workspace_roots=[str(self.root)])
        format_file.assert_called_once_with(source)
        self.assertFalse(lib.STATE_DIR.exists())
        for client, tool, key in (("codex", None, "file_path"), ("claude", "Edit", "filePath"),
                                  ("deepseek", "write", "file_path")):
            with self.subTest(client=client):
                source = self.root / f"{client}.js"
                source.touch()
                format_file.reset_mock()
                self.run_format(client, session_id="session", cwd=str(self.root), tool_input={key: source.name},
                                **({"tool_name": tool} if tool else {}))
                format_file.assert_called_once_with(source)
                self.assertEqual(lib.recorded_files({"session_id": "session", "_hook_client": client}), [source])

    def paths(self, tool, **data):
        payload = {"cwd": str(self.root), "tool_name": tool, "tool_input": data}
        return [str(path.relative_to(self.root)) for path in lib.edited_paths(payload)]

    def test_editor_writes(self):
        self.assertEqual(self.paths(None, command="view", path="app.ts"), [])
        for command in ("create", "insert", "str_replace"):
            self.assertEqual(self.paths("str_replace_editor", command=command, path="app.ts"), ["app.ts"])

    def test_remove_files_keeps_unchecked_files(self):
        first = self.root / "first.js"
        second = self.root / "second.js"
        lib._state_file({"session_id": "session"}).parent.mkdir(parents=True)
        lib._state_file({"session_id": "session"}).write_text(f"{first}\n{second}\n")
        lib.remove_files({"session_id": "session"}, [first])
        self.assertEqual(lib.recorded_files({"session_id": "session"}), [second])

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
    def test_module_suffixes(self, run):
        (self.root / "package.json").write_text("{}")
        (self.root / "tsconfig.json").write_text("{}")
        tools = self.root / "node_modules/.bin"
        tools.mkdir(parents=True)
        for name in ("prettier", "eslint", "tsc"):
            (tools / name).touch()
        run.return_value.stdout = "[]"
        styles = ("css", "scss", "sass", "less")
        for suffix in ("mjs", "cjs", "mts", "cts", "vue", *styles):
            with self.subTest(suffix=suffix):
                source = self.root / f"mod.{suffix}"
                source.touch()
                run.reset_mock()
                lib.format_edited_files({"tool_input": {"file_path": str(source)}})
                lib.lint_problems([source])
                commands = [Path(call.args[0][0]).name for call in run.call_args_list]
                expected = ["prettier"]
                if suffix not in styles:
                    expected.append("eslint")
                self.assertEqual(commands, expected)
        self.assertEqual(self.paths("Write", file_path="tsconfig.json"), [])


if __name__ == "__main__":
    unittest.main()
