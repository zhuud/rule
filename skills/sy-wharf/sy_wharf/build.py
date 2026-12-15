"""Branch builds: options, single-page history, one-shot creation bound to a full commit SHA, and status polling."""
import re
import time

from .common import (WharfError, text, positive_id, fail, unavailable, write_flags, check_write_args, after_send, preflight,
                     app_query, snapshot_id, source_flags)
from .discovery import resolve_application, application_source, version

BRANCHES = "/api/dev/app/gitBranches"
COMMITS = "/api/dev/app/gitCommits"
PIPELINES = "/api/dev/pipeline/search"
PIPELINE = "/api/dev/pipeline/info"
LIST = "/api/dev/build/list"
CREATE = "/api/dev/build/create"
STEPS = "/api/dev/build/steps"
COMMIT = re.compile(r"^(?:[a-f0-9]{40}|[a-f0-9]{64})$")
# wharf internal/common/consts/argo-workflow.go:7-12：没有 1，6 是跳过。
LABELS = {0: "pending", 2: "running", 3: "succeeded", 4: "failed", 5: "terminated", 6: "skipped"}
UNFINISHED = (0, 2)
RECENT = 20


def register(subparsers):
    opts = subparsers.add_parser("build-options", help="读取精确分支提交与可用流水线")
    source_flags(opts, branch=True)
    listing = subparsers.add_parser("build-list", help="读取构建历史、状态与镜像产物")
    source_flags(listing)
    listing.add_argument("--page", type=int, default=1)
    listing.add_argument("--pagesize", type=int, default=20)
    listing.add_argument("--pipeline", type=int, default=0)
    listing.add_argument("--status", type=int, choices=sorted(LABELS), default=None)
    listing.add_argument("--keyword", default="")
    create = subparsers.add_parser("build-create", help="预览或按完整提交创建分支构建")
    source_flags(create, branch=True, required=True)
    create.add_argument("--pipeline", type=int, required=True)
    create.add_argument("--remark", required=True)
    write_flags(create)
    status = subparsers.add_parser("build-status", help="读取构建步骤与产物，可等待完成")
    source_flags(status)
    status.add_argument("--build-id", type=int, required=True)
    status.add_argument("--wait", action="store_true")
    status.add_argument("--timeout", default="10m")
    status.add_argument("--poll-interval", default="3s")


def valid_branch(branch):
    if (not isinstance(branch, str) or not branch or len(branch) > 255 or branch == "HEAD" or branch.startswith("-")
            or any(c in branch for c in "~^:?*[\\") or ".." in branch or "@{" in branch or branch.endswith(".")
            or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in branch)):
        return False
    return all(part and not part.startswith(".") and not part.endswith(".lock") for part in branch.split("/"))


def duration(value):
    match = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s?)?", value or "")
    if not match or not any(match.groups()) or len(value) > 16:
        raise WharfError("INVALID_INPUT", "--timeout 须形如 30s、5m 或 1h")
    seconds = int(match[1] or 0) * 3600 + int(match[2] or 0) * 60 + int(match[3] or 0)
    if not 1 <= seconds <= 24 * 3600:
        raise WharfError("INVALID_INPUT", "--timeout 须在 1s..24h 之间")
    return seconds


def wait_window(args):
    """(poll interval, timeout) in seconds; validated before any request so a bad value never follows a submission."""
    interval = duration(args.poll_interval)
    if not 1 <= interval <= 60:
        raise WharfError("INVALID_INPUT", "--poll-interval 须在 1s..1m 之间")
    return interval, duration(args.timeout)


def _image(raw):
    if not isinstance(raw, dict) or type(raw.get("id")) is not int or raw["id"] <= 0:
        raise WharfError("INVALID_RESPONSE", "Wharf 镜像产物无效")
    return {"id": raw["id"], "image": raw.get("image") or "", "hash": raw.get("hash") or "", "tag": raw.get("tag") or "",
            "version": version(raw.get("version"))}


def decode_build(row):
    if not isinstance(row, dict) or type(row.get("status")) is not int:
        raise WharfError("INVALID_RESPONSE", "Wharf 构建记录无效")
    pipeline = row.get("pipeline") if isinstance(row.get("pipeline"), dict) else {}
    creator = row.get("creator") if isinstance(row.get("creator"), dict) else {}
    images = row.get("images") if isinstance(row.get("images"), list) else []
    if (type(row.get("build_id")) is not int or row["build_id"] <= 0 or row["status"] not in LABELS
            or type(pipeline.get("pipeline_id")) is not int or pipeline["pipeline_id"] <= 0):
        raise WharfError("INVALID_RESPONSE", "Wharf 构建记录无效")
    return {"build_id": row["build_id"], "version": version(row.get("version")),
            "pipeline": {"pipeline_id": pipeline["pipeline_id"], "name": pipeline.get("name") or "", "tag": pipeline.get("tag") or ""},
            "remark": row.get("remark") or "", "creator": {"uid": creator.get("uid") or "", "name": creator.get("name") or ""},
            "created_at": row.get("created_at") or 0, "start_at": row.get("start_at") or 0, "end_at": row.get("end_at") or 0,
            "status": row["status"], "status_label": LABELS[row["status"]], "error": row.get("error") or "",
            "images": [_image(i) for i in images]}


