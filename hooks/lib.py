"""Cursor、Codex 与 Claude Code hook 共用的格式化和 lint。"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections import defaultdict
from pathlib import Path

RULE_ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = Path(tempfile.gettempdir()) / "zhuud-rule-hooks"
EXTRA_PATHS = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/local/go/bin", str(Path.home() / "go" / "bin")]
GOLANGCI_CONFIGS = [".golangci.yml", ".golangci.yaml", ".golangci.toml", ".golangci.json"]
SOURCE_SUFFIXES = {".go", ".js", ".jsx", ".ts", ".tsx", ".vue", ".css", ".scss", ".less"}
JS_SUFFIXES = {".js", ".jsx", ".ts", ".tsx", ".vue"}
MAX_LINES = 60
LOOP_LIMIT = 3

_search_paths = os.environ.get("PATH", "").split(os.pathsep) + EXTRA_PATHS
_gopath = os.environ.get("GOPATH")
if _gopath:
    _search_paths.append(str(Path(_gopath) / "bin"))
_go = shutil.which("go", path=os.pathsep.join(_search_paths))
if _go:
    _result = subprocess.run([_go, "env", "GOPATH"], capture_output=True, text=True)
    _search_paths.append(str(Path(_result.stdout.strip()) / "bin"))
SEARCH_PATH = os.pathsep.join(_search_paths)


def tool(name):
    return shutil.which(name, path=SEARCH_PATH)


def run(command, cwd=None, timeout=30):
    env = dict(os.environ, PATH=SEARCH_PATH)
    try:
        return subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return subprocess.CompletedProcess(command, 1, "", "")


def find_up(start, marker):
    for directory in [start, *start.parents]:
        if (directory / marker).exists():
            return directory
    return None


def golangci_config(module):
    for directory in [module, *module.parents]:
        for name in GOLANGCI_CONFIGS:
            if (directory / name).exists():
                return directory / name
    return RULE_ROOT / "lint" / "golangci.yml"


def session_key(payload):
    if payload.get("conversation_id"):
        return "cursor:" + str(payload["conversation_id"])
    if payload.get("session_id"):
        return "codex:" + str(payload["session_id"])
    return "default"


def _state_file(payload):
    digest = hashlib.sha1(session_key(payload).encode()).hexdigest()
    return STATE_DIR / f"{digest}.txt"


def _resolve(raw, payload):
    path = Path(str(raw).strip().strip("'\""))
    if not path.is_absolute():
        roots = payload.get("workspace_roots") or [payload.get("cwd") or os.getcwd()]
        path = Path(roots[0]) / path
    return path


def record_paths(payload, paths):
    if not paths:
        return []
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    recorded = []
    with _state_file(payload).open("a") as state:
        for path in paths:
            resolved = path if isinstance(path, Path) else _resolve(path, payload)
            state.write(f"{resolved}\n")
            recorded.append(resolved)
    return recorded


def record_file(payload):
    raw = payload.get("file_path") or payload.get("path")
    if not raw:
        return None
    return record_paths(payload, [raw])[0]


def recorded_files(payload):
    state = _state_file(payload)
    if not state.exists():
        return []
    return sorted({Path(line) for line in state.read_text().splitlines() if line})


def loop_count(payload):
    file = _state_file(payload).with_suffix(".loops")
    if not file.exists():
        return 0
    try:
        return int(file.read_text().strip())
    except ValueError:
        return 0


def set_loop_count(payload, count):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    _state_file(payload).with_suffix(".loops").write_text(str(count))


def clear_files(payload):
    _state_file(payload).unlink(missing_ok=True)
    _state_file(payload).with_suffix(".loops").unlink(missing_ok=True)


def edited_paths(payload):
    """从补丁、file_path 和 shell 重定向里取出本次改过的源码文件。"""
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    raws = []
    for key in ("file_path", "filePath", "path"):
        if isinstance(tool_input.get(key), str):
            raws.append(tool_input[key])
    command = tool_input.get("command")
    if isinstance(command, str):
        raws += re.findall(r"^\*\*\* (?:Update|Add) File:\s*(.+?)\s*$", command, re.M)
        raws += re.findall(r">>?\s*([^\s;&|]+)", command)
    paths = []
    for raw in raws:
        path = _resolve(raw, payload)
        if path.suffix in SOURCE_SUFFIXES and path not in paths:
            paths.append(path)
    return paths


def format_file(path):
    if path.suffix == ".go":
        module = find_up(path.parent, "go.mod")
        golangci = tool("golangci-lint")
        if module and golangci:
            run([golangci, "fmt", "-c", str(golangci_config(module)), str(path)], cwd=module)
        elif tool("gofmt"):
            run([tool("gofmt"), "-s", "-w", str(path)])
        return
    if path.suffix not in SOURCE_SUFFIXES:
        return
    package = find_up(path.parent, "package.json")
    if not package:
        return
    prettier = package / "node_modules" / ".bin" / "prettier"
    if prettier.exists():
        run([str(prettier), "--write", "--log-level", "silent", str(path)], cwd=package)
    eslint = package / "node_modules" / ".bin" / "eslint"
    if eslint.exists() and path.suffix in JS_SUFFIXES:
        run([str(eslint), "--fix", "--no-warn-ignored", str(path)], cwd=package, timeout=25)


def lint_problems(files):
    return lint_go([path for path in files if path.suffix == ".go"]) + lint_js(
        [path for path in files if path.suffix in JS_SUFFIXES]
    )


def lint_message(problems):
    shown = problems[:MAX_LINES]
    if len(problems) > MAX_LINES:
        shown.append(f"……另有 {len(problems) - MAX_LINES} 条")
    return ("lint 在本次改动的文件中发现以下问题，请逐条修复后再结束；"
            "确属误报时就近加带原因的 nolint / eslint-disable 注释：\n" + "\n".join(shown))


def lint_go(files):
    golangci = tool("golangci-lint")
    if not golangci:
        return []
    by_module = defaultdict(set)
    for path in files:
        module = find_up(path.parent, "go.mod")
        if module:
            by_module[module].add(path)
    problems = []
    for module, paths in by_module.items():
        packages = sorted({"./" + str(path.parent.relative_to(module)) for path in paths})
        command = [golangci, "run", "-c", str(golangci_config(module)), "--path-mode=abs",
                   "--output.text.print-issued-lines=false", "--show-stats=false"]
        if run(["git", "rev-parse", "--verify", "HEAD"], cwd=module).returncode == 0:
            command.append("--new-from-rev=HEAD")
        result = run(command + packages, cwd=module, timeout=90)
        edited = {str(path) for path in paths}
        for line in result.stdout.splitlines():
            if line.split(":", 1)[0] in edited:
                problems.append(line)
    return problems


def lint_js(files):
    by_package = defaultdict(set)
    for path in files:
        package = find_up(path.parent, "package.json")
        if package:
            by_package[package].add(path)
    problems = []
    for package, paths in by_package.items():
        problems += eslint_problems(package, paths)
        problems += typecheck_problems(package, paths)
    return problems


def eslint_problems(package, paths):
    eslint = package / "node_modules" / ".bin" / "eslint"
    if not eslint.exists():
        return []
    result = run([str(eslint), "--no-warn-ignored", "--format", "json", *map(str, sorted(paths))],
                 cwd=package, timeout=60)
    try:
        reports = json.loads(result.stdout or "[]")
    except ValueError:
        return []
    problems = []
    for report in reports:
        for message in report.get("messages", []):
            if message.get("severity", 0) >= 2:
                problems.append(f"{report['filePath']}:{message.get('line', 0)}:{message.get('column', 0)}: "
                                f"{message.get('message', '')} ({message.get('ruleId')})")
    return problems


def typecheck_problems(package, paths):
    if not any(path.suffix in {".ts", ".tsx", ".vue"} for path in paths) or not (package / "tsconfig.json").exists():
        return []
    bin_dir = package / "node_modules" / ".bin"
    checker = next((bin_dir / name for name in ("vue-tsc", "tsc") if (bin_dir / name).exists()), None)
    if not checker:
        return []
    uses_references = '"references"' in (package / "tsconfig.json").read_text()
    mode = ["-b"] if uses_references else ["--noEmit"]
    result = run([str(checker), *mode, "--pretty", "false"], cwd=package, timeout=80)
    edited = {str(path.relative_to(package)) for path in paths}
    problems = []
    for line in result.stdout.splitlines():
        file_part = line.split("(", 1)[0]
        if file_part in edited and ": error TS" in line:
            problems.append(str(package / line))
    return problems
