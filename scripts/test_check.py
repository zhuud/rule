"""在临时仓库中校验 Skill 发现、依赖和模块索引。"""

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import check


class SkillCheckTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.skill = self.root / "skills/demo"
        self.skill.mkdir(parents=True)
        (self.root / "README.md").touch()
        (self.root / "rules/en").mkdir(parents=True)
        self.entry = "---\ndescription: Test\nalwaysApply: true\n---\n## 1. Module index\n"
        for name in ("rules/general.mdc", "rules/en/general.mdc"):
            (self.root / name).write_text(self.entry)
        self.header = "---\nname: demo\ndescription: Test\n---\n"

    def check_repo(self, expected, message):
        output = io.StringIO()
        with patch.multiple(check, ROOT=self.root, errors=[], warnings=[]), redirect_stdout(output):
            self.assertEqual(check.main(), expected, output.getvalue())
        self.assertIn(message, output.getvalue())

    def test_empty_skill_directory(self):
        self.check_repo(1, "skills/demo/SKILL.md")

    def test_no_skills(self):
        self.skill.rmdir()
        (self.root / "skills/.DS_Store").touch()
        self.check_repo(1, "skills/")

    def test_skill_entry_is_directory(self):
        (self.skill / "SKILL.md").mkdir()
        self.check_repo(1, "skills/demo/SKILL.md")

    def test_broken_reference_dependency(self):
        (self.skill / "SKILL.md").write_text(self.header + "[详情](reference.md)")
        (self.skill / "reference.md").write_text("[依赖](../other/SKILL.md#usage)")
        self.check_repo(1, "../other/SKILL.md#usage")

    def test_command_entry(self):
        (self.skill / "SKILL.md").write_text(self.header + "入口 `bin/demo`。")
        self.check_repo(1, "bin/demo")
        (self.skill / "bin").mkdir()
        script = self.skill / "bin/demo"
        script.touch(mode=0o644)
        (self.skill / "SKILL.md").write_text(self.header + "入口 [demo](bin/demo)。")
        self.check_repo(1, "bin/demo")
        script.chmod(0o755)
        self.check_repo(0, "Skill 1 个")

    def test_no_skills_in_index(self):
        (self.skill / "SKILL.md").write_text(self.header)
        for entry, row in (
            ("rules/general.mdc", "| Task | `demo` |"),
            ("rules/general.mdc", "- [demo](../skills/demo/SKILL.md#usage)"),
            ("rules/en/general.mdc", f"| Task | [demo]({check.REMOTE}skills/demo/SKILL.md) |"),
        ):
            with self.subTest(entry=entry):
                path = self.root / entry
                path.write_text(self.entry + row)
                self.check_repo(1, f"{entry}: Skill")
                path.write_text(self.entry)

    def test_mentions_and_fenced_examples_are_allowed(self):
        (self.skill / "SKILL.md").write_text(self.header + "```\n`bin/missing`\n```\n")
        (self.root / "rules/general.mdc").write_text(
            self.entry + "```\n| Task | `demo` |\n```\n"
            "## 2. Plan\nUse `demo`.\n| Task | [demo](../skills/demo/SKILL.md) |\n"
        )
        self.check_repo(0, "Skill 1 个")


if __name__ == "__main__":
    unittest.main()
