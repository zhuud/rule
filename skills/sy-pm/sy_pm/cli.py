import argparse
import sys

from sy_sso.bridge import EXIT_CODES as _BASE_EXIT_CODES, output

from .common import MAX_OUTPUT, PMError
from .transport import Session, status
from .ledger import execute_once
from . import reads, writes, flow, aggregate, scheduling, schedule_edit, schedule_enter

EXIT_CODES = {**_BASE_EXIT_CODES, "AMBIGUOUS": 3}


class Parser(argparse.ArgumentParser):
    def error(self, _):
        raise PMError("INVALID_INPUT", "参数不合法，请查阅对应子命令的 --help")


def parser():
    root = Parser(prog="sy-pm", description="PM 业务操作及 task-flow 来源脚本")
    subs = root.add_subparsers(dest="command", required=True)
    for name, desc in (("login", "由 sy-sso 为 PM 建立登录态；需要时本人飞书扫码"), ("status", "验证 PM 身份，不发起登录")):
        subs.add_parser(name, help=desc)
    for module in (reads, writes, flow, aggregate, scheduling, schedule_edit, schedule_enter):
        module.register(subs)
    return root


def main(argv=None, session=Session):
    api = None
    try:
        args = parser().parse_args(argv)
        if args.command == "writeback":
            result = flow.run(None, args)
        elif args.command == "status":
            result = status()
        elif args.command == "login":
            with session(interactive=True) as api:
                result = {"ok": True, "code": "AUTHENTICATED", "system": "pm", "user": api.user}
        else:
            with session(interactive=False) as api:
                if args.command == "pull":
                    result = flow.run(api, args)
                elif args.command == "schedule-list":
                    result = scheduling.list_run(api, args)
                elif args.command == "schedule-add":
                    if args.execute is None:
                        result = scheduling.run(api, args)
                    else:
                        result = execute_once(api, args, [args.fields_file], lambda frozen: scheduling.run(api, frozen))
                elif args.command in schedule_edit.COMMANDS or args.command == "schedule-enter":
                    run = schedule_enter.run if args.command == "schedule-enter" else schedule_edit.run
                    if args.execute is None:
                        result = run(api, args)
                    else:
                        result = execute_once(api, args, [], lambda frozen: run(api, frozen))
                elif args.command in writes.COMMANDS or args.command == "bug-resolve":
                    if getattr(args, "execute", False):
                        result = execute_once(api, args, writes.intent_files(args), lambda frozen: dispatch_write(api, frozen))
                    else:
                        result = dispatch_write(api, args)
                else:
                    result = aggregate.run(api, args) if args.command in aggregate.COMMANDS else reads.run(api, args)
        raw = _emit(result, _secrets(api))
        if raw is None:
            raise PMError("OUTPUT_LIMIT", "结果超过 1 MiB；缩小时间或分页范围，不推进游标")
        sys.stdout.buffer.write(raw + b"\n")
        return 0
    except (PMError, OSError, KeyboardInterrupt) as exc:
        if not isinstance(exc, PMError):
            exc = PMError("CANCELED" if isinstance(exc, KeyboardInterrupt) else "LOCAL_ERROR", "操作未完成")
        secrets = _secrets(api)
        raw = _emit({"ok": False, "code": exc.code, "message": str(exc), **exc.details}, secrets)
        if raw is None:
            raw = output({"ok": False, "code": exc.code, "message": "错误详情超限，先核对远端，不重放"}, secrets=secrets)
        sys.stderr.buffer.write(raw + b"\n")
        return EXIT_CODES.get(exc.code, 1)


def _secrets(api):
    return api.cookie_values() if callable(getattr(api, "cookie_values", None)) else ()


def _emit(result, secrets):
    raw = output(result, secrets=secrets)
    return None if len(raw) + 1 > MAX_OUTPUT else raw


def dispatch_write(api, args):
    return aggregate.run(api, args) if args.command == "bug-resolve" else writes.run(api, args)
