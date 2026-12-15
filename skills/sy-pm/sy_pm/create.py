"""Bug creation: validate against live metadata, preview, submit once and read the new Bug back."""
import os

from .common import BUG_CODE, ID, ISSUE_CODE, KEY, PMError
from .forms import (CREATE_TYPES, FIELD_KEY, MIB, TEXT, account, actor, array, bad_field,
                    fields_file, invalid_meta, label, listed, local_bytes, matches, options, read, submit, wire)
from .reads import detail

FIELDS = "/api/issue/get-fields"
CREATE = "/api/issue/create-issue"
MAX_FILE = 50 * MIB - 1
MAX_TOTAL = 100 * MIB


def schema(items):
    fields = {}
    for item in array(items):
        if not isinstance(item, dict):
            invalid_meta()
        key = item.get("key")
        if not isinstance(key, str) or not FIELD_KEY.fullmatch(key) or key in fields:
            invalid_meta()
        field = {"key": key, "name": label(item.get("name")), "type": label(item.get("field_type"))}
        for attr, wire_name in (("required", "required"), ("hidden", "is_hidden"), ("readonly", "is_readonly")):
            value = item.get(wire_name, False)
            if type(value) is not bool:
                invalid_meta()
            field[attr] = value
        if item.get("allowedValues") is not None:
            field["values"] = options(item["allowedValues"])
        linkage = item.get("linkageValue")
        if linkage not in (None, [], {}):
            if not isinstance(linkage, dict):
                invalid_meta()
            field["linkage"] = {label(k): options(v) for k, v in linkage.items()}
        fields[key] = field
    return fields


def create_schema(api):
    data = read(api.post, FIELDS, {"issue_type": "Bug", "action": "create", "project": "PM"})
    if not isinstance(data, dict) or not data.get("create"):
        invalid_meta()
    return schema(data["create"])


def attachments(paths):
    files, remaining = [], MAX_TOTAL
    for i, path in enumerate(paths):
        name = os.path.basename(path)
        if not name or not name.isprintable() or any(c in name for c in ('"', "\\")):
            raise PMError("INVALID_INPUT", "附件文件名不能用作 multipart 文件名")
        data = local_bytes(path, min(MAX_FILE, remaining))
        remaining -= len(data)
        files.append((f"attachment[{i}]", name, data))
    return files


