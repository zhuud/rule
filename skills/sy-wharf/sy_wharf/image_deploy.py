"""Image deployment to explicit instances: one POST per instance, stop at the first rejection; preview by default."""
import argparse
import re

from .build import find_build
from .common import (ID, WharfError, text, fail, write_flags, check_write_args, unavailable, after_send, preflight, overall,
                     app_query, snapshot_id, source_flags)
from .discovery import resolve_application, application_source, version
from .targets import target_snapshots, issue_ids, fetch_issues

IMAGE_INFO = "/api/dev/image/info"
DEPLOY_INFO = "/api/dev/deploy/info"
IMAGE_DEPLOY = "/api/dev/image/deploy"
DIGEST = re.compile(r"^sha256:[a-f0-9]{64}$")
COMMIT = re.compile(r"^(?:[a-f0-9]{40}|[a-f0-9]{64})$")
# 预发/生产必须有已过审的 PM 事项；其余环境不做白名单，与参考一致。
PM_REQUIRED_ENVS = ("pre", "prod")


def register(subparsers):
    image = subparsers.add_parser("image-deploy", help="预览或把成功构建的镜像部署到显式实例")
    source_flags(image)
    image.add_argument("--env", required=True)
    image.add_argument("--instance", action="append", required=True, help="显式实例标识，可重复")
    image.add_argument("--build-id", type=int)
    image.add_argument("--image-id", type=int, help="可单独使用，也可与 --build-id 同时给出以消歧多产物构建")
    image.add_argument("--container", help="每个所选实例中要替换的业务容器")
    image.add_argument("--workorder-template", type=int, default=0, help="instance-targets 给出的审批模板 ID")
    image.add_argument("--provider", action="append", default=[], help="模板变量 name=value，可重复")
    image.add_argument("--pm-issue", action="append", default=[], help="过审 PM 内部 ID，可重复")
    image.add_argument("--cron-timeout-seconds", type=int, help="仅同镜像单测试 CronJob：调整执行超时并设失败重试 0，会部署")
    image.add_argument("--remark", required=True)
    write_flags(image)


def providers_from(values):
    providers = {}
    for item in values:
        name, sep, value = item.partition("=")
        if not sep or not ID.fullmatch(name) or name in providers or not value or len(value) > 1024 or any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise WharfError("INVALID_INPUT", "--provider 须为不重复的 name=value")
        providers[name] = value
    return providers


def selections(args):
    """Return the per-instance selection list instead of writing it back onto args."""
    providers = providers_from(args.provider)
    return [{"instance": i, "container": args.container, "workflow_id": args.workorder_template, "providers": providers}
            for i in sorted(args.instance)]


def deploy_image(api, app, build_id, image_id):
    artifact = None
    if build_id:
        build = find_build(api, app, build_id)
        if build["status"] != 3 or not build["images"]:
            raise WharfError("WHARF_IMAGE_DEPLOY_PREFLIGHT", "部署需要带镜像产物的成功构建")
        if not image_id:
            if len(build["images"]) != 1:
                raise WharfError("WHARF_IMAGE_DEPLOY_PREFLIGHT", "构建含多个镜像产物；显式指定 --image-id")
            image_id = build["images"][0]["id"]
        for image in build["images"]:
            if image["id"] == image_id:
                if artifact is not None:
                    raise WharfError("WHARF_IMAGE_DEPLOY_PREFLIGHT", "构建含重复镜像产物")
                artifact = image
        if artifact is None or artifact["version"] != build["version"]:
            raise WharfError("WHARF_IMAGE_DEPLOY_PREFLIGHT", "所选镜像不属于该成功构建的版本")
    if image_id <= 0:
        raise WharfError("WHARF_IMAGE_DEPLOY_PREFLIGHT", "需要 --build-id 或 --image-id")
    data = api.get(IMAGE_INFO, dict(app, image_id=image_id))
    wire = data.get("image") if isinstance(data, dict) else None
    if (not isinstance(wire, dict) or wire.get("id") != image_id or not wire.get("image")
            or not DIGEST.fullmatch(wire.get("hash") or "") or not COMMIT.fullmatch((wire.get("version") or {}).get("commit_id") or "")):
        raise WharfError("INVALID_RESPONSE", "Wharf 镜像标识无效或不完整")
    image = {"id": image_id, "image": wire["image"], "hash": wire["hash"], "tag": wire.get("tag") or "", "version": version(wire.get("version"))}
    if artifact is not None and artifact != image:
        raise WharfError("WHARF_IMAGE_DEPLOY_PREFLIGHT", "镜像产物与成功构建不再一致")
    return image


