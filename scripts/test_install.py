"""从安装命令验证四个客户端共用的配置保护和各自的事件格式。"""

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import quote, unquote

from check import LINK, strip_code

ROOT = Path(__file__).resolve().parents[1]


def installer_repo(home):
    """隔离可选的私人 MCP 源，只让测试显式提供虚拟服务。"""
    repo = (home / "repo").resolve()
    for name in ("scripts", "rules", "hooks"):
        shutil.copytree(ROOT / name, repo / name, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("skills", "lint"):
        (repo / name).symlink_to(ROOT / name)
    return repo


def mock_prettier(directory):
    source = directory / "index.js"
    source.touch()
    (directory / "package.json").write_text("{}")
    prettier = directory / "node_modules/.bin/prettier"
    prettier.parent.mkdir(parents=True)
    prettier.write_text('#!/bin/sh\necho formatted >> "$4"\n')
    prettier.chmod(0o700)
    return source


def run_grouped_edit(directory, env, hooks, **fields):
    payload = dict(fields, hook_event_name="PostToolUse", session_id="edited", cwd=str(directory))
    command = hooks["PostToolUse"][0]["hooks"][0]["command"]
    result = subprocess.run(shlex.split(command), input=json.dumps(payload), cwd=directory,
                            env=env, capture_output=True, text=True, check=True)
    return json.loads(result.stdout)


class InstallerTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="rule tests ")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.repo = installer_repo(self.directory)
        self.env = dict(os.environ, HOME=str(self.directory), TMPDIR=str(self.directory),
                        CLAUDE_CONFIG_DIR=str(self.directory / ".claude"),
                        CODEX_HOME=str(self.directory / ".codex"))

    def install(self, client, check=True):
        return subprocess.run([self.repo / "scripts/install.sh", client], cwd=self.directory,
                              env=self.env, capture_output=True, text=True, check=check)

    def test_ui_fidelity_installs_outside_the_rule_index(self):
        for client, entry in (("cursor", ".cursor/rules/general.mdc"),
                              ("claude", ".claude/rules/general.md"), ("codex", ".codex/AGENTS.md"),
                              ("deepseek", ".agents/AGENTS.md")):
            with self.subTest(client=client):
                home = self.directory
                installed = {
                    "cursor": (home / ".cursor/rules", home / ".cursor/hooks.json"),
                    "claude": (home / ".claude/rules", home / ".claude/settings.json"),
                    "codex": (home / ".codex/AGENTS.md", home / ".codex/hooks.json"),
                    "deepseek": (home / ".agents/AGENTS.md", home / ".dsh/hooks.json"),
                }[client]
                completed = self.install(client)
                lines = [line for line in completed.stdout.splitlines()
                         if line.split(" ", 1)[0] in {"rule", "skill", "mcp", "hook"}]
                rule_path, hook_path = installed
                skill_path = home / ".agents/skills"
                self.assertEqual(lines, [
                    f"rule 安装配置到 {rule_path.resolve()}",
                    f"skill 安装配置到 {skill_path.resolve()}",
                    "mcp 未安装",
                    f"hook 安装配置到 {hook_path.resolve()}",
                ])
                index = self.directory / entry
                self.assertNotIn("ui-fidelity", index.read_text())
                skill = self.directory / ".agents/skills/ui-fidelity"
                self.assertEqual((skill / "SKILL.md").read_bytes(),
                                 (ROOT / "skills/ui-fidelity/SKILL.md").read_bytes())
                self.assertEqual((skill / "reference.md").read_bytes(),
                                 (ROOT / "skills/ui-fidelity/reference.md").read_bytes())

    def test_personal_skill_restorable_after_update(self):
        path = self.directory / ".agents/skills/guide-concept"
        path.mkdir(parents=True)
        (path / "notes.md").write_text("personal notes")
        result = self.install("cursor")
        backup, = (self.directory / ".agents/skill-backups").glob("*/guide-concept")
        self.assertIn(str(backup), result.stderr)
        self.assertEqual((backup / "notes.md").read_text(), "personal notes")
        self.assertEqual(path.resolve(), ROOT / "skills/guide-concept")
        self.install("cursor")
        self.assertEqual(list(backup.parent.parent.glob("*/guide-concept")), [backup])

    def test_reinstall_does_not_backup_unchanged_skill_copy(self):
        path = self.directory / ".agents/skills/guide-concept"
        shutil.copytree(ROOT / "skills/guide-concept", path)
        self.install("claude")
        self.assertTrue((path / "SKILL.md").is_file())
        self.assertFalse((self.directory / ".agents/skill-backups").exists())

    def test_sy_sso_cli_runs_after_upgrading_legacy_skill_link(self):
        skill = self.directory / ".agents/skills/sy-sso"
        skill.parent.mkdir(parents=True)
        for client in ("codex", "claude", "cursor"):
            with self.subTest(client=client):
                if skill.is_symlink():
                    skill.unlink()
                skill.symlink_to(ROOT / "legacy-location-that-no-longer-exists")
                self.install(client)
                self.assertEqual(skill.resolve(), ROOT / "skills/sy-sso", "installer must repoint a legacy skill link")
                env = dict(self.env, HOME=str(self.directory))
                helped = subprocess.run([skill / "bin/sy-sso", "--help"], cwd=self.directory,
                                        env=env, capture_output=True, text=True, timeout=10)
                self.assertEqual(helped.returncode, 0, helped.stderr)
                self.assertIn("--system", helped.stdout)
                fresh = subprocess.run([skill / "bin/sy-sso", "status", "--system", "pm"], cwd=self.directory,
                                       env=env, capture_output=True, text=True, timeout=10)
                self.assertEqual(fresh.returncode, 2, fresh.stderr)
                self.assertEqual(fresh.stdout, "")
                failure = json.loads(fresh.stderr)
                self.assertEqual((failure["ok"], failure["code"]), (False, "AUTH_REQUIRED"))
                skill.unlink()

    def test_ui_fidelity_can_be_copied_without_repo_rules(self):
        bundle = self.directory / "ui-fidelity"
        shutil.copytree(ROOT / "skills/ui-fidelity", bundle)
        for doc in bundle.rglob("*.md"):
            with self.subTest(doc=doc.name):
                text = doc.read_text()
                self.assertNotRegex(text, r"\bQA-\d+|\b[\w-]+\.mdc\b")
                for link in LINK.findall(strip_code(text)):
                    if link.startswith(("#", "https://", "http://")):
                        continue
                    target = (doc.parent / unquote(link.partition("#")[0])).resolve()
                    self.assertTrue(target.is_relative_to(bundle.resolve()) and target.is_file(), link)

    def test_invalid_settings_fail_before_replacing_files(self):
        for client in ("cursor", "codex", "claude"):
            with self.subTest(client=client):
                directory = self.directory / f".{client}"
                directory.mkdir()
                settings = directory / ("settings.json" if client == "claude" else "hooks.json")
                settings.write_text("{")
                self.assertNotEqual(self.install(client, check=False).returncode, 0)
                self.assertEqual(list(directory.iterdir()), [settings])
                self.assertFalse((self.directory / ".agents").exists())
                self.assertEqual(settings.read_text(), "{")

    def test_optional_mcp_uses_native_config_for_selected_client(self):
        repo = self.repo
        source = repo / "mcps/mcp.json"
        source.parent.mkdir()
        shared = {"mcpServers": {
            "stdio": {"command": "example", "args": ["a b"], "env": {"TAG": "fixture"}, "timeout": 60},
            "web": {"url": "https://example.invalid", "headers": {"X-Test": "fixture"}},
            "off": {"command": "example", "disabled": True},
        }}
        raw = (json.dumps(shared) + "\r\n").encode()
        self.env.pop("CLAUDE_CONFIG_DIR", None)
        for client, dest in (("cursor", ".cursor/mcp.json"), ("claude", ".claude.json"), ("codex", ".codex/config.toml")):
            with self.subTest(client=client):
                if client == "codex":
                    codex = shutil.which("codex")
                    if sys.platform == "darwin" and codex is None:
                        bundles = ("Codex.app/Contents/Resources/codex",
                                   "ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex")
                        binaries = (apps / binary for apps in (Path("/Applications"), Path.home() / "Applications")
                                    for binary in bundles)
                        codex = next((path for path in binaries if path.is_file() and os.access(path, os.X_OK)), None)
                    if sys.platform == "darwin" and codex:
                        bundled = self.directory / "Applications/Codex.app/Contents/Resources/codex"
                        bundled.parent.mkdir(parents=True)
                        bundled.symlink_to(codex)
                        self.env["PATH"] = "/usr/bin:/bin"
                target = self.directory / dest
                target.parent.mkdir(exist_ok=True)
                if client == "codex":
                    target.write_text('# personal comment\nmodel = "custom"\n[mcp_servers.personal]\ncommand = "keep"\n')
                else:
                    target.write_text(json.dumps({"projects": {}, "mcpServers": {"off": {}, "personal": {"command": "keep"}}}))
                command = [repo / "scripts/install.sh", client]
                previous = target.read_bytes()
                subprocess.run(command, env=self.env, capture_output=True, check=True)
                self.assertEqual(previous, target.read_bytes())
                source.write_bytes(raw)
                if client == "codex" and codex is None:
                    failed = subprocess.run(command, env=self.env, capture_output=True, text=True)
                    self.assertNotEqual(failed.returncode, 0)
                    self.assertIn("未找到 Codex CLI", failed.stderr)
                    self.assertEqual(previous, target.read_bytes())
                    source.unlink()
                    continue
                subprocess.run(command, env=self.env, capture_output=True, check=True)
                installed = target.read_bytes()
                if client == "cursor":
                    self.assertEqual(installed, raw)
                elif client == "claude":
                    config = json.loads(installed)
                    servers = config["mcpServers"]
                    self.assertEqual(config["projects"], {})
                    self.assertEqual(servers["personal"], {"command": "keep"})
                    self.assertEqual(servers["web"], {"type": "http", **shared["mcpServers"]["web"]})
                    self.assertEqual(servers["stdio"], {"type": "stdio", "command": "example", "args": ["a b"],
                                                       "env": {"TAG": "fixture"}})
                    self.assertNotIn("off", servers)
                else:
                    self.assertIn(b"# personal comment", installed)
                    entries = json.loads(subprocess.check_output([codex, "mcp", "list", "--json"],
                                                                 env=self.env, cwd=self.directory))
                    servers = {entry["name"]: entry for entry in entries}
                    self.assertEqual(servers["personal"]["transport"]["command"], "keep")
                    self.assertEqual(servers["web"]["transport"]["http_headers"], {"X-Test": "fixture"})
                    self.assertEqual(servers["stdio"]["tool_timeout_sec"], 60)
                    self.assertFalse(servers["off"]["enabled"])
                if client != "cursor":
                    self.assertFalse((self.directory / f".{client}/mcp.json").exists())
                self.assertEqual(target.stat().st_mode & 0o777, 0o600)
                subprocess.run(command, env=self.env, capture_output=True, check=True)
                self.assertEqual(installed, target.read_bytes())
                source.write_text("{")
                self.assertNotEqual(subprocess.run(command, env=self.env, capture_output=True).returncode, 0)
                self.assertEqual(installed, target.read_bytes())
                source.unlink()

    def test_existing_commands_and_rules_survive_reinstall(self):
        for client in ("cursor", "codex"):
            with self.subTest(client=client):
                directory = self.directory / f".{client}"
                directory.mkdir()
                event = "stop" if client == "cursor" else "Stop"
                foreign = {"type": "command", "command": f"/my-hooks/{client}-lint.py"}
                if client == "cursor":
                    entries = [foreign, {"command": "./hooks/rule-lint.py"}, {"command": "./hooks/cursor-lint.py"}]
                    edit = {"afterFileEdit": [{"command": "./hooks/rule-format.py"}]}
                else:
                    old = {"type": "command", "command": str(directory / "hooks/codex-lint.py")}
                    entries = [{"matcher": "custom", "hooks": [foreign, old]},
                               {"hooks": [{**old, "command": shlex.quote(old["command"])}]}]
                    edit = {}
                    (directory / "AGENTS.md").write_text("# My rules\n")
                settings = directory / "hooks.json"
                settings.write_text(json.dumps({"custom": "keep", "hooks": {event: entries, **edit}}))
                self.install(client)
                installed = settings.read_bytes()
                self.install(client)
                self.assertEqual(settings.read_bytes(), installed)
                config = json.loads(installed)
                self.assertEqual(config["custom"], "keep")
                groups = config["hooks"][event]
                if client == "cursor":
                    self.assertEqual(groups, [foreign])
                    self.assertEqual(config["hooks"]["afterFileEdit"],
                                     [{"command": "./hooks/cursor-format.py", "timeout": 30}])
                    rules = directory / "rules"
                    index = (rules / "general.mdc").read_text()
                    topic = self.repo / "rules/style-web-engineering.mdc"
                    self.assertIn("始终用中文沟通", index)
                    self.assertIn(f"]({quote(str(topic))})", index)
                    self.assertIn(f"]({quote(str(topic))}#security)", index)
                    self.assertEqual((rules / topic.name).read_bytes(), topic.read_bytes())
                    self.assertIn('<a id="security"></a>', topic.read_text())
                    business = self.repo / "rules/style-go-business.mdc"
                    self.assertIn(f"]({quote(str(business))})", index)
                    self.assertEqual((rules / business.name).read_bytes(), business.read_bytes())
                else:
                    self.assertEqual(groups, [{"matcher": "custom", "hooks": [foreign]}])
                    group, = config["hooks"]["PostToolUse"]
                    self.assertEqual(group["matcher"], "apply_patch|Edit|Write|Bash")
                    command, = group["hooks"]
                    self.assertEqual(command["statusMessage"], "格式化刚修改的文件")
                    self.assertEqual(shlex.split(command["command"]), [str(directory / "hooks/codex-format.py")])
                    rules = (directory / "AGENTS.md").read_text()
                    self.assertTrue(rules.startswith("# My rules\n"))
                    self.assertIn("始终用中文沟通", rules)
                    self.assertEqual(rules.count("<!-- zhuud/rule:begin -->"), 1)
                    for name in ("rules/style-go.mdc", "rules/style-go-business.mdc", "rules/style-web-engineering.mdc"):
                        local = quote(str(self.repo / name))
                        remote = "https://github.com/zhuud/rule/blob/master/" + name
                        self.assertIn(f"]({local}) | [远程版本]({remote})", rules)
                    topic = self.repo / "rules/style-web-engineering.mdc"
                    self.assertIn(f"]({quote(str(topic))}#security)", rules)

    def test_retire_lint_links_only_after_valid_config_and_only_for_repository_targets(self):
        for client in ("cursor", "codex", "claude", "deepseek"):
            with self.subTest(client=client):
                directory = self.directory / (".dsh" if client == "deepseek" else f".{client}")
                hook_dir = directory / "hooks"
                hook_dir.mkdir(parents=True)
                link = hook_dir / f"{client}-lint.py"
                link.symlink_to(self.repo / "hooks" / client / "lint.py")
                settings = directory / ("settings.json" if client == "claude" else "hooks.json")
                if client == "cursor":
                    legacy = hook_dir / "rule-lint.py"
                    legacy.symlink_to(self.repo / "hooks/rule-lint.py")
                    event, groups = "stop", [{"command": "./hooks/cursor-lint.py"}]
                else:
                    command = shlex.join([str(link)] if client == "codex" else ["python3", str(link)])
                    event, groups = "Stop", [{"hooks": [{"type": "command", "command": command}]}]
                settings.write_text(json.dumps({"hooks": {event: "invalid"}}))
                self.assertNotEqual(self.install(client, check=False).returncode, 0)
                self.assertTrue(link.is_symlink())

                settings.write_text(json.dumps({"hooks": {event: groups}}))
                self.install(client)
                installed = settings.read_bytes()
                self.assertNotIn(event, json.loads(installed)["hooks"])
                self.assertFalse(os.path.lexists(link))
                if client == "cursor":
                    self.assertFalse(os.path.lexists(legacy))
                    legacy.symlink_to(self.directory / "personal/rule-lint.py")
                link.write_text("personal")
                self.install(client)
                self.assertEqual(settings.read_bytes(), installed)
                self.assertEqual(link.read_text(), "personal")
                if client == "cursor":
                    self.assertEqual(legacy.readlink(), self.directory / "personal/rule-lint.py")

    def test_cursor_upgrade_removes_only_retired_repository_links(self):
        rules = self.directory / ".cursor/rules"
        rules.mkdir(parents=True)
        retired = ("style-go-test.mdc", "style-go-io.mdc", "style-vue-lib.mdc", "style-vue-admin.mdc",
                   "style-web-security.mdc")
        for name in retired:
            (rules / name).symlink_to(self.repo / "rules" / name)
        personal = rules / "style-web-quality.mdc"
        personal.write_text("My rule")
        (rules / "other.mdc").symlink_to(self.directory / "other.mdc")

        self.install("cursor")
        for name in retired:
            self.assertFalse(os.path.lexists(rules / name))
        self.assertEqual(personal.read_text(), "My rule")
        self.assertTrue((rules / "other.mdc").is_symlink())

    def test_cursor_and_codex_format_on_edit_without_session_state(self):
        source = mock_prettier(self.directory)
        state = self.directory / "zhuud-rule-hooks"

        for client in ("cursor", "codex"):
            directory = self.directory / f".{client}"
            self.install(client)
            hooks = json.loads((directory / "hooks.json").read_text())["hooks"]
            self.assertFalse(os.path.lexists(directory / "hooks" / f"{client}-lint.py"))
            if client == "cursor":
                self.assertEqual(set(hooks), {"afterFileEdit"})
                payload = {"conversation_id": "example", "file_path": source.name,
                           "workspace_roots": [str(self.directory)]}
                command = hooks["afterFileEdit"][0]["command"]
            else:
                self.assertEqual(set(hooks), {"PostToolUse"})
                payload = {"session_id": "example", "tool_input": {"file_path": source.name},
                           "cwd": str(self.directory)}
                command = hooks["PostToolUse"][0]["hooks"][0]["command"]
            subprocess.run(shlex.split(command), input=json.dumps(payload), env=self.env,
                           cwd=directory, text=True, check=True, capture_output=True)
            self.assertFalse(state.exists())
        self.assertEqual(source.read_text().splitlines(), ["formatted", "formatted"])


class ClaudeInstallTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.config = self.directory / "Claude 配置"
        self.repo = installer_repo(self.directory)
        self.config.mkdir()
        self.env = dict(os.environ, HOME=str(self.directory), CLAUDE_CONFIG_DIR=str(self.config),
                        TMPDIR=str(self.directory))
        self.settings = self.config / "settings.json"

    def install(self, check=True):
        return subprocess.run([self.repo / "scripts/install.sh", "claude"], env=self.env,
                              capture_output=True, text=True, check=check)

    def test_rules_skills_and_existing_settings_survive_reinstall(self):
        custom = {"type": "command", "command": "echo user"}
        group = {"matcher": "Write", "hooks": [custom]}
        self.settings.write_text(json.dumps({"language": "chinese", "hooks": {"PostToolUse": [group]}}))
        self.install()
        first = self.settings.read_bytes()
        self.install()
        self.assertEqual(self.settings.read_bytes(), first)
        config = json.loads(first)
        self.assertEqual(config["language"], "chinese")
        self.assertEqual(config["hooks"]["PostToolUse"][0], group)
        self.assertEqual(len(config["hooks"]["PostToolUse"]), 2)
        self.assertNotIn("Stop", config["hooks"])
        rules = self.config / "rules"
        index = (rules / "general.md").read_text()
        self.assertNotIn("paths:", index)
        self.assertIn("Follow the user's language preference", index)
        self.assertNotIn("始终用中文沟通", index)
        topic = self.repo / "rules/en/style-web-engineering.mdc"
        self.assertIn(f"]({quote(str(topic))})", index)
        self.assertIn(f"]({quote(str(topic))}#security)", index)
        self.assertIn('<a id="security"></a>', topic.read_text())
        self.assertFalse((rules / topic.with_suffix(".md").name).exists())
        business = self.repo / "rules/en/style-go-business.mdc"
        self.assertIn(f"]({quote(str(business))})", index)
        go_business = (rules / "style-go-business.md").read_text()
        self.assertTrue(go_business.startswith('---\npaths:\n  - "**/*.go"\n---\n'))
        css = (rules / "style-css.md").read_text()
        self.assertTrue(css.startswith(
            '---\npaths:\n  - "**/*.css"\n  - "**/*.scss"\n  - "**/*.sass"\n'
            '  - "**/*.less"\n  - "**/*.vue"\n---\n'
        ))
        source_index = (ROOT / "rules/en/general.mdc").read_text()
        for source in (ROOT / "skills").glob("*/SKILL.md"):
            shared = self.directory / ".agents/skills" / source.parent.name
            self.assertEqual((shared / source.name).read_bytes(), source.read_bytes())
            declared = f"../../skills/{source.parent.name}/{source.name}" in LINK.findall(source_index)
            self.assertEqual(quote(str(shared / source.name)) in index, declared)
        self.assertFalse((self.config / "skills").exists())

    def test_upgrade_replaces_legacy_check_and_lint_with_format_only(self):
        old_support = self.config / "hooks/zhuud-rule"
        old_support.mkdir(parents=True)
        (old_support / "lib.py").symlink_to(self.repo / "hooks/lib.py")
        (old_support / "zhuud-rule-golangci.yml").write_bytes((ROOT / "lint/golangci.yml").read_bytes())
        hook_dir = self.config / "zhuud-rule/hooks/claude"
        legacy = {"type": "command", "command": shlex.join(["python3", str(hook_dir / "check.py")])}
        custom = {"type": "command", "command": "python3 /my-hooks/claude/check.py"}
        self.settings.write_text(json.dumps({"hooks": {
            "PostToolUse": [{"matcher": "Edit|Write", "hooks": [
                legacy, {"type": "command", "command": shlex.join(["python3", str(hook_dir / "format.py")])},
                custom]}],
            "Stop": [{"hooks": [legacy]}, {"matcher": "custom", "hooks": [custom,
                {"type": "command", "command": shlex.join(["python3", str(hook_dir / "lint.py")])}]}],
        }}))
        self.install()
        self.assertFalse(old_support.exists())
        self.assertEqual((self.config / "hooks/lib.py").read_bytes(), (ROOT / "hooks/lib.py").read_bytes())
        hooks = json.loads(self.settings.read_text())["hooks"]
        self.assertEqual(hooks["PostToolUse"][0], {"matcher": "Edit|Write", "hooks": [custom]})
        self.assertEqual(len(hooks["PostToolUse"]), 2)
        self.assertEqual(hooks["Stop"], [{"matcher": "custom", "hooks": [custom]}])
        command, = hooks["PostToolUse"][-1]["hooks"]
        self.assertEqual(shlex.split(command["command"]), ["python3", str(self.config / "hooks/claude-format.py")])

    def test_upgrade_replaces_chinese_rules_and_retains_personal_files(self):
        rules = self.config / "rules/zhuud-rule"
        rules.mkdir(parents=True)
        old = "<!-- 由 zhuud/rule 生成 -->\n\n始终用中文沟通。\n"
        (rules / "general.md").write_text(old)
        (rules / "retired.md").write_text(old)
        (rules.parent / "style-web-security.md").write_text(old)
        (rules / "personal.md").write_text("My personal rule\n")
        (rules.parent / "general.md").write_text("Personal entry\n")
        old_hooks = self.config / "zhuud-rule"
        old_hooks.mkdir()
        for name in ("hooks", "lint"):
            (old_hooks / name).symlink_to(self.repo / name)
        old_skills = self.config / "skills"
        old_skills.mkdir()
        (old_skills / "guide-concept").symlink_to(self.directory / ".agents/skills/guide-concept")
        (old_skills / "personal").mkdir()
        (old_skills / "personal/rule.md").write_text("Personal skill\n")
        self.install()
        self.assertEqual((rules.parent / "general.md").read_text(), "Personal entry\n")
        self.assertIn("Follow the user's language preference", (rules.parent / "zhuud-rule-general.md").read_text())
        self.assertFalse((rules / "general.md").exists())
        self.assertFalse((rules / "retired.md").exists())
        self.assertFalse((rules.parent / "style-web-security.md").exists())
        self.assertEqual((rules / "personal.md").read_text(), "My personal rule\n")
        self.assertFalse(old_hooks.exists())
        self.assertFalse((old_skills / "guide-concept").exists())
        self.assertEqual((old_skills / "personal/rule.md").read_text(), "Personal skill\n")

    def test_shared_skill_directory_is_the_only_skill_destination(self):
        shared = self.directory / ".agents/skills"
        shared.mkdir(parents=True)
        self.install()
        self.assertEqual((shared / "guide-concept").resolve(), ROOT / "skills/guide-concept")
        self.assertFalse((self.config / "skills").exists())

    def test_custom_config_can_share_the_agents_directory(self):
        agents = self.directory / ".agents"
        self.env["CLAUDE_CONFIG_DIR"] = str(agents)
        self.install()
        self.install()
        for source in (ROOT / "skills").glob("*/SKILL.md"):
            installed = agents / "skills" / source.parent.name / source.name
            self.assertEqual(installed.read_bytes(), source.read_bytes())

    def test_invalid_settings_remain_recoverable(self):
        self.settings.write_text("{")
        self.assertNotEqual(self.install(check=False).returncode, 0)
        self.assertEqual(self.settings.read_text(), "{")

    def test_copied_hooks_only_format_on_edit(self):
        self.install()
        # 模拟不支持软链时安装的平铺副本，通过 settings.json 中的真实入口运行。
        hook_dir = self.config / "hooks"
        for hook in hook_dir.glob("*.py"):
            if hook.is_symlink():
                content = hook.read_bytes()
                hook.unlink()
                hook.write_bytes(content)
        hooks = json.loads(self.settings.read_text())["hooks"]
        self.assertEqual(set(hooks), {"PostToolUse"})
        self.assertFalse(os.path.lexists(hook_dir / "claude-lint.py"))
        source = mock_prettier(self.directory)
        result = run_grouped_edit(self.directory, self.env, hooks, tool_input={"file_path": str(source)})
        self.assertEqual(result, {})
        self.assertEqual(source.read_text().strip(), "formatted")
        self.assertFalse((self.directory / "zhuud-rule-hooks").exists())
        self.assertFalse(any(path.is_dir() for path in hook_dir.iterdir()))


