import argparse
import hashlib
import json
import os
import sqlite3
import sys
from contextlib import closing

from . import common
from .common import MAX_OUTPUT, KEY, WharfError, state_dir, encode, exit_code
from .client import Session, auth_command
from . import build, buildlog, instance_create, deploy, discovery, pods, terminal, workorder, release

WRITE_COMMANDS = frozenset(("instance-create", "build-create", "image-deploy", "workorder-approve", "workorder-deploy", "build", "ship"))


class Parser(argparse.ArgumentParser):
    def error(self, _):
        raise WharfError("INVALID_INPUT", "参数不合法，请查阅对应子命令的 --help")


def parser():
    root = Parser(prog="sy-wharf", description="Wharf 定位、创建实例、Pod、构建、镜像部署与工单；写操作默认预览")
    subs = root.add_subparsers(dest="command", required=True)
    for name, desc in (("login", "复用 sy-sso 登录态或在需要时本人扫码"), ("status", "验证 Wharf 身份，不发起登录")):
        subs.add_parser(name, help=desc)
    locate = subs.add_parser("locate", help="从本地仓库、Git 地址或关键词发现应用与实例")
    locate.add_argument("--repo", help="本地仓库或 worktree 目录（默认当前目录）")
    locate.add_argument("--remote", default="origin", help="本地 remote 名称，只配合 --repo")
    locate.add_argument("--git-url", help="Git remote 地址；按完整主机与仓库路径匹配")
    locate.add_argument("--keyword", help="搜索应用或仓库名称，只返回候选")
    locate.add_argument("--env", help="精确环境标识；省略列出全部环境")
    pods.register(subs)
    instance_create.register(subs)
    build.register(subs)
    buildlog.register(subs)
    deploy.register(subs)
    workorder.register(subs)
    release.register(subs)
    terminal.register(subs)
    return root


def intent(args):
    return {k: v for k, v in vars(args).items() if k not in ("idempotency_key", "command")}


def execute_once(api, args, action):
    key = args.idempotency_key
    if not isinstance(key, str) or not KEY.fullmatch(key):
        raise WharfError("INVALID_INPUT", "执行写操作须传入有效的 --idempotency-key")
    account = api.me()
    api.bind_writer(account)
    signature = hashlib.sha256(encode([api.origin, account, args.command, intent(args)])).hexdigest()
    db = state_dir("sy-wharf") / "operations.sqlite3"
    if db.is_symlink() or (db.exists() and not db.is_file()):
        raise WharfError("LOCAL_ERROR", "不使用链接或非普通文件作为操作账本")
    try:
        fd = os.open(db, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        with closing(sqlite3.connect(db, timeout=2)) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS ledger (k TEXT PRIMARY KEY, sig TEXT NOT NULL, receipt TEXT)")
            with conn:
                row = conn.execute("SELECT sig, receipt FROM ledger WHERE k=?", (key,)).fetchone()
                if row:
                    if row[0] != signature:
                        raise WharfError("KEY_CONFLICT", "同一个键对应不同主体、目标或参数")
                    if row[1] is None:
                        raise WharfError("RECONCILE_REQUIRED", "前次操作可能已生效；先用只读命令读回，不重放")
                    return json.loads(row[1])
            conn.execute("INSERT INTO ledger (k,sig) VALUES (?,?)", (key, signature))
            conn.commit()
            result = action(args)
            receipt = common.bridge().output(result, secrets=api.cookie_values())
            if len(receipt) + 1 > MAX_OUTPUT:
                raise WharfError("RECONCILE_REQUIRED", "回执超限，不能重放已发送操作")
            with conn:
                conn.execute("UPDATE ledger SET receipt=? WHERE k=?", (receipt.decode(), key))
            return result
    except sqlite3.Error:
        raise WharfError("LOCAL_ERROR", "账本不可用；若已发送请求，先读回，不更换键重试") from None


def dispatch(api, args):
    if args.command == "instance-create":
        return instance_create.run(api, args)
    if args.command == "locate":
        return discovery.locate(api, args)
    if args.command == "instance-pods":
        return pods.instance_pods(api, args)
    if args.command in ("build-options", "build-list", "build-create", "build-status"):
        return build.run(api, args)
    if args.command in ("build", "ship"):
        return release.run(api, args)
    if args.command == "build-log":
        return buildlog.run(api, args)
    if args.command in ("workorder-detail", "workorder-approve", "workorder-todo"):
        return workorder.run(api, args)
    if args.command == "pod-terminal":
        return terminal.run(api, args)
    return deploy.run(api, args)


def _emit(raw, stream):
    if len(raw) + 1 > MAX_OUTPUT:
        raise WharfError("OUTPUT_LIMIT", "结果超过 1 MiB；请缩小读取范围")
    stream.write(raw + b"\n")


def main(argv=None, session=Session):
    api = None
    try:
        args = parser().parse_args(argv)
        if args.command in ("login", "status"):
            result = auth_command(args.command)
        else:
            with session() as api:
                if args.command == "pod-terminal":
                    terminal.run(api, args)
                    return 0
                if args.command in WRITE_COMMANDS and args.execute:
                    result = execute_once(api, args, lambda frozen: dispatch(api, frozen))
                else:
                    result = dispatch(api, args)
        raw = common.bridge().output(result, secrets=api.cookie_values() if api is not None else ())
        _emit(raw, sys.stdout.buffer)
        return 0
    except (WharfError, OSError, KeyboardInterrupt) as exc:
        if not isinstance(exc, WharfError):
            exc = WharfError("CANCELED" if isinstance(exc, KeyboardInterrupt) else "LOCAL_ERROR", "操作未完成")
        payload = {"ok": False, "code": exc.code, "message": str(exc), **exc.details}
        try:
            raw = common.bridge().output(payload, secrets=api.cookie_values() if api is not None else ())
            _emit(raw, sys.stderr.buffer)
        except Exception:
            message = str(exc) if api is None else "错误详情无法输出；若已提交请求，请先读回"
            raw = json.dumps({"ok": False, "code": exc.code, "message": message}, ensure_ascii=False).encode("utf-8")
            sys.stderr.buffer.write(raw + b"\n")
        return exc.details.get("exit_code") or exit_code(exc.code)
