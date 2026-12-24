"""Cursor、Codex、Claude Code 与 DeepSeek Harness hook 共用的格式化逻辑。"""

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

RULE_ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = Path(tempfile.gettempdir()) / "zhuud-rule-hooks"
EXTRA_PATHS = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/local/go/bin", str(Path.home() / "go" / "bin")]
GOLANGCI_CONFIGS = [".golangci.yml", ".golangci.yaml", ".golangci.toml", ".golangci.json"]
SOURCE_SUFFIXES = {
    ".ts", ".tsx", ".mts", ".cts", ".vue", ".js", ".jsx", ".mjs", ".cjs",
    ".go", ".css", ".scss", ".sass", ".less",
}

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


def resolve_path(raw, payload):
    path = Path(str(raw).strip().strip("'\""))
    if not path.is_absolute():
        roots = payload.get("workspace_roots") or [payload.get("cwd") or os.getcwd()]
        path = Path(roots[0]) / path
    return path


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
    for path in edited_paths(payload):
        if path.is_file():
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
