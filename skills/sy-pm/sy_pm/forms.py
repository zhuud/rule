"""Shared PM form helpers: local file snapshots, metadata allowlists and the single-submit step record."""
import json
import os
import re
import stat

from .common import PMError

MIB = 1 << 20
FIELD_KEY = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,127}")
TEXT = {"input", "rich-text", "input-single-select"}
CREATE_TYPES = TEXT | {"single-select", "single-userpick", "multi-userpick", "upload-file"}
STATUS_TYPES = TEXT | {"single-select", "multi-select", "single-userpick", "multi-userpick"}
READ_CODES = {"AUTH_REQUIRED", "INVALID_RESPONSE", "PM_REJECTED", "CONFIG_ERROR", "DEPENDENCY_MISSING"}


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def account(value):
    return (isinstance(value, str) and 0 < len(value) <= 256 and value.isprintable()
            and not any(c.isspace() or c == "," for c in value))


def wire(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def read(call, *args):
    try:
        return call(*args)
    except PMError as err:
        code = err.code if err.code in READ_CODES else "REQUEST_FAILED"
        raise PMError(code, "无法读取当前 PM 身份或业务数据；先恢复只读访问") from None
    except Exception:
        raise PMError("REQUEST_FAILED", "读取 PM 数据失败") from None


def actor(api):
    who = read(api.me)
    if not account(who):
        raise PMError("AUTH_REQUIRED", "无法核实当前 PM 身份")
    return who


def local_bytes(path, limit):
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            raise ValueError()
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                raise ValueError()
            data = stream.read(limit + 1)
            if len(data) > limit or len(data) != info.st_size:
                raise ValueError()
            return data
    except (OSError, ValueError):
        raise PMError("INVALID_INPUT", "字段和附件必须是可读、未变化且未超限的本地普通文件（非符号链接）") from None


def _pairs(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError()
    return obj


def fields_file(path, limit):
    if path is None:
        return {}
    try:
        result = json.loads(local_bytes(path, limit).decode("utf-8"), object_pairs_hook=_pairs)
        if not isinstance(result, dict) or any(not k.strip() for k in result):
            raise ValueError()
        json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
        return result
    except (ValueError, RecursionError):
        raise PMError("INVALID_INPUT", "字段文件须为有效 UTF-8 JSON 对象，不可有重复键或非有限数值") from None


def invalid_meta():
    raise PMError("INVALID_RESPONSE", "PM 返回的 Bug 身份、状态或表单元数据不完整或有歧义")


def array(value):
    if not isinstance(value, list):
        invalid_meta()
    return value


def label(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 512 or not value.isprintable():
        invalid_meta()
    return value.strip()


def choice(value):
    if not isinstance(value, dict):
        invalid_meta()
    return label(value.get("name") or value.get("value"))


def options(raw):
    values = []
    for item in array(raw):
        if not isinstance(item, dict):
            invalid_meta()
        option = {k: label(item[k]) for k in ("value", "name") if item.get(k) not in (None, "")}
        if not option:
            invalid_meta()
        if item.get("id") not in (None, ""):
            ident = item["id"]
            if type(ident) is not int and not isinstance(ident, str):
                invalid_meta()
            option["id"] = ident if type(ident) is int else label(ident)
        values.append(option)
    return values


def bad_field(create, message, field=None):
    details = {"field": field["key"]} if field is not None else {}
    raise PMError("PM_BUG_CREATE_INVALID" if create else "PM_BUG_FIELDS_REQUIRED", message, **details)


def listed(field, prop, value, create, choices=None):
    options_ = field.get("values") if choices is None else choices
    if (prop == "name" and not options_) or (options_ is None and not create):
        return  # 远端选择器可能没有静态选项表。
    if not any(option.get(prop) == value for option in options_ or []):
        bad_field(create, "所选值不在当前字段或所属业务的可选项中", field)


def submit(api, path, fields, files, steps, action, tid=None):
    step = {"action": action, "outcome": "unknown", "verified": False}
    if tid is not None:
        step["transition_id"] = tid
    steps.append(step)
    prefix = "PM_BUG_CREATE_" if path == "/api/issue/create-issue" else "PM_BUG_UPDATE_"
    try:
        ack = api.form(path, fields, files)
    except (Exception, KeyboardInterrupt) as exc:
        if isinstance(exc, PMError) and exc.code == "IDENTITY_MISMATCH":
            step["outcome"] = "not_attempted"
            raise PMError("IDENTITY_MISMATCH", "写入前身份校验已变化；本步未发送，不重放") from None
        # 创建的 1000 来自 Jira 建单后的异常分支（pm-server IssueController.php:520-563），Bug 可能已存在。
        created = path == "/api/issue/create-issue" and isinstance(exc, PMError) and exc.details.get("pm_code") == 1000
        if isinstance(exc, PMError) and exc.code in ("PM_REJECTED", "AUTH_REQUIRED") and not created:
            step["outcome"] = "rejected"
            raise PMError(prefix + "REJECTED", "PM 明确拒绝；先检查已完成步骤，不自动重放") from None
        raise PMError(prefix + "UNCERTAIN", "提交结果未知；先读回 Bug 或人工核对，不重放") from None
    step["outcome"] = "succeeded"
    return ack
