"""共享配置、退出码、失败类型与远端地址解析。"""
import os
import re
import shutil
from pathlib import Path

DEFAULT_HOST = "gitlab.sy.soyoung.com"
TOOL_FALLBACKS = ("/opt/homebrew/bin", "/usr/local/bin")
EXIT_CODES = {"FAIL": 1, "AUTH": 2, "AMBIGUOUS": 3, "NOT_FOUND": 4,
              "REFUSED": 5, "REJECTED": 6, "VERSION_MISMATCH": 7, "READBACK_MISMATCH": 8}
FULL_SHA = re.compile(r"^[0-9a-f]{40}$")


class Failure(Exception):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


def host():
    return os.environ.get("GITLAB_HOST", "").strip() or DEFAULT_HOST


def workspace_root():
    raw = os.environ.get("GITLAB_WORKSPACE_ROOT", "").strip() or "~/Code"
    return Path(raw).expanduser().resolve()


def timeout(name, default):
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


def find_tool(name):
    found = shutil.which(name)
    if found:
        return found
    for folder in TOOL_FALLBACKS:
        candidate = Path(folder) / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def parse_remote(url):
    """返回 (host, path)，path 不含 .git。支持 git@h:p.git、ssh://git@h/p.git、https://h/p.git。"""
    text = url.strip()
    m = re.match(r"^(?:https?|ssh|git)://(?:[^@/]+@)?([^/:]+)(?::\d+)?/(.+?)(?:\.git)?/?$", text)
    if m:
        return m.group(1), m.group(2)
    m = re.match(r"^(?:[^@/]+@)?([^:/]+):(.+?)(?:\.git)?/?$", text)
    if m:
        return m.group(1), m.group(2)
    raise Failure("FAIL", f"无法解析远端地址 {text}")


def full_sha(text, label):
    text = (text or "").strip().lower()
    if not FULL_SHA.match(text):
        raise Failure("FAIL", f"{label} 必须是 40 位十六进制完整 SHA：{text[:48]!r}")
    return text


def clean_ref(text):
    text = (text or "").strip().strip("/")
    if not text or any(ch.isspace() for ch in text):
        raise Failure("FAIL", f"参数不能为空或含空白：{text!r}")
    return text
