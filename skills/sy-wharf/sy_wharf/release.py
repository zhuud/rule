"""Scripted flows: build (options -> unique pipeline -> create -> optional wait) and ship (image-deploy -> read targets)."""
import argparse

from .build import build_options, create as create_build, status as build_status, submit as submit_build, wait_window
from .common import WharfError, text, check_write_args, fail, write_flags, source_flags
from .image_deploy import prepare as prepare_deploy, submit as submit_deploy
from .discovery import resolve_application
from .targets import target_snapshots

AMBIGUOUS_EXIT = 3
FINAL_FIELDS = ("build", "steps", "finished", "succeeded")


def register(subparsers):
    build = subparsers.add_parser("build", help="一条命令完成读构建选项、选流水线、创建构建并可选等待")
    source_flags(build, branch=True, required=True)
    build.add_argument("--pipeline", type=int, help="显式流水线 ID；省略时要求可用候选唯一")
    build.add_argument("--remark", help="构建备注；省略时按分支名生成")
    build.add_argument("--wait", action="store_true", help="创建后等待到终态")
    build.add_argument("--timeout", default="10m")
    build.add_argument("--poll-interval", default="3s")
    write_flags(build)
    ship = subparsers.add_parser("ship", help="把成功构建的镜像部署到实例，并核对每个实例的当前版本")
    source_flags(ship)
    ship.add_argument("--build-id", type=int, required=True)
    ship.add_argument("--env", required=True)
    ship.add_argument("--instance", action="append", required=True, help="显式实例标识，可重复")
    ship.add_argument("--image-id", type=int)
    ship.add_argument("--container")
    ship.add_argument("--workorder-template", type=int, default=0)
    ship.add_argument("--provider", action="append", default=[])
    ship.add_argument("--pm-issue", action="append", default=[])
    ship.add_argument("--remark", help="部署备注；省略时按构建 ID 生成")
    write_flags(ship)


def choose_pipeline(pipelines, wanted):
    """Only parameter-free kind 0/1 pipelines are usable; ambiguity is reported instead of guessed."""
    candidates = [p for p in pipelines if p["kind"] in (0, 1)]
    if wanted is not None:
        matches = [p for p in candidates if p["id"] == wanted]
        if len(matches) != 1:
            raise WharfError("INVALID_INPUT", "--pipeline 必须是 build-options 返回的可用流水线 ID")
        return matches[0]
    if len(candidates) > 1:
        raise WharfError("AMBIGUOUS", "流水线候选不唯一；用 --pipeline 显式指定")
    if not candidates:
        raise WharfError("WHARF_BUILD_UNAVAILABLE", "没有可用的流水线")
    return candidates[0]


def _namespace(args, command, **overrides):
    return argparse.Namespace(**dict(vars(args), command=command, **overrides))


def _leaf(args, command, *, execute=False, plan=None, **overrides):
    """Inner leaf invocation: preview drops the ledger key; execute keeps the aggregate's validated key and plan."""
    return _namespace(args, command, execute=execute, plan=plan if execute else None,
                      idempotency_key=getattr(args, "idempotency_key", None) if execute else None, **overrides)