def prefer_matched(version, branches):
    """Mirror wharf services/image.go preferBranchMatched: exact, or an unanchored search with * -> .*."""
    want = ":tag" if version["tag"] else version["branch"]
    for branch in branches:
        if branch == want:
            return True
        if "*" in branch:
            try:
                if re.search(branch.replace("*", ".*"), want):
                    return True
            except re.error:
                return False
    return False


def _choose(snap, selection, image):
    target = snap["target"]
    plan = {"target": target, "container": selection["container"], "workflow_id": selection["workflow_id"],
            "providers": dict(selection["providers"]), "immediate": not target["workflows"]}
    reasons = []
    add = lambda reason: reasons.append(target["instance"] + ":" + reason)
    if not target["can_deploy"]:
        add("server_disallows_deployment")
    eligible = [c for c in target["containers"] if c["managed"] and c["image_tag"] == image["tag"]]
    if not plan["container"] and len(eligible) == 1:
        plan["container"] = eligible[0]["name"]
    if not any(c["name"] == plan["container"] for c in eligible):
        add("select_one_managed_container_with_matching_image_tag")
    if target["prefer_branches"] and not prefer_matched(image["version"], target["prefer_branches"]):
        add("image_version_does_not_match_preferred_branches")
    workflow = next((w for w in target["workflows"] if w["wid"] == plan["workflow_id"]), None)
    if (target["workflows"] and workflow is None) or (not target["workflows"] and plan["workflow_id"]):
        add("select_an_available_workflow_explicitly")
    if workflow:
        for p in workflow["providers"]:
            if not p["supported"]:
                add("unsupported_workflow_provider")
            if p["required"] and not plan["providers"].get(p["name"]):
                add("missing_required_provider_" + p["name"])
        for name in plan["providers"]:
            p = next((x for x in workflow["providers"] if x["name"] == name), None)
            if p is None:
                add("unknown_workflow_provider")
            elif p["component"] in ("appMember", "instance") and not ID.fullmatch(plan["providers"][name]):
                add("invalid_workflow_provider_" + name)
    return plan, reasons


def _cron_limits(snap, timeout, image, container):
    """仅在同镜像测试 Cron 升级时调整两个作业参数，绑定完整目标摘要。"""
    from .instance_create import _field, _pod
    target = snap["target"]
    if (target["environment"] != "test" or target["cluster"] != "test" or target["workload"] != "CronJob"
            or not 0 < timeout < 2**63 or snap["images"].get(container) != image["image"]):
        raise WharfError("INVALID_INPUT", "仅支持单个同镜像测试 CronJob 的参数升级")
    raw = snap["yaml"]
    spec, job, pod, app = _pod(raw, "CronJob")
    if (pod.get("restartPolicy") != "Never" or app.get("name") != container
            or app.get("imageID") != image["id"] or spec.get("suspend") is not False):
        raise WharfError("INVALID_INPUT", "容器、重启策略、镜像或暂停状态不符合要求")
    lines = raw.split("\n")
    parent = _field(lines, _field(lines, _field(lines, -1, "spec"), "jobTemplate"), "spec")
    changes = {"schedule": spec["schedule"], "source_hash": snapshot_id(raw)}
    for key, value in (("activeDeadlineSeconds", timeout), ("backoffLimit", 0)):
        changes[key] = {"before": job.get(key), "after": value}
        _field(lines, parent, key, str(value), insert=True)
        job[key] = value
    updated = "\n".join(lines)
    if updated == raw or _pod(updated, "CronJob")[0] != spec:
        raise WharfError("INVALID_INPUT", "无变化或出现预期外的字段变化")
    snap["yaml"] = updated
    return dict(changes, configuration_hash=snapshot_id(updated))