def form(schema_, inputs, has_files):
    given = {}
    for alias, value in inputs.items():
        candidates = [schema_[alias]] if alias in schema_ else [f for f in schema_.values() if f["name"] == alias]
        if len(candidates) != 1:
            bad_field(True, "未知或有歧义的创建字段；请按元数据 key 填写")
        field, = candidates
        key = field["key"]
        if key in given or field["hidden"] or field["readonly"] or field["type"] == "upload-file":
            bad_field(True, "创建字段重复、只读、隐藏或不允许直接赋值", field)
        given[key] = value

    business_ids = [str(opt["id"]) for f in schema_.values() if f["name"] == "所属业务" and f["key"] in given
                    for opt in f.get("values", []) if opt.get("value") == given[f["key"]] and "id" in opt]
    result = {"project": "PM", "issuetype": "Bug"}
    accepts_files = False
    for key, f in schema_.items():
        if f["hidden"]:
            continue
        kind = f["type"]
        if kind not in CREATE_TYPES or (key == "attachment") != (kind == "upload-file"):
            raise PMError("UNSUPPORTED", "不支持此创建表单定义；不提交", field=key)
        if kind == "upload-file":
            if f["required"]:
                raise PMError("UNSUPPORTED", "不支持此必填附件表单；不提交", field=key)
            accepts_files = not f["readonly"]
            continue
        if f["readonly"]:
            result[key] = ""
            continue
        value = given.get(key, [] if kind == "multi-userpick" else "")
        if kind == "multi-userpick":
            if not isinstance(value, list) or not all(account(v) for v in value) or (not value and f["required"]):
                bad_field(True, "多人字段需要账号字符串数组，不可代填必填账号", f)
            for v in value:
                listed(f, "name", v, True)
            result[key] = wire([{"name": v} for v in value])
            continue
        if not isinstance(value, str) or "\x00" in value or (f["required"] and not value.strip()):
            bad_field(True, "缺少必填值或不是有效字符串", f)
        if kind in TEXT:
            if f["name"] == "关联需求" and value and not ISSUE_CODE.fullmatch(value):
                bad_field(True, "关联需求须使用完整的 SY-P/B/T 业务编号", f)
            result[key] = value
        elif kind == "single-select":
            if value:
                # 有所属业务的联动选项才替换静态表，否则退回字段自身的选项。
                linked = f.get("linkage", {}).get(business_ids[0]) if f.get("linkage") and len(business_ids) == 1 else None
                listed(f, "value", value, True, linked or f.get("values", []))
            result[key] = wire({"value": value})
        else:
            if value:
                if not account(value):
                    bad_field(True, "人员字段需要有效的 PM 账号", f)
                listed(f, "name", value, True)
            result[key] = wire({"name": value})
    if not result.get("summary", "").strip() or schema_.get("summary", {}).get("type") != "input":
        bad_field(True, "创建表单缺少可写主题")
    # 服务端校验 summary max:100 且拒绝 4 字节 UTF-8 字符（pm-server IssueController.php:483-504, 571-582）。
    if len(result["summary"]) > 100 or any(ord(c) > 0xFFFF for c in result["summary"]):
        bad_field(True, "主题最多 100 个字符，且不能包含表情等 4 字节字符", schema_["summary"])
    if has_files and not accepts_files:
        bad_field(True, "当前表单不允许上传附件")
    return result


def invalid(message, **details):
    raise PMError("PM_BUG_CREATE_INVALID", message, **details, outcome="preview", validation_errors=[message])


def create(api, args, progress):
    inputs = fields_file(args.fields_file, MIB)
    try:
        files = attachments(args.attachment)
    except PMError as exc:
        invalid(str(exc), **exc.details)
    if args.execute:
        actor(api)
    schema_ = create_schema(api)
    try:
        result = form(schema_, inputs, bool(files))
    except PMError as exc:
        if exc.code != "PM_BUG_CREATE_INVALID":
            raise
        invalid(str(exc), **exc.details)
    base = {"ok": True, "verified": False, "steps": progress["steps"]}
    preview = {"fields": list(result), "attachments": [{"name": name, "size": len(data)} for _, name, data in files]}
    if not args.execute:
        return dict(base, outcome="preview", **preview)
    ack = submit(api, CREATE, result, files, progress["steps"], "create")
    try:
        ack = ack if isinstance(ack, dict) else {}
        key = ack.get("key") if matches(KEY, ack.get("key")) else None
        ids = {str(ack[k]) for k in ("id", "issue_id") if k in ack and matches(ID, str(ack[k]))}
        ref = key or (next(iter(ids)) if len(ids) == 1 else None)
        if not ref:
            return dict(base, outcome="succeeded", **preview)  # 应答无可核对引用：已提交但未读回，不报成功。
        progress["ref"] = ref
        bug = read(detail, api, "bug", ref)
        if (not matches(KEY, bug.get("key")) or not matches(ID, bug.get("id")) or not matches(BUG_CODE, bug.get("bug_code"))
                or ref not in (bug["key"], bug["id"]) or ids - {bug["id"]} or bug.get("summary") != result["summary"]):
            raise ValueError()
    except (Exception, KeyboardInterrupt):
        raise PMError("PM_BUG_CREATE_UNVERIFIED", "PM 已确认提交，但未核实新 Bug 的引用及主题；先查我创建的 Bug，不重提") from None
    progress["steps"][-1]["verified"] = True
    return dict(base, outcome="succeeded", verified=True, ref=bug["key"], key=bug["key"], id=bug["id"],
                bug_code=bug["bug_code"], url=api.origin + "/pages/bug/main/list/index?issue_id=" + bug["key"])
