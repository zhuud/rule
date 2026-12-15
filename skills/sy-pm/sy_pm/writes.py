"""Dispatch the four explicit Bug mutation commands; preview by default, never replay a form."""
import re

from . import create, transition
from .common import ID, KEY, PMError
from .forms import matches

COMMANDS = frozenset(("bug-actions", "bug-status", "bug-create-fields", "bug-create"))
ACTIONS = transition.ACTIONS
MAX_FILE, MAX_TOTAL = create.MAX_FILE, create.MAX_TOTAL
KEY_PATTERN = re.compile(r"[A-Za-z0-9_.:-]{1,128}")


def register(subparsers):
    for name, help_text in (("bug-actions", "读取当前 Bug 允许的流转"), ("bug-status", "预览或显式执行 Bug 流转"),
                            ("bug-create-fields", "读取当前创建表单"), ("bug-create", "预览或显式创建 Bug")):
        cmd = subparsers.add_parser(name, help=help_text, allow_abbrev=False)
        if name in ("bug-actions", "bug-status"):
            cmd.add_argument("--bug", required=True, help="内部 PM-<数字> 或数字 ID")
        if name == "bug-status":
            cmd.add_argument("--action", required=True, choices=tuple(ACTIONS.values()))
        if name in ("bug-create", "bug-status"):
            cmd.add_argument("--fields-file", required=name == "bug-create", help="本地 UTF-8 JSON 对象")
            cmd.add_argument("--execute", action="store_true", help="实际提交（默认只预览）")
            cmd.add_argument("--idempotency-key", help="同一意图使用同一个操作键，与 --execute 配对")
        if name == "bug-create":
            cmd.add_argument("--attachment", action="append", default=[], help="本地普通文件，可重复")


def intent_files(args) -> list:
    if args.command not in ("bug-create", "bug-status", "bug-resolve"):
        return []
    path = getattr(args, "fields_file", None)
    attachments = getattr(args, "attachment", []) if args.command == "bug-create" else []
    if not isinstance(attachments, list) or len(attachments) > 32:
        raise PMError("INVALID_INPUT", "每次最多提交 32 个附件")
    paths = ([] if path is None and args.command != "bug-create" else [path]) + attachments
    if any(not isinstance(p, str) or not p.strip() or not p.isprintable() for p in paths):
        raise PMError("INVALID_INPUT", "字段和附件必须显式指定本地文件路径")
    return paths


def run(api, args):
    if args.command not in COMMANDS:
        raise PMError("UNSUPPORTED", "不支持此 Bug 命令")
    progress = {"steps": []}
    if matches(KEY, getattr(args, "bug", None)) or matches(ID, getattr(args, "bug", None)):
        progress["ref"] = args.bug
    try:
        intent_files(args)
        key = getattr(args, "idempotency_key", None)
        execute = getattr(args, "execute", False)
        if ((execute and not (isinstance(key, str) and KEY_PATTERN.fullmatch(key)))
                or (not execute and key is not None)):
            raise PMError("INVALID_INPUT", "--execute 和有效的 --idempotency-key 必须同时提供")
        if args.command == "bug-actions":
            return dict(ok=True, **transition.actions(api, args.bug))
        if args.command == "bug-create-fields":
            return {"ok": True, "fields": list(create.create_schema(api).values())}
        if args.command == "bug-create":
            return create.create(api, args, progress)
        return transition.status(api, args, progress)
    except (PMError, OSError, KeyboardInterrupt) as exc:
        raise failure(exc, progress) from None


def failure(exc, progress):
    """Attach the attempted steps and an overall outcome to a write error."""
    steps = progress["steps"]
    outcome = "not_attempted" if not steps else steps[-1]["outcome"]
    if any(s["verified"] for s in steps):
        outcome = "partial"
    elif outcome == "succeeded":
        outcome = "unverified"
    if not isinstance(exc, PMError):
        return PMError("PM_BUG_INCOMPLETE", "操作中断；核对已尝试步骤与远端状态", **progress, outcome=outcome)
    # 提交前的本地校验失败仍是预览结果，保留其自带的 outcome 与 validation_errors。
    if exc.code == "PM_BUG_CREATE_INVALID":
        return PMError(exc.code, str(exc), **progress, **exc.details)
    return PMError(exc.code, str(exc), **exc.details, **progress, outcome=outcome)