class DeepSeekInstallTest(unittest.TestCase):
    """DeepSeek Harness：规则写共享 AGENTS.md，Hook 走桥接插件，MCP 写桌面 profile 的服务行。"""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="rule tests ")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.env = dict(os.environ, HOME=str(self.directory), TMPDIR=str(self.directory))
        self.hooks = self.directory / ".dsh/hooks.json"
        self.profile = self.directory / ".dsh/profiles/desktop/cordis.patch.yml"
        self.repo = installer_repo(self.directory)
        (self.repo / "mcps").mkdir()
        (self.repo / "mcps/mcp.json").write_text(json.dumps({"mcpServers": {
            "stdio": {"command": "example", "args": ["a b"], "env": {"TAG": "fixture"}, "timeout": 60},
            "web": {"url": "https://example.invalid", "headers": {"X-Test": "fixture"}},
            "off": {"command": "example", "disabled": True},
        }}))

    def install(self, check=True):
        return subprocess.run([self.repo / "scripts/install.sh", "deepseek"], env=self.env,
                              capture_output=True, text=True, check=check)

    def row(self, text, row_id):
        lines = text.splitlines()
        start = next(index for index, line in enumerate(lines) if line.strip() == f"- id: {row_id}")
        end = next((index for index in range(start + 1, len(lines)) if lines[index].startswith("    - ")),
                   len(lines))
        return "\n".join(lines[start:end])

    def test_rules_skills_hooks_and_profile_survive_reinstall(self):
        self.profile.parent.mkdir(parents=True)
        self.profile.write_text("""- id: ui-chat
  name: "@deepseek-ai/dsh-client-ui-chat"
  config:
    transcriptView: detailed
- insert:
    - id: mcp-server-stdio
      name: "@deepseek-ai/dsh-mcp-manager/server"
      config:
        serverName: stdio
        transport: stdio
        command: npx
        args:
          - -y
        env: {}
    - id: mcp-server-personal
      name: "@deepseek-ai/dsh-mcp-manager/server"
      config:
        serverName: personal
        transport: stdio
        command: keep
        args: []
        env: {}
    - id: hooks-bridge
      name: '@deepseek-ai/dsh-hooks-claude-code'
      config:
        configPath: ./old.json
""")
        self.hooks.parent.mkdir(parents=True, exist_ok=True)
        custom = {"type": "command", "command": "echo user"}
        group = {"matcher": "Write", "hooks": [custom]}
        self.hooks.write_text(json.dumps({"custom": "keep", "hooks": {"PostToolUse": [group]}}))
        agents = self.directory / ".agents/AGENTS.md"
        agents.parent.mkdir()
        agents.write_text("# My rules\n")

        self.install()
        first = (self.profile.read_bytes(), self.hooks.read_bytes(), agents.read_bytes())
        self.install()
        self.assertEqual((self.profile.read_bytes(), self.hooks.read_bytes(), agents.read_bytes()), first)

        config = json.loads(self.hooks.read_text())
        self.assertEqual(config["custom"], "keep")
        self.assertEqual(config["hooks"]["PostToolUse"][0], group)
        hook_dir = self.directory / ".dsh/hooks"
        edited, = config["hooks"]["PostToolUse"][1]["hooks"]
        self.assertEqual(config["hooks"]["PostToolUse"][1]["matcher"],
                         "str_replace_editor|write|edit|apply_patch|bash")
        self.assertEqual(edited["timeout"], 30)
        self.assertEqual(shlex.split(edited["command"])[1], str(hook_dir / "deepseek-format.py"))
        self.assertTrue(Path(shlex.split(edited["command"])[0]).is_file())
        self.assertNotIn("Stop", config["hooks"])
        self.assertEqual((hook_dir / "lib.py").read_bytes(), (ROOT / "hooks/lib.py").read_bytes())
        for source in (ROOT / "skills").glob("*/SKILL.md"):
            shared = self.directory / ".agents/skills" / source.parent.name
            self.assertEqual((shared / source.name).read_bytes(), source.read_bytes())

        rules = agents.read_text()
        self.assertTrue(rules.startswith("# My rules\n"))
        self.assertIn("始终用中文沟通", rules)
        self.assertEqual(rules.count("<!-- zhuud/rule:begin -->"), 1)
        business = self.repo / "rules/style-go-business.mdc"
        self.assertIn(f"]({quote(str(business))})", rules)

        profile = self.profile.read_text()
        self.assertIn("transcriptView: detailed", profile)
        self.assertIn("command: keep", self.row(profile, "mcp-server-personal"))
        self.assertNotIn("npx", self.row(profile, "mcp-server-stdio"))
        bridge = self.row(profile, "hooks-bridge")
        self.assertIn("name: '@deepseek-ai/dsh-hooks-claude-code'", bridge)
        self.assertIn(f"configPath: {json.dumps(str(self.hooks.resolve()))}", bridge)

    def test_upgrade_matches_only_direct_python_invocations_of_managed_scripts(self):
        self.hooks.parent.mkdir(parents=True)
        hook_dir = self.hooks.parent / "hooks"
        old_python = "/old Python/bin/python3.11"

        def command(*args):
            return {"type": "command", "command": shlex.join([str(arg) for arg in args])}

        lint = hook_dir / "deepseek-lint.py"
        foreign = [command(old_python, self.directory / "my-hooks/deepseek-lint.py"),
                   command(old_python, lint, "--custom"), command("/usr/bin/other", lint),
                   {"type": "command", "command": "echo '"}]
        other = {"hooks": [command("echo", "keep")]}
        self.hooks.write_text(json.dumps({"hooks": {
            "PostToolUse": [{"hooks": [command(old_python, hook_dir / "deepseek-format.py")]}],
            "Stop": [{"matcher": "custom", "hooks": [command(old_python, lint), *foreign]},
                     {"hooks": [command("python3", lint)]}, other],
        }}))
        self.install()
        first = self.hooks.read_bytes()
        self.install()
        self.assertEqual(self.hooks.read_bytes(), first)
        hooks = json.loads(first)["hooks"]
        self.assertEqual(hooks["Stop"], [{"matcher": "custom", "hooks": foreign}, other])
        self.assertEqual(len(hooks["PostToolUse"]), 1)

    def test_bridge_patch_preserves_settings_and_neighbor_rows(self):
        self.profile.parent.mkdir(parents=True)
        before = ("# custom\n- insert:\n"
                  "    - name: '@deepseek-ai/dsh-hooks-claude-code'\n"
                  "      id: personal-hook\n      disabled: true\n      config:\n"
                  "        configPath: ./old.json  # location\n        defaultTimeoutMs: 2300\n"
                  "    # next plugin\n    - id: keep\n      name: mine\n"
                  "- insert:\n  - id: mcp-server-stdio\n"
                  "    name: '@deepseek-ai/dsh-mcp-manager/server'\n"
                  "    config:\n      serverName: stdio\n      command: old\n"
                  "  # another plugin\n  - name: other\n    id: foreign\n")
        self.profile.write_text(before)
        self.install()
        after = self.profile.read_text()
        self.assertIn(before.split("- insert:\n  - id:")[0].replace(
            "./old.json", json.dumps(str(self.hooks.resolve()))), after)
        self.assertIn("  # another plugin\n  - name: other\n    id: foreign", after)
        self.assertNotIn("command: old", after)
        self.assertEqual(after.count("dsh-hooks-claude-code"), 1)
        self.install()
        self.assertEqual(self.profile.read_text(), after)

    def test_bad_or_ambiguous_profile_is_not_overwritten(self):
        self.profile.parent.mkdir(parents=True)
        row = ("    - id: mcp-server-stdio\n"
               "      name: '@deepseek-ai/dsh-mcp-manager/server'\n"
               "      config:\n        serverName: stdio\n")
        for body in ("- insert: [broken", "this is not a patch", "- insert:\n" + row * 2,
                     "- insert:\n" + row + "   - id: bad-indent\n     name: other\n",
                     "- insert:\n    - id: broken\n",
                     '- id: bad\n  name: "unfinished\n', "- id: bad\n  config: [broken\n",
                     "- insert:\n" + row.replace("serverName: stdio", "serverName: other"),
                     "- insert:\n    - id: zhuud-rule-hooks\n      name: unrelated"):
            with self.subTest(body=body):
                original = "# secret-marker\n" + body
                self.profile.write_text(original)
                result = self.install(check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("secret-marker", result.stderr)
                self.assertEqual(self.profile.read_text(), original)
                self.assertFalse(self.hooks.exists())
                self.assertFalse((self.directory / ".agents").exists())

    def test_empty_profile_and_missing_mcp_only_configure_hook(self):
        (self.repo / "mcps/mcp.json").unlink()
        self.profile.parent.mkdir(parents=True)
        self.profile.write_text("# desktop\n[]\n")
        self.assertIn("mcp 未安装", self.install().stdout.splitlines())
        first = self.profile.read_text()
        self.assertTrue(first.startswith("# desktop\n- insert:\n"))
        self.assertIn("zhuud-rule-hooks", first)
        self.assertNotIn("mcp-server-", first)
        self.install()
        self.assertEqual(self.profile.read_text(), first)

    def test_invalid_rule_block_does_not_touch_profile(self):
        agents = self.directory / ".agents/AGENTS.md"
        agents.parent.mkdir()
        agents.write_text("<!-- zhuud/rule:begin -->\n")
        result = self.install(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("标记不完整", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(self.profile.exists())
        self.assertFalse(self.hooks.exists())

    def test_invalid_mcp_values_do_not_leak_or_overwrite(self):
        self.profile.parent.mkdir(parents=True)
        self.profile.write_text("[]\n")
        for timeout in (True, 0, 0.0001, 3_000_000, float("inf")):
            with self.subTest(timeout=timeout):
                config = {"mcpServers": {"bad": {"command": "secret-marker", "timeout": timeout}}}
                (self.repo / "mcps/mcp.json").write_text(json.dumps(config))
                result = self.install(check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("secret-marker", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertEqual(self.profile.read_text(), "[]\n")

    def test_hook_notice_checks_declared_protocol_without_installing_packages(self):
        scope = self.profile.parent / "node_modules/@deepseek-ai"
        bridge = scope / "dsh-hooks-claude-code/package.json"
        protocol = scope / "dsh-hook-protocol/package.json"
        self.assertIn("未检测到 @deepseek-ai/dsh-hooks-claude-code", self.install().stdout)
        bridge.parent.mkdir(parents=True)
        peer = "@deepseek-ai/dsh-hook-protocol"
        bridge.write_text(json.dumps({"peerDependencies": {peer: "0.3.0-rc.1"}}))
        self.assertIn(peer + "@0.3.0-rc.1", self.install().stdout)
        self.assertFalse(protocol.exists())
        protocol.parent.mkdir()
        protocol.write_text(json.dumps({"version": "0.2.0"}))
        self.assertIn("版本", self.install().stdout)
        protocol.write_text(json.dumps({"version": "0.3.0-rc.1"}))
        self.assertNotIn("提示：", self.install().stdout)

    def test_profile_rows_are_created_for_every_service(self):
        self.install()
        profile = self.profile.read_text()
        self.assertTrue(profile.startswith("- insert:\n"))
        stdio = self.row(profile, "mcp-server-stdio")
        self.assertIn('name: "@deepseek-ai/dsh-mcp-manager/server"', stdio)
        self.assertIn("serverName: stdio", stdio)
        self.assertIn("transport: stdio", stdio)
        self.assertIn("command: example", stdio)
        self.assertIn('- "a b"', stdio)
        self.assertIn("TAG: fixture", stdio)
        self.assertIn("toolCallTimeoutMs: 60000", stdio)
        self.assertNotIn("disabled", stdio)
        web = self.row(profile, "mcp-server-web")
        self.assertIn("transport: streamable-http", web)
        self.assertIn('url: "https://example.invalid"', web)
        self.assertIn("X-Test: fixture", web)
        self.assertNotIn("command:", web)
        self.assertIn("disabled: true", self.row(profile, "mcp-server-off"))
        self.assertIn(f"configPath: {json.dumps(str(self.hooks.resolve()))}",
                      self.row(profile, "zhuud-rule-hooks"))
        self.assertEqual(self.profile.stat().st_mode & 0o777, 0o600)

    def test_invalid_hooks_config_fails_before_replacing_files(self):
        self.hooks.parent.mkdir(parents=True)
        self.hooks.write_text("{")
        self.assertNotEqual(self.install(check=False).returncode, 0)
        self.assertEqual(self.hooks.read_text(), "{")
        self.assertFalse(self.profile.exists())
        self.assertFalse((self.directory / ".agents").exists())

    def test_apply_patch_only_formats_on_edit(self):
        self.install()
        hooks = json.loads(self.hooks.read_text())["hooks"]
        self.assertEqual(set(hooks), {"PostToolUse"})
        self.assertFalse(os.path.lexists(self.hooks.parent / "hooks/deepseek-lint.py"))
        source = mock_prettier(self.directory)
        patch = f"*** Begin Patch\n*** Update File: {source}\n@@\n-old\n+new\n*** End Patch"
        result = run_grouped_edit(self.directory, self.env, hooks, tool_name="apply_patch", tool_input={"input": patch})
        self.assertEqual(result, {})
        self.assertEqual(source.read_text().strip(), "formatted")
        self.assertFalse((self.directory / "zhuud-rule-hooks").exists())


if __name__ == "__main__":
    unittest.main()