def build(api, args):
    check_write_args(args)
    remark = args.remark or ("构建 " + args.branch)
    text(remark, "--remark", 2, 200)
    wait_window(args)
    options = build_options(api, _namespace(args, "build-options"))
    try:
        pipeline = choose_pipeline(options["pipelines"], args.pipeline)
    except WharfError as exc:
        if exc.code == "AMBIGUOUS":
            raise fail("AMBIGUOUS", "流水线候选不唯一；用 --pipeline 显式指定", {"ok": False, "code": "AMBIGUOUS"},
                       candidates=options["pipelines"], exit_code=AMBIGUOUS_EXIT) from None
        raise
    preview = create_build(api, _leaf(args, "build-create", pipeline=pipeline["id"], remark=remark))
    result = {"ok": True, "code": "WHARF_BUILD_PREVIEWED", "preview": not args.execute, "outcome": "not_submitted",
              "plan": preview["plan"], "pipeline": {"id": pipeline["id"], "name": pipeline["name"]},
              "submission": None, "final": None, "verified": False, "steps": preview["steps"]}
    if not args.execute:
        return result
    try:
        submit_args = _leaf(args, "build-create", execute=True, plan=preview["plan"]["plan_id"], pipeline=pipeline["id"], remark=remark)
        submitted = submit_build(api, submit_args, preview)
    except WharfError as exc:
        failed = {k: v for k, v in exc.details.items() if k != "plan"}
        result.update(submission=dict(failed, ok=False, code=exc.code), outcome=exc.details.get("outcome", "unknown"),
                      steps=exc.details.get("steps", []), code=exc.code)
        raise fail(exc.code, str(exc), result) from None
    result.update(submission=submitted, outcome=submitted["outcome"], verified=submitted["verified"],
                  steps=submitted["steps"], code=submitted["code"])
    if submitted["outcome"] == "succeeded" and submitted.get("build_id") and args.wait:
        try:
            result["final"] = build_status(api, _namespace(args, "build-status", build_id=submitted["build_id"], wait=True))
        except WharfError as exc:
            # 构建创建已成功，但等待以失败/超时结束：保留 submission 与最后观测，非零退出。
            result["final"] = dict({k: v for k, v in exc.details.items() if k in FINAL_FIELDS}, code=exc.code)
            raise fail(exc.code, str(exc), result) from None
    return result


def ship(api, args):
    check_write_args(args)
    remark = args.remark or ("部署构建 " + str(args.build_id))
    text(remark, "--remark", 2, 200)
    preview = prepare_deploy(api, _leaf(args, "image-deploy", remark=remark))
    result = {"ok": True, "code": "WHARF_SHIP_PREVIEWED", "preview": not args.execute, "outcome": "not_submitted",
              "plan": preview["plan"], "submission": None, "instances": [], "verified": False, "steps": preview["steps"]}
    if not args.execute:
        return result
    try:
        submitted = submit_deploy(api, _leaf(args, "image-deploy", execute=True, plan=preview["plan"]["plan_id"], remark=remark),
                                  preview)
    except WharfError as exc:
        # 逐实例进度优先：读回失败也保留已返回的 deploy_id/workorder_id，再核对当前版本。
        submitted = dict(exc.details, ok=False, code=exc.code, plan=preview["plan"])
        result.update(submission={k: v for k, v in submitted.items() if k != "plan"}, outcome=exc.details.get("outcome", "unknown"),
                      steps=exc.details.get("steps", []), code=exc.code, instances=_current_versions(api, args, submitted))
        raise fail(exc.code, str(exc), result) from None
    result.update(submission=submitted, outcome=submitted["outcome"], verified=submitted["verified"], steps=submitted["steps"],
                  code="WHARF_SHIP_SUBMITTED" if submitted["outcome"] == "succeeded" else "WHARF_SHIP_INCOMPLETE",
                  instances=_current_versions(api, args, submitted))
    return result


def _current_versions(api, args, submitted):
    """'submitted' is the record read-back; 'effective' only means the target's container now carries the image."""
    image = submitted["plan"]["image"]["image"]
    application = submitted["plan"]["application"]
    try:
        resolved = resolve_application(api, None, application["business"], application["app"])
        by_instance = {s["target"]["instance"]: s["target"] for s in target_snapshots(api, resolved["application"], resolved["prefer_branches"], args.env)}
    except WharfError as exc:
        return [{"instance": s["instance"], "submitted": s["outcome"], "deployment_submitted": s["deployment_submitted"],
                 "effective": None, "current": None, "code": exc.code} for s in submitted["steps"]]
    rows = []
    for step in submitted["steps"]:
        target = next((t for t in submitted["plan"]["targets"] if t["target"]["instance"] == step["instance"]), None)
        current = by_instance.get(step["instance"])
        container = next((c for c in (current or {}).get("containers", []) if target and c["name"] == target["container"]), None)
        observed = container["image"] if container else None
        rows.append({"instance": step["instance"], "submitted": step["outcome"], "deployment_submitted": step["deployment_submitted"],
                     "effective": observed == image if observed is not None else None, "current": observed})
    return rows


def run(api, args):
    if args.command == "build":
        return build(api, args)
    return ship(api, args)