def build_page(api, app, page=0, pagesize=0, pipeline_id=0, status=None, keyword=""):
    """One page only, as the reference does; the server's pagination is returned as-is."""
    page, pagesize = page or 1, pagesize or 20
    params = dict(app_query(app), page=page, pagesize=pagesize)
    for key, value in (("pipeline_id", pipeline_id or None), ("status", status), ("keyword", keyword or None)):
        if value is not None:
            params[key] = value
    data = api.get(LIST, params)
    rows = data.get("data") if isinstance(data, dict) else None
    if (not isinstance(data, dict) or type(data.get("page")) is not int or data["page"] != page or type(data.get("pagesize")) is not int
            or not 1 <= data["pagesize"] <= pagesize or type(data.get("total")) is not int or not 0 <= data["total"] <= 5000
            or not isinstance(rows, list) or len(rows) > data["pagesize"] or len(rows) > data["total"]):
        raise WharfError("INVALID_RESPONSE", "Wharf 构建列表分页无效")
    builds, seen = [], set()
    for row in rows:
        build = decode_build(row)
        if build["build_id"] in seen:
            raise WharfError("INVALID_RESPONSE", "Wharf 构建记录重复")
        seen.add(build["build_id"])
        builds.append(build)
    return {"page": data["page"], "pagesize": data["pagesize"], "total": data["total"], "builds": builds}


def find_build(api, app, build_id):
    positive_id(build_id, "--build-id")
    listing = build_page(api, app, pagesize=100, keyword=str(build_id))
    for build in listing["builds"]:
        if build["build_id"] == build_id:
            return build
    raise WharfError("NOT_FOUND", "Wharf 未返回该构建 ID；先用 build-list 核对")


def build_options(api, args):
    git, business, app = application_source(args)
    application = resolve_application(api, git, business, app)["application"]
    if args.branch and not valid_branch(args.branch):
        raise WharfError("INVALID_INPUT", "--branch 必须是精确的 Git 分支名")
    query = app_query(application)
    # 服务端把 keyword 原样交给 GitLab 分支搜索且只取前 20 条（wharf services/app.go GitBranches）；^…$ 锚定精确分支。
    data = api.get(BRANCHES, dict(query, keyword="^%s$" % args.branch if args.branch else ""))
    branches = data.get("branches") if isinstance(data, dict) else None
    if not isinstance(branches, list) or len(branches) > 5000:
        raise WharfError("INVALID_RESPONSE", "Wharf 分支候选无效")
    out, seen = [], set()
    for item in branches:
        commit = item.get("last_commit", {}).get("commit_id") if isinstance(item, dict) and isinstance(item.get("last_commit"), dict) else None
        name = item.get("name") if isinstance(item, dict) else None
        if not valid_branch(name) or not isinstance(commit, str) or not COMMIT.fullmatch(commit) or name in seen:
            raise WharfError("INVALID_RESPONSE", "Wharf 分支候选无效或重复")
        seen.add(name)
        if not args.branch or name == args.branch:
            out.append({"name": name, "commit_id": commit})
    if args.branch and len(out) != 1:
        raise WharfError("NOT_FOUND", "Wharf 未返回该精确分支")
    data = api.get(PIPELINES, dict(query, keyword=""))
    pipelines = data.get("pipelines") if isinstance(data, dict) else None
    if not isinstance(pipelines, list) or len(pipelines) > 5000:
        raise WharfError("INVALID_RESPONSE", "Wharf 流水线候选无效")
    listed, ids = [], set()
    for item in pipelines:
        if not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] <= 0 or item["id"] in ids:
            raise WharfError("INVALID_RESPONSE", "Wharf 流水线候选无效或重复")
        ids.add(item["id"])
        listed.append({"id": item["id"], "kind": item.get("kind") or 0, "name": item.get("name") or "",
                       "tag": item.get("tag") or "", "remark": item.get("remark") or ""})
    return {"ok": True, "code": "WHARF_BUILD_OPTIONS_FETCHED", "application": application, "branches": out, "pipelines": listed}


