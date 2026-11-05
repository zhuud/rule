"""rule-format 与 rule-lint 共用的工具函数。"""

import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

RULE_ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = Path(tempfile.gettempdir()) / "rule-hooks"
EXTRA_PATHS = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/local/go/bin", str(Path.home() / "go" / "bin")]
GOLANGCI_CONFIGS = [".golangci.yml", ".golangci.yaml", ".golangci.toml", ".golangci.json"]


def _search_path():
    paths = os.environ.get("PATH", "").split(os.pathsep) + EXTRA_PATHS
    gopath = os.environ.get("GOPATH")
    if gopath:
        paths.append(str(Path(gopath) / "bin"))
    go = shutil.which("go", path=os.pathsep.join(paths))
    if go:
        result = subprocess.run([go, "env", "GOPATH"], capture_output=True, text=True)
        paths.append(str(Path(result.stdout.strip()) / "bin"))
    return os.pathsep.join(paths)


SEARCH_PATH = _search_path()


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


def _state_file(payload):
    key = str(payload.get("conversation_id") or "default")
    return STATE_DIR / (hashlib.sha1(key.encode()).hexdigest() + ".txt")


def record_file(payload):
    raw = payload.get("file_path") or payload.get("path")
    if not raw:
        return None
    path = Path(raw)
    if not path.is_absolute():
        roots = payload.get("workspace_roots") or [os.getcwd()]
        path = Path(roots[0]) / path
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with _state_file(payload).open("a") as state:
        state.write(f"{path}\n")
    return path


def recorded_files(payload):
    state = _state_file(payload)
    if not state.exists():
        return []
    return sorted({Path(line) for line in state.read_text().splitlines() if line})


def clear_files(payload):
    _state_file(payload).unlink(missing_ok=True)
