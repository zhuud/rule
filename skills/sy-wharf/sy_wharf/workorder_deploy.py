"""Deploy an approved workorder as its creator: records at status 10 are submitted once, 20 is skipped."""
from .common import WharfError, after_send, fail, write_flags, check_write_args, unavailable, preflight, overall, app_query, snapshot_id
from .discovery import version
from .workorder import workorder_id, decode_workorder, INFO

DEPLOY_INFO = "/api/dev/deploy/info"
INSTANCE_INFO = "/api/dev/instance/info"
INSTANCE_DEPLOY = "/api/dev/instance/deploy"


def register(subparsers):
    deploy = subparsers.add_parser("workorder-deploy", help="预览或由发起人提交已审批工单的部署")
    deploy.add_argument("--workorder", required=True, help="正整数 ID 或精确工单页面 URL")
    write_flags(deploy)


def deployment_context(api, reference):
    wid = workorder_id(reference)
    data = api.get(INFO, {"wid": wid})
    w = decode_workorder(data, wid)
    raw = data["workorder"]
    providers = raw.get("providers") if isinstance(raw.get("providers"), dict) else {}
    if (w["kind"]["name"] != "deploy" or raw.get("channel") or not w["app"]["uuid"] or not w["business"]["uuid"]
            or (raw.get("app") or {}).get("business") != w["business"]["uuid"] or providers.get("app") != w["app"]["uuid"]
            or not providers.get("env") or not w["creator"]["uid"]):
        raise WharfError("INVALID_RESPONSE", "不支持该部署工单或应用标识不一致")
    approved = w["status"] in (0, 1)
    for node in w["nodes"]:
        if node["status"] in ("reject", "failed") or (node["enable_submit"] and node["status"] != "accept"):
            approved = False
    merged = providers.get("merged")
    if merged not in (None, "null") and merged:
        refs = merged if isinstance(merged, list) else None
        if not refs:
            raise WharfError("INVALID_RESPONSE", "合并部署引用无效")
    else:
        refs = [{"instance": providers.get("instance"), "deployId": providers.get("deployId")}]
    if len(refs) > 64:
        raise WharfError("INVALID_RESPONSE", "部署工单超过 64 个实例")
    ids, instances = set(), set()
    for ref in refs:
        did = ref.get("deployId") if isinstance(ref, dict) else None
        inst = ref.get("instance") if isinstance(ref, dict) else None
        if type(did) is not int or did <= 0 or not isinstance(inst, str) or not inst or did in ids or inst in instances:
            raise WharfError("INVALID_RESPONSE", "部署引用缺失或重复")
        ids.add(did)
        instances.add(inst)
    spec = {"business": w["business"]["uuid"], "app": w["app"]["uuid"], "environment": providers["env"],
            "creator": w["creator"]["uid"], "references": refs, "approved": approved}
    return w, spec


def _record(api, wid, spec, ref):
    data = api.get(DEPLOY_INFO, dict(app_query({"business": spec["business"], "app": spec["app"]}), deploy_id=ref["deployId"]))
    wire = data.get("deploy") if isinstance(data, dict) else None
    if not isinstance(wire, dict):
        raise WharfError("INVALID_RESPONSE", "部署记录无效")
    v = version(wire.get("version"))
    if (type(wire.get("deploy_id")) is not int or wire["deploy_id"] != ref["deployId"] or wire.get("workorder_id") != wid
            or wire.get("instance") != ref["instance"] or type(wire.get("status")) is not int
            or (wire.get("env") or {}).get("name") != spec["environment"] or wire.get("MPId") not in (None, 0)
            or not wire.get("ns") or not (wire.get("cluster") or {}).get("name") or v == {"branch": "", "commit_id": "", "tag": ""}):
        raise WharfError("INVALID_RESPONSE", "部署记录与工单不匹配或需要不支持的 MP 上下文")
    return {"deploy_id": wire["deploy_id"], "instance": wire["instance"], "environment": spec["environment"],
            "namespace": wire["ns"], "cluster": wire["cluster"]["name"], "version": v, "status": wire["status"]}