def build_list(api, args):
    git, business, app = application_source(args)
    application = resolve_application(api, git, business, app)["application"]
    if not 0 <= args.page <= 1000000 or not 0 <= args.pagesize <= 100 or args.pipeline < 0:
        raise WharfError("INVALID_INPUT", "构建列表分页、筛选或状态无效（状态 0..5）")
    if args.keyword and (len(args.keyword.encode()) > 128 or any(ord(c) < 32 or ord(c) == 127 for c in args.keyword)):
        raise WharfError("INVALID_INPUT", "--keyword 须为不超过 128 字节且不含控制字符的文本")
    listing = build_page(api, application, args.page, args.pagesize, args.pipeline, args.status, args.keyword)
    return dict({"ok": True, "code": "WHARF_BUILDS_FETCHED", "application": application}, **listing)


def build_plan(api, args):
    git, business, app = application_source(args)
    application = resolve_application(api, git, business, app)["application"]
    query = app_query(application)
    data = api.get(COMMITS, dict(query, branch=args.branch))
    commits = data.get("commits") if isinstance(data, dict) else None
    head = commits[0].get("commit_id") if isinstance(commits, list) and commits and isinstance(commits[0], dict) else None
    if not isinstance(head, str) or not COMMIT.fullmatch(head):
        raise WharfError("INVALID_RESPONSE", "Wharf 未返回完整的分支头提交")
    data = api.get(PIPELINE, dict(query, pipeline_id=args.pipeline))
    pipeline = data.get("pipeline") if isinstance(data, dict) else None
    if (not isinstance(pipeline, dict) or type(pipeline.get("id")) is not int or pipeline["id"] != args.pipeline
            or not isinstance(pipeline.get("yaml"), str) or not pipeline["yaml"]):
        raise WharfError("INVALID_RESPONSE", "Wharf 流水线配置无效")
    kind = pipeline.get("kind")
    params = pipeline.get("params")
    if isinstance(params, str):
        params = params.strip()
    reasons = []
    if type(kind) is not int or kind not in (0, 1):
        reasons.append("unsupported_pipeline_kind")
    if params not in (None, {}, [], "", "null", "{}", "[]"):
        reasons.append("parameterized_pipeline_not_supported")
    plan = {"application": application, "user": api.user, "version": {"branch": args.branch, "commit_id": head, "tag": ""},
            "pipeline": {"id": pipeline["id"], "kind": kind if type(kind) is int else 0, "name": pipeline.get("name") or "", "tag": pipeline.get("tag") or "",
                         "configuration_id": snapshot_id(pipeline)},
            "remark": args.remark, "auto_deploy": False, "eligible": not reasons, "reasons": reasons, "plan_id": ""}
    plan["plan_id"] = snapshot_id(plan)
    return plan


def create(api, args):
    check_write_args(args)
    if not valid_branch(args.branch):
        raise WharfError("INVALID_INPUT", "--branch 必须是精确的 Git 分支名")
    positive_id(args.pipeline, "--pipeline")
    text(args.remark, "--remark", 2, 200)
    result = {"ok": True, "code": "WHARF_BUILD_PREVIEWED", "plan": None, "preview": not args.execute, "outcome": "not_submitted",
              "build_id": None, "verified": False, "build": None, "steps": []}
    try:
        plan = build_plan(api, args)
    except Exception as exc:
        raise preflight(exc, result, "WHARF_BUILD_PREFLIGHT_FAILED") from None
    result["plan"] = plan
    if not args.execute:
        return result
    return submit(api, args, result)


