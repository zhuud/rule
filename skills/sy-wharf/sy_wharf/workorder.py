"""Workorder detail and one-shot approval with read-back; preview by default, never retried."""
import re
from urllib.parse import urlsplit

from .common import ID, utf16_length, WharfError, fail, write_flags, check_write_args, unavailable, after_send
from .client import ORIGIN

INFO = "/api/workorder/approval/info"
TODO = "/api/workorder/approval/listTodo"
APPROVE = "/api/workorder/approval/approve"
WORKORDER_ID = re.compile(r"^[1-9][0-9]{0,9}$")
INT32_MAX = 2 ** 31 - 1
NODE_STATUS = ("pending", "accept", "reject", "failed")


def register(subparsers):
    detail = subparsers.add_parser("workorder-detail", help="读取工单详情、权限与审批历史")
    detail.add_argument("--workorder", required=True, help="正整数 ID 或精确工单页面 URL")
    todo = subparsers.add_parser("workorder-todo", help="列出等待本人审批的工单（单页）")
    todo.add_argument("--page", type=int, default=1)
    todo.add_argument("--pagesize", type=int, default=20)
    todo.add_argument("--app", help="精确 Wharf 应用标识")
    todo.add_argument("--kind", help="精确工单类型标识")
    todo.add_argument("--keyword", default="", help="工单 ID 或标题片段")
    approve = subparsers.add_parser("workorder-approve", help="预览或按当前权限提交一次审批")
    approve.add_argument("--workorder", required=True)
    approve.add_argument("--node", required=True, type=int, help="workorder-detail 给出的节点索引（从 0 计数，0 为起始节点不可审批）")
    approve.add_argument("--decision", required=True, choices=("approve", "reject"))
    approve.add_argument("--comment", required=True, help="2..100 个 UTF-16 单元的备注")
    approve.add_argument("--substitute", action="store_true", help="显式使用服务端授权的代审")
    write_flags(approve)


def workorder_id(reference):
    text = reference
    if reference.startswith(ORIGIN + "/workorder/"):
        parts = urlsplit(reference)
        if (parts.query or parts.fragment or "%" in reference or parts.username is not None or parts.password is not None
                or not parts.path.startswith("/workorder/") or reference.endswith("?")):
            raise WharfError("INVALID_INPUT", "--workorder 需要正整数 ID 或精确的工单页面 URL")
        text = parts.path[len("/workorder/"):]
    if not WORKORDER_ID.fullmatch(text) or int(text) > INT32_MAX:
        raise WharfError("INVALID_INPUT", "--workorder 需要正整数 ID 或精确的工单页面 URL")
    return int(text)


def _user(value):
    if not isinstance(value, dict):
        raise WharfError("INVALID_RESPONSE", "Wharf 工单人员信息无效")
    return {"uid": value.get("uid") or "", "name": value.get("name") or ""}


def _entity(value):
    if not isinstance(value, dict):
        raise WharfError("INVALID_RESPONSE", "Wharf 工单归属信息无效")
    return {"uuid": value.get("uuid") or "", "name": value.get("name") or ""}


