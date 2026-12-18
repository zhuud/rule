"""Cursor、Codex、Claude Code 与 DeepSeek Harness hook 共用的格式化和 lint。"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections import defaultdict
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

RULE_ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = Path(tempfile.gettempdir()) / "zhuud-rule-hooks"
EXTRA_PATHS = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/local/go/bin", str(Path.home() / "go" / "bin")]
GOLANGCI_CONFIGS = [".golangci.yml", ".golangci.yaml", ".golangci.toml", ".golangci.json"]
TS_SUFFIXES = {".ts", ".tsx", ".mts", ".cts", ".vue"}
JS_SUFFIXES = TS_SUFFIXES | {".js", ".jsx", ".mjs", ".cjs"}
SOURCE_SUFFIXES = JS_SUFFIXES | {".go", ".css", ".scss", ".sass", ".less"}
MAX_LINES = 60
LOOP_LIMIT = 3

_search_paths = os.environ.get("PATH", "").split(os.pathsep) + EXTRA_PATHS
_gopath = os.environ.get("GOPATH")
if _gopath:
    _search_paths.extend(str(Path(part) / "bin") for part in _gopath.split(os.pathsep) if part)
SEARCH_PATH = os.pathsep.join(_search_paths)


@lru_cache(maxsize=None)
def tool(name):
    binary = shutil.which(name, path=SEARCH_PATH)
    if binary or name != "golangci-lint":
        return binary
    go = shutil.which("go", path=SEARCH_PATH)
    if go:
        result = run([go, "env", "GOPATH"], timeout=3)
        if result.returncode == 0:
            paths = [str(Path(part) / "bin") for part in result.stdout.strip().split(os.pathsep) if part]
            if paths:
                return shutil.which(name, path=os.pathsep.join(paths))
    return None


def run(command, cwd=None, timeout=30):
    env = dict(os.environ, PATH=SEARCH_PATH)
    process = None
    try:
        process = subprocess.Popen(command, cwd=cwd, env=env, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True,
                                   start_new_session=os.name == "posix")
        stdout, stderr = process.communicate(timeout=timeout)
        return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
    except (OSError, subprocess.TimeoutExpired):
        if process is not None:
            try:
                if os.name == "posix":
                    os.killpg(process.pid, 9)
                else:
                    process.kill()
                stdout, stderr = process.communicate()
                return subprocess.CompletedProcess(command, 1, stdout, stderr)
            except (OSError, ProcessLookupError):
                pass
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
    bundled = Path(__file__).with_name("zhuud-rule-golangci.yml")
    return bundled if bundled.is_file() else RULE_ROOT / "lint" / "golangci.yml"


def session_key(payload):
    if payload.get("conversation_id"):
        return "cursor:" + str(payload["conversation_id"])
    if payload.get("session_id"):
        return payload.get("_hook_client", "codex") + ":" + str(payload["session_id"])
    return "default"


def _state_file(payload):
    digest = hashlib.sha1(session_key(payload).encode()).hexdigest()
    return STATE_DIR / f"{digest}.txt"


def resolve_path(raw, payload):
    path = Path(str(raw).strip().strip("'\""))
    if not path.is_absolute():
        roots = payload.get("workspace_roots") or [payload.get("cwd") or os.getcwd()]
        path = Path(roots[0]) / path
    return path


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


def remove_files(payload, files):
    remaining = set(recorded_files(payload)) - set(files)
    state = _state_file(payload)
    if remaining:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        state.write_text("".join(f"{path}\n" for path in sorted(remaining)))
    else:
        clear_files(payload)


@contextmanager
def project_lock(directory):
    lock = STATE_DIR / (hashlib.sha1(str(directory).encode()).hexdigest() + ".lock")
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    handle = lock.open("w")
    try:
        try:
            import fcntl
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
        except ImportError:
            pass
        yield True
    finally:
        try:
            if "fcntl" in locals():
                fcntl.flock(handle, fcntl.LOCK_UN)
        except OSError:
            pass
        handle.close()
        lock.unlink(missing_ok=True)
        try:
            STATE_DIR.rmdir()
        except OSError:
            pass


def _patch_paths(text):
    text = text.partition("\n*** End Patch")[0]
    headers = r"^\*\*\* (?:Update|Add) File:([^\r\n]+)(?:\r?\n\*\*\* Move to:([^\r\n]+))?"
    return [destination or source for source, destination in re.findall(headers, text, re.M)]


def _shell_outputs(command):
    # 只识别首行简单命令的字面输出路径，不扫描引号、注释或 heredoc 正文。
    head = command.partition("\n")[0]
    if ">" not in head:
        return []
    words = r"""(?:[^'"\\`>$#;&|()[\]]|'[^']*'|"(?:[^"\\]|\\.)*"|\\.)*"""
    target = r"""(?<!<)>>?\s*([\w./+-]+|'[^']+'|"[^"$`\\]+")"""
    suffix = r"""(?:\s*<<-?\s*[\w'"]+|\s+2>&1)?\s*"""
    match = re.fullmatch(words + target + suffix, head)
    return [match.group(1)] if match else []


def edited_paths(payload):
    """从补丁、file_path 和 shell 重定向里取出本次改过的源码文件。"""
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return []
    name = str(payload.get("tool_name") or "").lower()
    command = tool_input.get("command")
    patch = tool_input.get("input")
    if name in ("", "str_replace_editor") and command in ("create", "str_replace", "insert"):
        raws = [tool_input.get("path")]
    elif name in ("write", "edit") or (not name and command is None and patch is None):
        raws = [tool_input.get(key) for key in ("file_path", "filePath", "path")]
    elif name in ("", "apply_patch") and isinstance(patch, str):
        raws = _patch_paths(patch)
    elif name in ("", "apply_patch", "bash") and isinstance(command, str):
        if name == "apply_patch" or re.match(r"\s*(?:apply_patch\s*<<|\*\*\* )", command):
            raws = _patch_paths(command)
        else:
            raws = _shell_outputs(command)
    else:
        return []

    paths = []
    for raw in raws:
        if not isinstance(raw, str) or not raw.strip():
            continue
        path = resolve_path(raw, payload)
        if path.suffix in SOURCE_SUFFIXES and path not in paths:
            paths.append(path)
    return paths


def format_edited_files(payload):
    paths = [path for path in edited_paths(payload) if path.is_file()]
    if paths and payload.get("session_id"):
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        with _state_file(payload).open("a") as state:
            state.writelines(f"{path}\n" for path in paths)
    for path in paths:
        format_file(path)


def format_file(path):
    if path.suffix == ".go":
        module = find_up(path.parent, "go.mod")
        golangci = tool("golangci-lint")
        with project_lock(module or path.parent) as acquired:
            if not acquired:
                return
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
    with project_lock(package) as acquired:
        if not acquired:
            return
        if prettier.exists():
            run([str(prettier), "--write", "--log-level", "silent", str(path)], cwd=package)


def lint_problems(files):
    go_files = [path for path in files if path.suffix == ".go"]
    js_files = [path for path in files if path.suffix in JS_SUFFIXES]
    go_problems = lint_go(go_files)
    js_problems = lint_js(js_files)
    if js_problems is None:
        return None
    return go_problems + js_problems


def lint_message(problems):
    shown = problems[:MAX_LINES]
    if len(problems) > MAX_LINES:
        shown.append(f"……另有 {len(problems) - MAX_LINES} 条")
    return ("lint 在本次改动的文件中发现以下问题，请逐条修复后再结束；"
            "确属误报时就近加带原因的 nolint / eslint-disable 注释：\n" + "\n".join(shown))


def lint_go(files):
    if not files:
        return []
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
        with project_lock(package) as acquired:
            if not acquired:
                return None
            problems += eslint_problems(package, paths)
            if os.environ.get("ZHUUD_RULE_HOOK_TYPECHECK") == "1":
                problems += typecheck_problems(package, paths)
    return problems


def eslint_problems(package, paths):
    eslint = package / "node_modules" / ".bin" / "eslint"
    if not eslint.exists():
        return []
    result = run([str(eslint), "--cache", "--no-warn-ignored", "--format", "json", *map(str, sorted(paths))],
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
    if not any(path.suffix in TS_SUFFIXES for path in paths) or not (package / "tsconfig.json").exists():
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
