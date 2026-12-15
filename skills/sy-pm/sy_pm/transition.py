"""Bug status transitions: read advertised actions, preview, then step with read-back. Never replay a form."""
from .common import BUG_CODE, ID, KEY, PMError
from .forms import (STATUS_TYPES, TEXT, account, array, bad_field, choice, fields_file, invalid_meta,
                    label, matches, options, read, submit, wire)

ACTIONS = {"确认": "confirm", "解决问题": "resolve", "遗留": "defer", "不是问题": "not-a-bug", "重复问题": "duplicate"}
DETAIL = "/api/issue/get-detail"
UPDATE = "/api/issue/update-status"


def action_fields(raw):
    fields = []
    keys = set()
    for item in array(raw):
        if not isinstance(item, dict):
            invalid_meta()
        key, name, kind = item.get("key"), item.get("name"), item.get("field_type")
        if (not isinstance(key, str) or not key.strip() or key in keys or not isinstance(name, str) or not name.strip()
                or not isinstance(kind, str) or not kind.strip()):
            invalid_meta()
        keys.add(key)
        field = {"key": key, "name": name, "type": kind, "required": item.get("required") is True}
        if item.get("allowedValues") is not None:
            values = []
            for option in options(item["allowedValues"]):
                entry = {"value": option.get("value", "")}
                if "name" in option:
                    entry["name"] = option["name"]
                if "id" in option:
                    entry["id"] = option["id"]
                values.append(entry)
            field["values"] = values
        fields.append(field)
    return fields


def actions(api, ref):
    if not (matches(KEY, ref) or matches(ID, ref)):
        raise PMError("INVALID_INPUT", "--bug 需要内部 PM-<数字> 或正整数 ID")
    data = read(api.post, DETAIL, {"project": "PM", "issue_key": ref})
    if not isinstance(data, dict):
        invalid_meta()
    key, issue_id, code = (data.get(k) for k in ("key", "issue_id", "customfield_12500"))
    if (not matches(KEY, key) or not matches(ID, issue_id) or ref not in (key, issue_id)
            or choice(data.get("issuetype")) != "Bug" or not matches(BUG_CODE, code)):
        invalid_meta()
    summary = data.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        invalid_meta()
    found, ids = {}, set()
    for row in array(data.get("transitions", [])):
        if not isinstance(row, dict):
            invalid_meta()
        name, tid = label(row.get("name")), row.get("id")
        if matches(ID, tid):
            if tid in ids:
                invalid_meta()
            ids.add(tid)
        if name not in ACTIONS:
            continue
        action = ACTIONS[name]
        if not matches(ID, tid) or action in found:
            invalid_meta()
        found[action] = {"action": action, "name": name, "transition_id": tid, "to_status": choice(row.get("to")),
                         "fields": action_fields(row.get("fields", []))}
    return {"key": key, "id": issue_id, "bug_code": code, "summary": summary, "status": choice(data.get("status")),
            "actions": list(found.values())}


def validate_fields(transition, inputs):
    schema = {f["key"]: f for f in transition["fields"]}
    if inputs.keys() - schema.keys():
        bad_field(False, "包含当前动作未公布的字段")
    for key, f in schema.items():
        kind = f["type"]
        if kind not in STATUS_TYPES:
            raise PMError("UNSUPPORTED", "不支持此流转字段类型；不执行动作", field=key)
        if key not in inputs:
            if f["required"]:
                bad_field(False, "缺少当前动作的必填字段", f)
            continue
        value = inputs[key]
        if kind in TEXT:
            if not isinstance(value, str) or "\x00" in value or (f["required"] and not value.strip()):
                bad_field(False, "流转文本字段值无效", f)
            continue
        prop = "name" if kind.endswith("userpick") else "value"
        rows = value if kind.startswith("multi-") else [value]
        if not isinstance(rows, list) or (not rows and f["required"]):
            bad_field(False, "多选和多人流转字段需要数组", f)
        # 只核对线格式，选项是否合法交由服务端判定，避免本地阻止新增的合法选项。
        for row in rows:
            if (not isinstance(row, dict) or set(row) != {prop} or not isinstance(row[prop], str)
                    or not row[prop].strip() or (prop == "name" and not account(row[prop]))):
                bad_field(False, "流转选项或账号需要当前表单的线格式", f)


def status(api, args, progress):
    if args.action not in ACTIONS.values():
        raise PMError("INVALID_INPUT", "不支持此 Bug 动作")
    fields = fields_file(args.fields_file, 64 << 10)
    who = read(api.me) if args.execute else None
    if args.execute and not account(who):
        raise PMError("AUTH_REQUIRED", "无法核实当前 PM 身份")
    current = actions(api, args.bug)
    progress.update(ref=current["key"], status=current["status"])
    initial, steps = current["status"], progress["steps"]
    available = {a["action"] for a in current["actions"]}
    sequence = (["confirm", "resolve"] if args.action == "resolve" and "resolve" not in available and "confirm" in available
                else [args.action])
    plan = []
    for action in sequence:
        if plan and not args.execute:
            plan.append({"action": action, "fields_validated": False})  # 确认后才能读到解决表单。
            break
        item = next((a for a in current["actions"] if a["action"] == action), None)
        if item is None:
            raise PMError("PM_BUG_ACTION_UNAVAILABLE", "当前 Bug 未提供请求动作；读取 bug-actions 核对，不重放")
        values = fields if action == args.action else {}
        validate_fields(item, values)
        tid = item["transition_id"]
        plan.append({"action": action, "transition_id": tid, "to_status": item["to_status"], "fields_validated": True})
        if not args.execute:
            continue
        if steps and read(api.me) != who:
            raise PMError("AUTH_REQUIRED", "当前身份已变化，不执行后续步骤")
        form = {"project": "PM", "issue_id": current["id"], "issue_key": current["key"], "transition_id": tid}
        if values:
            form["fields"] = wire(values)
        submit(api, UPDATE, form, [], steps, action, tid)
        try:
            observed = actions(api, current["key"])
            if (any(observed[k] != current[k] for k in ("key", "id", "bug_code")) or observed["status"] != item["to_status"]):
                raise ValueError()
        except (Exception, KeyboardInterrupt):
            raise PMError("PM_BUG_UPDATE_UNVERIFIED", "PM 已确认提交，但未核实目标身份和状态；先读回，不重放") from None
        steps[-1]["verified"] = True
        current = observed
        progress["status"] = current["status"]
    return {"ok": True, "outcome": "succeeded" if args.execute else "preview", "verified": bool(args.execute),
            "ref": current["key"], "key": current["key"], "bug_code": current["bug_code"], "action": args.action,
            "initial_status": initial, "status": current["status"], "plan": plan, "steps": steps}