def decode_workorder(data, wid):
    if not isinstance(data, dict) or not isinstance(data.get("workorder"), dict):
        raise WharfError("INVALID_RESPONSE", "Wharf 工单响应无效")
    w = data["workorder"]
    nodes = (w.get("nodes") or {}).get("nodes") if isinstance(w.get("nodes"), dict) else None
    if (type(w.get("id")) is not int or w["id"] != wid or type(w.get("status")) is not int or not 0 <= w["status"] <= 3
            or type(w.get("node")) is not int or w["node"] < 0 or type(w.get("can_approve")) is not bool
            or type(w.get("can_substitute")) is not bool or not isinstance(w.get("title"), str) or not w["title"].strip()
            or not isinstance(nodes, list) or not 1 <= len(nodes) <= 256 or w["node"] > len(nodes)
            or (w["status"] == 0 and w["node"] == len(nodes))):
        raise WharfError("INVALID_RESPONSE", "Wharf 工单标识、状态或权限无效")
    out = []
    # 节点名字段为 node（wharf internal/cs/workorder.go WorkorderNodeInfo）。
    for node in nodes:
        if (not isinstance(node, dict) or not isinstance(node.get("node"), str) or not node["node"].strip()
                or type(node.get("enable_submit")) is not bool or type(node.get("exec_by_system")) is not bool
                or node.get("status") not in NODE_STATUS):
            raise WharfError("INVALID_RESPONSE", "Wharf 审批节点无效")
        out.append({"node": node["node"], "type": node.get("type") or "", "status": node["status"],
                    "error": node.get("error") or "", "note": node.get("note") or "",
                    "enable_submit": node["enable_submit"], "exec_by_system": node["exec_by_system"],
                    "targets": [_user(u) for u in node.get("targets") or []],
                    "substitutes": [_user(u) for u in node.get("substitutes") or []],
                    "operated_at": node.get("operated_at") or 0, "comment": node.get("comment") or "",
                    **({"operator": _user(node["operator"])} if node.get("operator") is not None else {})})
    return {"id": wid, "title": w["title"], "kind": _entity(w.get("kind")), "business": _entity(w.get("business")),
            "app": _entity(w.get("app")), "creator": _user(w.get("creator")), "summary": w.get("summary") or "",
            "status": w["status"], "node": w["node"], "can_approve": w["can_approve"], "can_substitute": w["can_substitute"],
            "nodes": out, "created_at": w.get("created_at") or 0, "updated_at": w.get("updated_at") or 0}


def fetch(api, reference):
    wid = workorder_id(reference)
    return decode_workorder(api.get(INFO, {"wid": wid}), wid)


def _todo_item(row, origin):
    if (not isinstance(row, dict) or type(row.get("id")) is not int or not 0 < row["id"] <= INT32_MAX
            or not isinstance(row.get("title"), str) or type(row.get("status")) is not int):
        raise WharfError("INVALID_RESPONSE", "Wharf 待审批工单无效")
    node = row.get("current_node")
    if node is not None and (not isinstance(node, dict) or type(node.get("node")) is not int or node["node"] < 0
                             or not isinstance(node.get("targets"), list)):
        raise WharfError("INVALID_RESPONSE", "Wharf 待审批工单的当前节点无效")
    kind = row.get("kind") if isinstance(row.get("kind"), dict) else {}
    app = row.get("app") if isinstance(row.get("app"), dict) else {}
    return {"id": row["id"], "url": origin + "/workorder/%d" % row["id"], "title": row["title"],
            "kind": {"name": kind.get("name") or "", "label": kind.get("label") or ""},
            "business": _entity(row.get("business") or {}), "app": dict(_entity(app), business=app.get("business") or ""),
            "creator": _user(row.get("creator") or {}), "summary": row.get("summary") or "",
            "process_status": row["status"], "read": row.get("read") if type(row.get("read")) is bool else None,
            "current_node": None if node is None else {"node": node["node"], "node_name": node.get("node_name") or "",
                                                       "targets": [_user(u) for u in node["targets"]]},
            "created_at": row.get("created_at") or 0}


def todo(api, args):
    if not 1 <= args.page <= 1000000 or not 1 <= args.pagesize <= 100:
        raise WharfError("INVALID_INPUT", "--page 须为正整数，--pagesize 须在 1..100 之间")
    params = {"page": args.page, "pagesize": args.pagesize}
    for key, value in (("app", args.app), ("kind", args.kind)):
        if value is not None:
            if not ID.fullmatch(value):
                raise WharfError("INVALID_INPUT", "--%s 须为精确的 Wharf 标识" % key)
            params[key] = value
    if args.keyword:
        if len(args.keyword.encode()) > 128 or any(ord(c) < 32 or ord(c) == 127 for c in args.keyword):
            raise WharfError("INVALID_INPUT", "--keyword 须为不超过 128 字节且不含控制字符的文本")
        params["keyword"] = args.keyword
    # 不传 status 时服务端只取本人审批记录中待审批(0)的条目（wharf modules/workorder/services/approve.go:67-75）。
    data = api.get(TODO, params)
    rows = data.get("data") if isinstance(data, dict) else None
    # 总数为 0 时服务端把 page 置 1（wharf internal/common/mgorm/paginate.go:85-87）。
    if (not isinstance(data, dict) or type(data.get("page")) is not int or data["page"] not in (args.page, 1)
            or type(data.get("pagesize")) is not int or data["pagesize"] != args.pagesize
            or type(data.get("total")) is not int or data["total"] < 0 or not isinstance(rows, list) or len(rows) > args.pagesize
            or (data["page"] != args.page and data["total"] != 0)):
        raise WharfError("INVALID_RESPONSE", "Wharf 待审批列表分页无效")
    items = [_todo_item(row, api.origin) for row in rows]
    if len({i["id"] for i in items}) != len(items):
        raise WharfError("INVALID_RESPONSE", "Wharf 待审批工单重复")
    return {"ok": True, "code": "WHARF_WORKORDER_TODO_FETCHED", "user": api.user, "page": data["page"], "pagesize": data["pagesize"],
            "total": data["total"], "workorders": items}


