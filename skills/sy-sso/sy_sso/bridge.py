"""Infrastructure every business Skill shares: exit codes, locating sy-sso, private state directories, output redaction."""

import importlib
import json
import os
import re
import sys
from pathlib import Path

from .common import Failure
from .store import _open_directory


EXIT_CODES = {"INVALID_INPUT": 2, "AUTH_REQUIRED": 2, "AUTH_TIMEOUT": 3, "CONFIG_ERROR": 2, "DEPENDENCY_MISSING": 2,
              "UNSUPPORTED": 4, "UNSUPPORTED_EVENT": 4, "PERMISSION_DENIED": 1, "CANCELED": 130}
DEFAULT_MESSAGE = "操作失败"
REDACTED = "[redacted]"


def load_sso():
    """Import and return the sy_sso package from SY_SSO_HOME or the sibling directory of the caller."""
    home = os.environ.get("SY_SSO_HOME")
    if home:
        root = Path(home)
    else:
        # The caller's package sits at <skills>/<business>/<pkg>/..., so sy-sso is its sibling.
        caller = sys._getframe(1).f_globals.get("__file__")
        root = Path(caller).resolve().parents[2] / "sy-sso" if caller else Path(__file__).resolve().parents[1]
    if not (root / "sy_sso" / "auth.py").is_file():
        raise Failure("DEPENDENCY_MISSING")
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    try:
        module = importlib.import_module("sy_sso")
        importlib.import_module("sy_sso.auth")
    except Exception:
        raise Failure("DEPENDENCY_MISSING") from None
    return module


def state_dir(name):
    """~/.local/state/<name>, private to the current user, verified level by level like the session store."""
    if not isinstance(name, str) or not name or "/" in name or name in (".", ".."):
        raise Failure("LOCAL_ERROR")
    try:
        fd = _open_directory(Path.home() / ".local/state" / name)
    except Failure:
        raise
    except (OSError, ValueError, TypeError):
        raise Failure("LOCAL_ERROR") from None
    os.close(fd)
    return Path.home() / ".local/state" / name


def encode(value):
    try:
        return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError):
        raise Failure("LOCAL_ERROR") from None


def redact(value, secrets):
    """Replace every non-empty secret inside dict keys, list items and strings with "[redacted]"; the input is untouched."""
    ordered = sorted({s for s in secrets if isinstance(s, str) and s}, key=lambda s: (-len(s), s))
    if not ordered:
        return value
    pattern = re.compile("|".join(re.escape(secret) for secret in ordered))

    def visit(item):
        if isinstance(item, str):
            return pattern.sub(REDACTED, item)
        if isinstance(item, dict):
            return {visit(key): visit(child) for key, child in item.items()}
        if isinstance(item, (list, tuple)):
            return [visit(child) for child in item]
        return item

    return visit(value)


class FailureMapper:
    """Run fn and translate sy_sso Failure into the caller's error class; the original message is never forwarded."""

    def __init__(self, error_cls, messages):
        self._cls, self._messages = error_cls, dict(messages)

    def __call__(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Failure as exc:
            raise self._cls(exc.code, self._messages.get(exc.code, DEFAULT_MESSAGE)) from None


def output(result, *, secrets=()):
    return encode(redact(result, secrets))