def image_plan(api, args, application=None):
    git, business, app = application_source(args) if application is None else (None, application["business"], application["app"])
    resolved = resolve_application(api, git, business, app)
    application, prefer = resolved["application"], resolved["prefer_branches"]
    base = app_query(application)
    image = deploy_image(api, base, args.build_id or 0, args.image_id or 0)
    plan = {"application": application, "user": api.user, "environment": args.env, "build_id": args.build_id or 0,
            "image": image, "targets": [], "pm_issues": [], "remark": args.remark, "eligible": True, "reasons": [], "plan_id": ""}
    snaps = []
    for selection in selections(args):
        found = target_snapshots(api, application, prefer, args.env, selection["instance"])
        if len(found) != 1:
            raise WharfError("WHARF_IMAGE_DEPLOY_PREFLIGHT", "显式选择的部署实例缺失")
        chosen, reasons = _choose(found[0], selection, image)
        timeout = getattr(args, "cron_timeout_seconds", None)
        if timeout is not None:
            if args.env != "test" or len(args.instance) != 1:
                raise WharfError("INVALID_INPUT", "仅允许单个 test 实例")
            chosen["cron_limits"] = _cron_limits(found[0], timeout, image, chosen["container"])
        plan["targets"].append(chosen)
        plan["reasons"].extend(reasons)
        snaps.append(found[0])
    pm_ids = issue_ids(args.pm_issue, "--pm-issue")
    if args.env in PM_REQUIRED_ENVS and not pm_ids:
        plan["reasons"].append("pre_and_prod_require_an_approved_pm_issue")
    if pm_ids:
        issues = {i["id"]: i for i in fetch_issues(api, ids=pm_ids)["issues"]}
        for pid in sorted(pm_ids):
            issue = issues.get(pid)
            if issue and issue.get("code"):
                plan["pm_issues"].append({"id": pid, "code": issue["code"], "summary": issue.get("summary") or ""})
            else:
                plan["reasons"].append("pm_issue_missing_or_unapproved")
    plan["eligible"] = not plan["reasons"]
    plan["plan_id"] = snapshot_id(plan)
    return plan, snaps


def _body(plan, target, snap):
    # 未变更的镜像只回传原字符串，image_id 显式为 null，不信任可能陈旧的查询结果。
    images = {name: {"image_id": None, "image": image} for name, image in snap["images"].items()}
    images[target["container"]] = {"image_id": plan["image"]["id"], "image": plan["image"]["image"]}
    workflow = next((w for w in target["target"]["workflows"] if w["wid"] == target["workflow_id"]), None)
    providers = {p["name"]: None for p in workflow["providers"]} if workflow else {}
    providers.update(target["providers"])
    return {"business": plan["application"]["business"], "app": plan["application"]["app"], "image_id": plan["image"]["id"],
            "remark": plan["remark"], "merged_workorder": None, "mp_id": None,
            "pm_issues": [i["id"] for i in plan["pm_issues"]],
            "instances": [{"instance": target["target"]["instance"], "yaml": snap["yaml"], "images": images,
                           "workorder": {"wid": target["workflow_id"] or None, "providers": providers}}]}


def _verify(api, plan, target, step):
    data = api.get(DEPLOY_INFO, dict(app_query(plan["application"]), deploy_id=step["deploy_id"]))
    wire = data.get("deploy") if isinstance(data, dict) else None
    if (not isinstance(wire, dict) or wire.get("deploy_id") != step["deploy_id"] or wire.get("instance") != step["instance"]
            or wire.get("workorder_id") != step["workorder_id"] or type(wire.get("status")) is not int
            or (wire.get("env") or {}).get("name") != plan["environment"] or wire.get("ns") != target["target"]["namespace"]
            or wire.get("image_id") != plan["image"]["id"] or version(wire.get("version")) != plan["image"]["version"]):
        raise WharfError("INVALID_RESPONSE", "部署记录与提交的镜像或目标不一致")
    status = wire["status"]
    step["observed_status"] = status
    if status not in (0, 10, 20) or (step["workorder_id"] == 0 and status != 20):
        raise WharfError("INVALID_RESPONSE", "部署记录不处于预期的审批或部署状态")
    step["submission_verified"] = True
    step["deployment_submitted"] = status == 20


def _recheck(api, args, plan, target):
    current_args = argparse.Namespace(**dict(vars(args), business=plan["application"]["business"], app=plan["application"]["app"],
                                             repo=None, git_url=None, remote="origin", instance=[target["target"]["instance"]],
                                             container=target["container"], workorder_template=target["workflow_id"],
                                             provider=["%s=%s" % kv for kv in target["providers"].items()],
                                             pm_issue=[str(i["id"]) for i in plan["pm_issues"]]))
    current, fresh = image_plan(api, current_args, plan["application"])
    if (not current["eligible"] or current["application"] != plan["application"] or current["image"] != plan["image"]
            or current["pm_issues"] != plan["pm_issues"] or len(current["targets"]) != 1 or current["targets"][0] != target):
        raise ValueError()
    return fresh[0]


def _step(instance):
    return {"instance": instance, "outcome": "not_submitted", "deploy_id": 0, "workorder_id": 0, "workorder_status": "",
            "observed_status": None, "submission_verified": False, "deployment_submitted": False}


def image_deploy(api, args):
    preview = prepare(api, args)
    if not args.execute:
        return preview
    return submit(api, args, preview)