def submit(api, args, preview):
    result = dict(preview, preview=False, steps=[])
    plan = result["plan"]
    if not plan["eligible"] or args.plan != plan["plan_id"]:
        raise unavailable("WHARF_BUILD_UNAVAILABLE", "计划不可执行：不可用或 plan_id 与新鲜预览不一致；未提交", result)
    try:
        current = build_plan(api, args)
        if current["plan_id"] != plan["plan_id"]:
            raise ValueError()
        query = app_query(plan["application"])
        newest = build_page(api, query, pagesize=1, pipeline_id=plan["pipeline"]["id"])["builds"]
        baseline = newest[0]["build_id"] if newest else 0
    except Exception as exc:
        raise preflight(exc, result, "WHARF_BUILD_PREFLIGHT_FAILED") from None
    step = {"instance": None, "outcome": "not_submitted", "verified": False, "deploy_id": 0}
    result["steps"].append(step)
    body = dict(app_query(plan["application"]), pipeline_id=plan["pipeline"]["id"],
                version={"branch": plan["version"]["branch"], "commit_id": plan["version"]["commit_id"], "tag": None},
                remark=plan["remark"], params={}, auto_deploy=0)
    step["outcome"] = "unknown"
    result["outcome"] = "unknown"
    try:
        api.post(CREATE, body)
    except Exception as exc:
        raise after_send(exc, result, step, "WHARF_BUILD", "提交结果未知；先用 build-list 只读核对，不重放") from None
    step["outcome"] = "succeeded"
    result["outcome"] = "succeeded"
    # 创建接口只回 {}（wharf controllers/build.go ActionCreate）；按提交前的最新 ID 之后、同版本同备注同创建者读回唯一一条。
    try:
        listing = build_page(api, query, pagesize=RECENT, pipeline_id=plan["pipeline"]["id"])
        found = [b for b in listing["builds"] if b["build_id"] > baseline and b["version"] == plan["version"]
                 and b["pipeline"]["pipeline_id"] == plan["pipeline"]["id"] and b["remark"] == plan["remark"]
                 and b["creator"]["uid"] == plan["user"]]
        if len(found) != 1:
            raise ValueError()
        build = found[0]
    except (Exception, KeyboardInterrupt):
        raise fail("WHARF_BUILD_UNVERIFIED", "Wharf 已确认创建，但未在列表中读回唯一的同一构建；用 build-list 核对，不重提", result) from None
    result["build_id"] = build["build_id"]
    step["verified"] = True
    return dict(result, code="WHARF_BUILD_SUBMITTED", verified=True, build=build)


def status(api, args):
    positive_id(args.build_id, "--build-id")
    interval, timeout = wait_window(args)
    git, business, app = application_source(args)
    application = resolve_application(api, git, business, app)["application"]
    deadline = time.monotonic() + timeout if args.wait else None
    result = {"ok": True, "code": "WHARF_BUILD_STATUS_FETCHED", "application": application, "build": None, "steps": None,
              "finished": False, "succeeded": False}
    while True:
        result["build"] = find_build(api, app_query(application), args.build_id)
        build = result["build"]
        # 只有 pending(0)/running(2) 继续等待；其余均为终态。
        result["finished"] = build["status"] not in UNFINISHED
        steps = read_steps(api, application, args.build_id)
        timelines = steps["timelines"]
        result["steps"] = {"status": steps["status"], "phase": steps.get("phase") or "", "message": steps.get("message") or "",
                           "started_at": steps.get("started_at") or 0, "finished_at": steps.get("finished_at") or 0,
                           "timelines": [{"name": t.get("name") or "", "step": t.get("step") if type(t.get("step")) is int else 0,
                                          "template": t.get("template") or "", "status": t.get("status") if type(t.get("status")) is int else 0,
                                          "message": t.get("message") or "",
                                          "started_at": t.get("started_at") or 0, "finished_at": t.get("finished_at") or 0}
                                         for t in timelines if isinstance(t, dict)]}
        result["succeeded"] = build["status"] == 3 and steps["status"] == 3
        if build["status"] == 3 and not result["succeeded"]:
            raise fail("WHARF_BUILD_STATUS_UNVERIFIED", "构建记录为成功但步骤状态不一致；不报告构建成功", result)
        result.pop("log_hint", None)
        if result["finished"] and not result["succeeded"]:
            failed = [t["name"] for t in result["steps"]["timelines"] if t["status"] == 4 and t["name"]]
            result["log_hint"] = {"command": "build-log", "build_id": args.build_id, "step": failed[0] if failed else None}
        if not args.wait or result["finished"]:
            if args.wait and not result["succeeded"]:
                raise fail("WHARF_BUILD_FAILED", "构建以失败、跳过或终止结束", result)
            return result
        if time.monotonic() + interval > deadline:
            raise fail("WHARF_BUILD_WAIT_INCOMPLETE", "等待超时，保留最后观测状态", result)
        time.sleep(min(interval, max(0.0, deadline - time.monotonic())))


def read_steps(api, application, build_id):
    # last_status=-1 让服务端直接返回库中快照，不做 10s 长轮询（wharf services/build.go Steps）。
    data = api.get(STEPS, dict(app_query(application), build_id=build_id, last_status=-1))
    steps = data.get("steps") if isinstance(data, dict) else None
    timelines = steps.get("timelines") if isinstance(steps, dict) else None
    if (not isinstance(steps, dict) or type(steps.get("status")) is not int or steps["status"] not in LABELS
            or not isinstance(timelines, list) or len(timelines) > 1000):
        raise WharfError("INVALID_RESPONSE", "Wharf 构建步骤无效")
    return steps


def run(api, args):
    if args.command == "build-options":
        return build_options(api, args)
    if args.command == "build-list":
        return build_list(api, args)
    if args.command == "build-create":
        return create(api, args)
    return status(api, args)
