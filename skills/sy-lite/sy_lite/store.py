"""Lite 应用会话文件：~/.local/state/sy-lite/session.json，只有本人可读写。"""

import json
import os
import secrets
import stat

from .common import MESSAGES, LiteError, private_dir

FILE = "session.json"
FIELDS = {"version", "origin", "user", "cookies"}
PERM = 0o600


def _reject(_):
    raise ValueError()


def _private(info):
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != PERM or info.st_nlink != 1):
        raise LiteError("LOCAL_ERROR", MESSAGES["LOCAL_ERROR"])


def load(origin):
    """返回当前源上的会话记录；没有文件或记录属于别的源时返回 None。"""
    path = private_dir() / FILE
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError:
        raise LiteError("LOCAL_ERROR", MESSAGES["LOCAL_ERROR"]) from None
    try:
        with os.fdopen(fd, "rb") as src:
            _private(os.fstat(src.fileno()))
            record = json.loads(src.read().decode("utf-8"), parse_constant=_reject)
    except LiteError:
        raise
    except (OSError, ValueError, UnicodeError):
        raise LiteError("LOCAL_ERROR", MESSAGES["LOCAL_ERROR"]) from None
    if (not isinstance(record, dict) or set(record) != FIELDS or type(record["version"]) is not int
            or record["version"] != 1 or not isinstance(record["user"], str) or not isinstance(record["cookies"], list)):
        raise LiteError("LOCAL_ERROR", MESSAGES["LOCAL_ERROR"])
    return record if record["origin"] == origin else None


def save(record):
    """原子写入：临时文件 0600，再替换正式文件。"""
    directory = private_dir()
    temp = directory / ("." + FILE + "-" + secrets.token_hex(8) + ".tmp")
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, PERM)
        with os.fdopen(fd, "w", encoding="utf-8") as dest:
            os.fchmod(dest.fileno(), PERM)
            json.dump(record, dest, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            dest.flush()
            os.fsync(dest.fileno())
        os.replace(temp, directory / FILE)
    except OSError:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise LiteError("LOCAL_ERROR", MESSAGES["LOCAL_ERROR"]) from None