def _pending(api, spec, target):
    data = api.get(INSTANCE_INFO, {"business": spec["business"], "app": spec["app"], "instance": target["instance"]})
    wire = data.get("instance") if isinstance(data, dict) else None
    if (not isinstance(wire, dict) or wire.get("instance") != target["instance"] or type(wire.get("deploying_id")) is not int
            or wire["deploying_id"] != target["deploy_id"] or (wire.get("env") or {}).get("name") != target["environment"]
            or wire.get("ns") != target["namespace"] or (wire.get("cluster") or {}).get("name") != target["cluster"]):
        raise WharfError("INVALID_RESPONSE", "实例当前不再指向已审批的部署目标")


def _step(target):
    return {"deploy_id": target["deploy_id"], "instance": target["instance"], "outcome": "not_submitted",
            "observed_status": None, "submission_verified": False}


def workorder_deploy(api, args):
    check_write_args(args)
    result = {"ok": True, "code": "WHARF_DEPLOY_PREVIEWED", "plan": None, "preview": not args.execute,
              "outcome": "not_submitted", "steps": [], "verified": False}
    try:
        w, spec = deployment_context(api, args.workorder)
    except Exception as exc:
        raise preflight(exc, result, "WHARF_DEPLOY_PREFLIGHT_FAILED") from None
    plan = {"workorder_id": w["id"], "title": w["title"], "business": spec["business"], "app": spec["app"],
            "environment": spec["environment"], "creator": w["creator"], "eligible": True, "reasons": [], "plan_id": "", "targets": []}
    if spec["creator"] != api.user:
        plan["reasons"].append("current_user_is_not_creator")
    if not spec["approved"]:
        plan["reasons"].append("approvals_not_complete_or_workorder_closed")
    result["plan"] = plan
    ready = 0
    try:
        for ref in spec["references"]:
            target = _record(api, w["id"], spec, ref)
            plan["targets"].append(target)
            step = _step(target)
            if target["status"] == 10:
                ready += 1
                _pending(api, spec, target)
            elif target["status"] == 20:
                step["outcome"] = "skipped"
            else:
                plan["reasons"].append("deployment_record_not_ready")
            result["steps"].append(step)
    except Exception as exc:
        raise preflight(exc, result, "WHARF_DEPLOY_PREFLIGHT_FAILED") from None
    if not ready:
        plan["reasons"].append("no_pending_deployments")
    plan["eligible"] = not plan["reasons"]
    plan["plan_id"] = snapshot_id(plan)
    if not args.execute:
        return result
    if not plan["eligible"] or plan["plan_id"] != args.plan:
        raise unavailable("WHARF_DEPLOY_UNAVAILABLE", "计划不可执行：不可用或 plan_id 与新鲜预览不一致；未提交", result)
    for index, target in enumerate(plan["targets"]):
        if target["status"] != 10:
            continue
        step = result["steps"][index]
        try:
            # 每个实例提交前重新核对工单范围与实例指针；之前实例的变化不扩大授权范围。
            _, current = deployment_context(api, args.workorder)
            if current != spec:
                raise ValueError()
            observed = _record(api, w["id"], spec, spec["references"][index])
            if observed != target:
                raise ValueError()
            _pending(api, spec, target)
        except Exception as exc:
            raise preflight(exc, result, "WHARF_DEPLOY_PREFLIGHT_FAILED") from None
        step["outcome"] = "unknown"
        result["outcome"] = overall(result["steps"])
        try:
            api.post(INSTANCE_DEPLOY, {"business": spec["business"], "app": spec["app"], "instance": target["instance"],
                                       "deploy_id": target["deploy_id"], "mp_id": None})
        except Exception as exc:
            raise after_send(exc, result, step, "WHARF_DEPLOY", "提交结果未知；先读回部署记录，不重放整批") from None
        step["outcome"] = "succeeded"
        result["outcome"] = overall(result["steps"])
        try:
            observed = _record(api, w["id"], spec, spec["references"][index])
            step["observed_status"] = observed["status"]
            if observed != dict(target, status=20):
                raise ValueError()
        except (Exception, KeyboardInterrupt):
            raise fail("WHARF_DEPLOY_UNVERIFIED", "接口已确认，但部署记录读回失败或不一致；停止后续实例", result) from None
        step["submission_verified"] = True
    result["verified"] = all(s["submission_verified"] for s in result["steps"] if s["outcome"] == "succeeded")
    return dict(result, code="WHARF_DEPLOY_SUBMITTED")


def run(api, args):
    return workorder_deploy(api, args)
