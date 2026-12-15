"""Private, process-locked session state: one file per protocol and per application session."""

import fcntl
import json
import os
import re
import secrets
import stat
import sys
from functools import wraps
from pathlib import Path

from .common import Failure


PROTOCOL = {"gateway": "gateway.json", "sso": "sso.json"}
LEGACY = {"sso": "session.json"}
APPLICATION = {system: "app-" + system + ".json" for system in ("pm", "sqlquery", "wharf")}
FILES = {**PROTOCOL, **APPLICATION}
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_PROTOCOL_FIELDS = {"gateway": {"version", "origin", "cookies"},
                    "sso": {"version", "origin", "user", "visitor", "token", "cookies"}}
_APP_FIELDS = {"version", "origin", "system", "user", "cookies"}
_ORIGIN = re.compile(r"https://[a-z0-9.-]+(?::[0-9]{1,5})?|http://127\.0\.0\.1:[0-9]{1,5}")


def _local_errors(method):
    @wraps(method)
    def checked(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except Failure:
            raise
        except (OSError, ValueError, TypeError, RuntimeError, OverflowError):
            pass
        raise Failure("LOCAL_ERROR") from None
    return checked


def _open_directory(path):
    parts = path.absolute().parts[1:]
    if not parts or ".." in parts:
        raise Failure("LOCAL_ERROR")
    # Darwin exposes these system-owned top-level aliases to temporary directories.
    if sys.platform == "darwin" and len(parts) > 1 and parts[0] in ("var", "tmp"):
        parts = Path("/", parts[0]).resolve(strict=True).parts[1:] + parts[1:]
    uid = os.geteuid()
    fd = os.open("/", _DIR_FLAGS)
    try:
        for i, part in enumerate(parts):
            try:
                child = os.open(part, _DIR_FLAGS, dir_fd=fd)
            except FileNotFoundError:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                child = os.open(part, _DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            if i == len(parts) - 1:
                safe = info.st_uid == uid and stat.S_IMODE(info.st_mode) == 0o700
            else:
                safe = info.st_uid in (0, uid) and (
                    not info.st_mode & 0o022 or info.st_mode & stat.S_ISVTX)
            if not safe:
                raise Failure("LOCAL_ERROR")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _private_file(info):
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
        raise Failure("LOCAL_ERROR")


def _exists(directory, name):
    try:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return False
    _private_file(info)
    return True


def _invalid_constant(_):
    raise Failure("LOCAL_ERROR")


def _validate(kind, record):
    if kind not in FILES:
        raise Failure("LOCAL_ERROR")
    app = kind in APPLICATION
    fields = _APP_FIELDS if app else _PROTOCOL_FIELDS[kind]
    if (not isinstance(record, dict) or record.keys() != fields
            or type(record["version"]) is not int or record["version"] != 1
            or not isinstance(record["origin"], str) or not _ORIGIN.fullmatch(record["origin"])
            or not isinstance(record["cookies"], list)
            or not all(isinstance(item, dict) for item in record["cookies"])):
        raise Failure("LOCAL_ERROR")
    if app:
        if record["system"] != kind or not isinstance(record["user"], str) or not record["user"].strip():
            raise Failure("LOCAL_ERROR")
    elif kind == "sso" and (
            not all(isinstance(record[k], str) and record[k].strip() for k in ("user", "token", "visitor"))
            or not re.fullmatch("[0-9a-f]{32}", record["visitor"])):
        raise Failure("LOCAL_ERROR")
    return record


class Store:
    """Opened directory handle; the cross-process lock is taken only inside save() for the compare-and-write."""

    def __init__(self, directory=None):
        self._directory = directory
        self._fd = None

    @_local_errors
    def __enter__(self):
        if self._fd is not None:
            raise Failure("SESSION_CONFLICT")
        path = (Path.home() / ".local/state/sy-sso" if self._directory is None
                else Path(self._directory))
        self._fd = _open_directory(path)
        return self

    @_local_errors
    def __exit__(self, exc_type, exc_value, traceback):
        fd, self._fd = self._fd, None
        if fd is not None:
            os.close(fd)

    def _locked_dir(self):
        if self._fd is None:
            raise Failure("LOCAL_ERROR")
        return self._fd

    def _read(self, directory, name):
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, encoding="utf-8") as src:
            _private_file(os.fstat(fd))
            return json.load(src, parse_constant=_invalid_constant)

    def _names(self, kind):
        if kind not in FILES:
            raise Failure("LOCAL_ERROR")
        return (FILES[kind],) + ((LEGACY[kind],) if kind in LEGACY else ())

    def _current(self, directory, kind):
        for name in self._names(kind):
            if _exists(directory, name):
                return _validate(kind, self._read(directory, name))
        return None

    @_local_errors
    def load(self, kind):
        return self._current(self._locked_dir(), kind)

    @_local_errors
    def save(self, kind, record, *, expected=None):
        directory = self._locked_dir()
        _validate(kind, record)
        lock = None
        try:
            lock = os.open(".store.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory)
            info = os.fstat(lock)
            if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
                raise Failure("LOCAL_ERROR")
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Failure("SESSION_CONFLICT") from None
            if self._current(directory, kind) != expected:
                raise Failure("SESSION_CONFLICT")
            name = "." + FILES[kind] + "-" + secrets.token_hex(16) + ".tmp"
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as dest:
                    os.fchmod(fd, 0o600)
                    json.dump(record, dest, allow_nan=False, separators=(",", ":"))
                    dest.flush()
                    os.fsync(fd)
                os.replace(name, FILES[kind], src_dir_fd=directory, dst_dir_fd=directory)
            except BaseException:
                os.unlink(name, dir_fd=directory)
                raise
        finally:
            if lock is not None:
                os.close(lock)
