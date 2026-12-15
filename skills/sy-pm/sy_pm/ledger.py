"""Reserve before sending; a crash or unanswered write is never replayed."""
import argparse
import hashlib
import json
import os
import re
import sqlite3
import stat
import tempfile
from contextlib import closing
from pathlib import Path

from .common import MAX_OUTPUT, PMError, encode, private_dir


def snapshot(args, paths, directory):
    copied, hashes = {}, []
    total = 0
    for i, path in enumerate(paths):
        source = Path(path)
        if not stat.S_ISREG(source.lstat().st_mode):
            raise PMError("INVALID_INPUT", "字段和附件须为普通文件")
        parent = directory / str(i)
        parent.mkdir(mode=0o700)
        target = parent / source.name
        digest = hashlib.sha256()
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as src, target.open("xb") as dst:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > 100 * 1024**2:
                raise PMError("INVALID_INPUT", "字段或附件超出允许大小")
            while True:
                chunk = src.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > 102 * 1024**2:
                    raise PMError("INVALID_INPUT", "本次文件总量超限")
                digest.update(chunk)
                dst.write(chunk)
        copied[str(source)] = str(target)
        hashes.append(digest.hexdigest())
    frozen = argparse.Namespace(**vars(args))
    if getattr(frozen, "fields_file", None):
        frozen.fields_file = copied[str(Path(frozen.fields_file))]
    if getattr(frozen, "attachment", None):
        frozen.attachment = [copied[str(Path(path))] for path in frozen.attachment]
    return frozen, hashes


def _not_sent(exc):
    """A write error that proves no form left this machine releases the key, so fixed input can reuse it."""
    steps = exc.details.get("steps")
    return (exc.details.get("outcome") in ("not_attempted", "preview") and isinstance(steps, list)
            and all(step.get("outcome") == "not_attempted" for step in steps))


def execute_once(api, args, paths, action):
    key = args.idempotency_key
    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", key):
        raise PMError("INVALID_INPUT", "执行写操作须传入有效的 --idempotency-key")
    account = api.me()
    api.bind_writer(account)
    intent = {k: v for k, v in vars(args).items() if k != "idempotency_key"}
    db = private_dir() / "operations.sqlite3"
    if db.is_symlink() or (db.exists() and not db.is_file()):
        raise PMError("LOCAL_ERROR", "不使用链接或非普通文件作为操作账本")
    try:
        with tempfile.TemporaryDirectory(prefix="sy-pm-request-") as tmp:
            frozen, hashes = snapshot(args, paths, Path(tmp))
            signature = hashlib.sha256(encode([api.origin, account, intent, hashes])).hexdigest()
            fd = os.open(db, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            os.close(fd)
            with closing(sqlite3.connect(db, timeout=2)) as conn:
                conn.execute("CREATE TABLE IF NOT EXISTS ledger (k TEXT PRIMARY KEY, sig TEXT NOT NULL, receipt TEXT)")
                with conn:
                    row = conn.execute("SELECT sig, receipt FROM ledger WHERE k=?", (key,)).fetchone()
                    if row:
                        if row[0] != signature:
                            raise PMError("KEY_CONFLICT", "同一个键对应不同主体、目标、参数或文件")
                        if row[1] is None:
                            raise PMError("RECONCILE_REQUIRED", "前次操作可能已生效；先读回或人工核对，不重放")
                        return json.loads(row[1])
                    conn.execute("INSERT INTO ledger (k,sig) VALUES (?,?)", (key, signature))
                try:
                    result = action(frozen)
                except PMError as exc:
                    if _not_sent(exc):
                        with conn:
                            conn.execute("DELETE FROM ledger WHERE k=? AND receipt IS NULL", (key,))
                    raise
                receipt = encode(result)
                if len(receipt) + 1 > MAX_OUTPUT:
                    raise PMError("RECONCILE_REQUIRED", "回执超限，不能重放已发送操作")
                with conn:
                    conn.execute("UPDATE ledger SET receipt=? WHERE k=?", (receipt.decode(), key))
                return result
    except sqlite3.Error:
        raise PMError("LOCAL_ERROR", "账本不可用；若已发送请求，先读回，不更换键重试") from None