def prepare(api, args):
    """Validate input and compute the plan; the preview result that submit() executes."""
    check_write_args(args)
    if not ID.fullmatch(args.env):
        raise WharfError("INVALID_INPUT", "--env 必须是精确的 Wharf 环境标识")
    text(args.remark, "--remark", 2, 200)
    if not args.build_id and not args.image_id:
        raise WharfError("INVALID_INPUT", "--build-id 与 --image-id 至少提供一个")
    if not 1 <= len(args.instance) <= 64 or any(not ID.fullmatch(i) for i in args.instance) or len(set(args.instance)) != len(args.instance):
        raise WharfError("INVALID_INPUT", "--instance 须为 1..64 个不重复的精确实例标识")
    if args.container is not None and not ID.fullmatch(args.container):
        raise WharfError("INVALID_INPUT", "--container 必须是精确的容器标识")
    if args.workorder_template < 0:
        raise WharfError("INVALID_INPUT", "--workorder-template 必须是正整数模板 ID")
    providers_from(args.provider)
    issue_ids(args.pm_issue, "--pm-issue")
    result = {"ok": True, "code": "WHARF_IMAGE_DEPLOY_PREVIEWED", "plan": None, "preview": not args.execute,
              "outcome": "not_submitted", "steps": [], "verified": False}
    try:
        plan, _ = image_plan(api, args)
    except Exception as exc:
        raise preflight(exc, result, "WHARF_IMAGE_DEPLOY_PREFLIGHT_FAILED") from None
    result["plan"] = plan
    result["steps"] = [_step(t["target"]["instance"]) for t in plan["targets"]]
    return result


def submit(api, args, preview):
    """Each target is re-planned right before its POST; the fresh snapshot, not the preview's, supplies the body."""
    result = dict(preview, preview=False, steps=[dict(s) for s in preview["steps"]])
    plan = result["plan"]
    if not plan["eligible"] or plan["plan_id"] != args.plan:
        raise unavailable("WHARF_IMAGE_DEPLOY_UNAVAILABLE", "计划不可执行：不可用或 plan_id 与新鲜预览不一致；未提交", result)
    for index, target in enumerate(plan["targets"]):
        step = result["steps"][index]
        try:
            snap = _recheck(api, args, plan, target)
        except Exception as exc:
            raise preflight(exc, result, "WHARF_IMAGE_DEPLOY_PREFLIGHT_FAILED") from None
        step["outcome"] = "unknown"
        result["outcome"] = overall(result["steps"])
        try:
            data = api.post(IMAGE_DEPLOY, _body(plan, target, snap))
        except Exception as exc:
            raise after_send(exc, result, step, "WHARF_IMAGE_DEPLOY", "提交结果未知；先读回部署记录，不重放整批") from None
        # instances 是以实例名为键的对象（wharf modules/dev/cs/image.go ImageDeployResp）。
        received = data.get("instances") if isinstance(data, dict) else None
        name = target["target"]["instance"]
        ack = received.get(name) if isinstance(received, dict) and len(received) == 1 else None
        if not isinstance(ack, dict) or ack.get("instance") != name:
            raise fail("WHARF_IMAGE_DEPLOY_UNCERTAIN", "提交应答无法判断；先读回部署记录，不重放", result, outcome="unknown") from None
        step["deploy_id"] = ack["deploy_id"] if type(ack.get("deploy_id")) is int and ack["deploy_id"] > 0 else 0
        step["workorder_id"] = ack["wid"] if type(ack.get("wid")) is int and ack["wid"] > 0 else 0
        if ack.get("workorder_status") == "auto-approved":
            step["workorder_status"] = "auto-approved"
        elif step["workorder_id"]:
            step["workorder_status"] = "created"
        if ack.get("error"):
            step["outcome"] = "failed"
            raise fail("WHARF_IMAGE_DEPLOY_FAILED", "服务端逐实例返回错误；核对已完成步骤，不重放整批", result, outcome=overall(result["steps"])) from None
        step["outcome"] = "succeeded"
        result["outcome"] = overall(result["steps"])
        if step["deploy_id"] <= 0 or (target["workflow_id"] and not step["workorder_id"]) or (not target["workflow_id"] and step["workorder_id"]):
            raise fail("WHARF_IMAGE_DEPLOY_UNVERIFIED", "应答缺少部署记录或工单标识；先读回，不重放", result) from None
        try:
            _verify(api, plan, target, step)
        except (Exception, KeyboardInterrupt):
            raise fail("WHARF_IMAGE_DEPLOY_UNVERIFIED", "接口已确认，但部署记录读回失败或不一致；停止后续实例", result) from None
    result["verified"] = all(s["submission_verified"] for s in result["steps"])
    return dict(result, code="WHARF_IMAGE_DEPLOY_SUBMITTED")