def approve(api, args):
    check_write_args(args)
    comment = args.comment
    if (not isinstance(comment, str) or "\x00" in comment or not comment.strip() or not 2 <= utf16_length(comment) <= 100
            or len(comment.encode("utf-16-le")) > 400):
        raise WharfError("INVALID_INPUT", "--comment 须为 2..100 个 UTF-16 单元的非空文本")
    # node 在服务端为 int32 且 binding:"required"，0 会被拒绝（wharf modules/workorder/cs/approve.go ApprovalApproveReq）。
    if args.node < 1:
        raise WharfError("INVALID_INPUT", "--node 须为正整数节点索引；起始节点不可审批")
    current = fetch(api, args.workorder)
    result = {"ok": True, "code": "WHARF_APPROVAL_PREVIEWED", "workorder_id": current["id"], "node": args.node,
              "node_name": "", "decision": args.decision, "substitute": args.substitute, "preview": not args.execute,
              "outcome": "not_submitted", "verified": False, "steps": [], "workorder": current}
    if current["status"] != 0 or current["node"] != args.node or args.node >= len(current["nodes"]):
        raise unavailable("WHARF_APPROVAL_UNAVAILABLE", "工单状态、节点或权限不允许审批；未提交", result)
    node = current["nodes"][args.node]
    result["node_name"] = node["node"]
    if (node["status"] != "pending" or not node["enable_submit"] or node["exec_by_system"] or node["type"]
            or (not args.substitute and not current["can_approve"]) or (args.substitute and not current["can_substitute"])):
        raise unavailable("WHARF_APPROVAL_UNAVAILABLE", "工单状态、节点或权限不允许审批；未提交", result)
    if not args.execute:
        return result
    step = {"instance": None, "outcome": "not_submitted", "verified": False, "deploy_id": 0}
    result["steps"].append(step)
    try:
        api.post(APPROVE, {"wid": str(current["id"]), "node": args.node, "accepted": args.decision == "approve", "comment": comment})
    except Exception as exc:
        raise after_send(exc, result, step, "WHARF_APPROVAL", "审批结果未知；先读回原节点，不重放") from None
    step["outcome"] = "succeeded"
    result["outcome"] = "succeeded"
    try:
        observed = fetch(api, args.workorder)
        result["workorder"] = observed
        expected = "accept" if args.decision == "approve" else "reject"
        actual = observed["nodes"][args.node] if args.node < len(observed["nodes"]) else None
        if (actual is None or actual["node"] != node["node"] or actual["status"] != expected
                or actual.get("operator", {}).get("uid") != api.me() or actual["comment"] != comment):
            raise ValueError()
    except (Exception, KeyboardInterrupt):
        raise fail("WHARF_APPROVAL_UNVERIFIED", "Wharf 已确认审批，但读回不一致；先核对原节点，不重放", result, outcome="succeeded") from None
    step["verified"] = True
    return dict(result, code="WHARF_APPROVAL_SUBMITTED", verified=True)


def run(api, args):
    if args.command == "workorder-detail":
        return {"ok": True, "code": "WHARF_WORKORDER_FETCHED", "workorder": fetch(api, args.workorder)}
    if args.command == "workorder-todo":
        return todo(api, args)
    return approve(api, args)
