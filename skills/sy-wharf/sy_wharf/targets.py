"""Deployment targets (canDeploys), startup evidence and PM issue lookup; GET only."""
import re
from urllib.parse import urlencode

from .client import Yaml, dig
from .common import ID, WharfError, app_query, snapshot_id, source_flags
from .discovery import resolve_application, application_source

CAN_DEPLOYS = "/api/dev/instance/canDeploys"
ISSUES = "/api/dev/vendor/searchPmIssues"
# canDeploys 与镜像部署只解析这两种工作负载（wharf business/instance.go ParseContainersAfterCompile、SetYamlContainerImages）。
WORKLOADS = ("Deployment", "CronJob")


def register(subparsers):
    targets = subparsers.add_parser("instance-targets", help="读取可部署实例、启动入口依据、容器与审批模板")
    source_flags(targets)
    targets.add_argument("--env", help="精确环境；省略列出全部环境")
    targets.add_argument("--instance", help="可选的精确实例筛选")
    issues = subparsers.add_parser("deploy-issues", help="把 PM 事项编号或文本解析为部署事项 ID")
    issues.add_argument("--keyword", default="")
    issues.add_argument("--id", action="append", default=[], help="PM 内部数字 ID，可重复")


def _startup(container):
    command = container.get("command") if isinstance(container.get("command"), list) else []
    args = container.get("args") if isinstance(container.get("args"), list) else []
    evidence = {"role_hint": "unknown", "source": "image_entrypoint"}
    if not command or not isinstance(command[0], str):
        return evidence
    exe = command[0].rsplit("/", 1)[-1]
    if not ID.fullmatch(exe):
        return dict(evidence, source="unrecognized_command")
    evidence["executable"] = exe
    if exe in ("sh", "bash", "dash", "ash", "zsh", "env"):
        return dict(evidence, source="shell_or_wrapper")
    evidence["source"] = "command"
    if exe != "sy-app":
        return evidence
    rest = [a for a in list(command[1:]) + list(args) if isinstance(a, str)]
    if not rest:
        return dict(evidence, role_hint="default_entry", entry="default")
    if not ID.fullmatch(rest[0]):
        return evidence
    evidence["entry"] = rest[0]
    evidence["role_hint"] = "custom_entry"
    if rest[0] == "consumer":
        if len(rest) > 1 and ID.fullmatch(rest[1]):
            evidence.update(role_hint="consumer", process=rest[1])
        else:
            evidence["role_hint"] = "unknown"
    return evidence


def _workflow(raw):
    if not isinstance(raw, dict) or type(raw.get("wid")) is not int or raw["wid"] <= 0 or not isinstance(raw.get("providers"), list):
        raise WharfError("INVALID_RESPONSE", "审批模板无效或重复")
    providers, names = [], set()
    for p in raw["providers"]:
        if not isinstance(p, dict) or not ID.fullmatch(p.get("name") or "") or p["name"] in names:
            raise WharfError("INVALID_RESPONSE", "审批模板变量无效或重复")
        names.add(p["name"])
        options = p.get("options") if isinstance(p.get("options"), dict) else {}
        component = p.get("component") or ""
        supported = component in ("", "input", "instance") or (
            component == "appMember" and not options.get("multiple") and options.get("simple") in (None, True))
        providers.append({"name": p["name"], "label": p.get("label") or "", "required": bool(p.get("required")),
                          "component": component, "supported": supported})
    return {"wid": raw["wid"], "name": raw.get("name") or "", "remark": raw.get("remark") or "", "providers": providers,
            "configuration_id": snapshot_id(raw)}


def decode_target(row, prefer_branches, env, instance):
    if not isinstance(row, dict):
        raise WharfError("INVALID_RESPONSE", "部署目标无效")
    e, cluster = row.get("env"), row.get("cluster")
    name = row.get("instance")
    if (not isinstance(name, str) or not ID.fullmatch(name) or not isinstance(e, dict) or not ID.fullmatch(e.get("name") or "")
            or not isinstance(cluster, dict) or not cluster.get("cluster") or not row.get("ns") or not row.get("workload")
            or type(row.get("can_deploy")) is not bool or not isinstance(row.get("workorders"), list)
            or (row.get("MPId") not in (None, 0)) or (row.get("mp_id") not in (None, 0))
            or (env and e["name"] != env) or (instance and name != instance)):
        raise WharfError("INVALID_RESPONSE", "部署目标无效或属于不支持的 MP 实例")
    config = Yaml(row.get("yaml")).tree()
    if config.get("kind") != row["workload"]:
        raise WharfError("INVALID_RESPONSE", "部署目标 YAML 无效或属于其他工作负载")
    spec = config.get("spec") if isinstance(config.get("spec"), dict) else {}
    pod = dig(spec, "jobTemplate", "spec", "template", "spec") if config["kind"] == "CronJob" else dig(spec, "template", "spec")
    if config["kind"] not in WORKLOADS or not isinstance(pod, dict):
        raise WharfError("INVALID_RESPONSE", "不支持该部署工作负载")
    containers = pod.get("containers") if isinstance(pod.get("containers"), list) else []
    init = pod.get("initContainers") if isinstance(pod.get("initContainers"), list) else []
    images = row.get("images") if isinstance(row.get("images"), list) else []
    if not containers or len(containers) + len(init) > 128 or not images or len(images) > 128:
        raise WharfError("INVALID_RESPONSE", "部署目标没有可用的业务容器")
    by_name, business = {}, set()
    for c in containers + init:
        if not isinstance(c, dict) or not ID.fullmatch(c.get("name") or "") or c["name"] in by_name:
            raise WharfError("INVALID_RESPONSE", "容器标识无效或重复")
        by_name[c["name"]] = c
    business.update(c["name"] for c in containers)
    image_map, listed = {}, []
    for image in images:
        if not isinstance(image, dict):
            raise WharfError("INVALID_RESPONSE", "部署目标容器镜像不一致")
        c = by_name.get(image.get("container"))
        if c is None or image["container"] in image_map or not image.get("image") or (c.get("image") and c["image"] != image["image"]):
            raise WharfError("INVALID_RESPONSE", "部署目标容器镜像不一致")
        current = c.get("image") or image["image"]
        image_map[image["container"]] = current
        if image["container"] in business:
            # 字段名为 image_tag（wharf modules/dev/cs/instance.go InstanceCanDeployItemImage）。
            listed.append({"name": image["container"], "image": current, "image_tag": image.get("image_tag") or "",
                           "managed": image.get("image_tag") != "_ignore", "startup": _startup(c)})
    if len(listed) != len(containers):
        raise WharfError("INVALID_RESPONSE", "部署目标缺少业务容器镜像")
    prefer = row.get("prefer_branches") if isinstance(row.get("prefer_branches"), list) else []
    workflows, ids = [], set()
    for raw in row["workorders"]:
        flow = _workflow(raw)
        if flow["wid"] in ids:
            raise WharfError("INVALID_RESPONSE", "审批模板无效或重复")
        ids.add(flow["wid"])
        workflows.append(flow)
    return {"target": {"instance": name, "environment": e["name"], "environment_label": e.get("label") or "",
                       "cluster": cluster["cluster"], "namespace": row["ns"], "workload": row["workload"],
                       "can_deploy": row["can_deploy"], "can_not_reason": row.get("can_not_reason") or "", "last_deploy_id": (row.get("last_deploy") or {}).get("deploy_id") or 0,
                       "configuration_id": snapshot_id({"yaml": row["yaml"], "images": image_map}),
                       "prefer_branches": prefer or list(prefer_branches.get(e["name"]) or []),
                       "containers": sorted(listed, key=lambda c: c["name"]),
                       "workflows": sorted(workflows, key=lambda w: w["wid"])},
            "yaml": row["yaml"], "images": image_map}


def target_snapshots(api, application, prefer, env=None, instance=None):
    params = dict(app_query(application), only_can=0)
    if env:
        params["env"] = env
    if instance:
        params["instance"] = instance
    data = api.get(CAN_DEPLOYS, params)
    rows = data.get("instances") if isinstance(data, dict) else None
    if not isinstance(rows, list) or len(rows) > 5000:
        raise WharfError("INVALID_RESPONSE", "部署目标列表无效")
    out, seen = [], set()
    for row in rows:
        snap = decode_target(row, prefer, env, instance)
        if snap["target"]["instance"] in seen:
            raise WharfError("INVALID_RESPONSE", "部署目标重复")
        seen.add(snap["target"]["instance"])
        out.append(snap)
    return sorted(out, key=lambda s: s["target"]["instance"])


def instance_targets(api, args):
    git, business, app = application_source(args)
    resolved = resolve_application(api, git, business, app)
    for name, value in (("--env", args.env), ("--instance", args.instance)):
        if value is not None and not ID.fullmatch(value):
            raise WharfError("INVALID_INPUT", name + " 必须是精确的 Wharf 标识")
    snaps = target_snapshots(api, resolved["application"], resolved["prefer_branches"], args.env, args.instance)
    return {"ok": True, "code": "WHARF_INSTANCE_TARGETS_FETCHED", "application": resolved["application"],
            "environment": args.env, "targets": [s["target"] for s in snaps]}


def issue_ids(values, name, limit=100):
    out, seen = [], set()
    for value in values:
        parts = [p for p in value.split(",") if p] if isinstance(value, str) else None
        for part in (parts if parts is not None else [str(value)]):
            # PM ID 在服务端为 int32（wharf modules/dev/cs/vendor.go、cs/image.go PmIssues）。
            if not re.fullmatch(r"[1-9][0-9]{0,9}", part) or int(part) > 2 ** 31 - 1 or int(part) in seen:
                raise WharfError("INVALID_INPUT", name + "必须是正整数且不重复")
            seen.add(int(part))
            out.append(int(part))
    if len(out) > limit:
        raise WharfError("INVALID_INPUT", name + "最多 %d 个" % limit)
    return out


def deploy_issues(api, args):
    ids = issue_ids(args.id, "--id")
    if (not args.keyword and not ids) or (args.keyword and (len(args.keyword.encode()) > 128 or any(ord(c) < 32 for c in args.keyword))):
        raise WharfError("INVALID_INPUT", "deploy-issues 需要 --keyword 或最多 100 个正整数 --id")
    return fetch_issues(api, args.keyword, ids)


def fetch_issues(api, keyword="", ids=()):
    # 重复的 ids[] 键无法经 params 字典表达，按参考的数组形式与 keyword 一起拼入路径。
    query = ([("keyword", keyword)] if keyword else []) + [("ids[]", i) for i in ids]
    data = api.get(ISSUES + "?" + urlencode(query, safe="[]") if query else ISSUES)
    rows = data.get("issues") if isinstance(data, dict) else None
    if not isinstance(rows, list) or len(rows) > 5000:
        raise WharfError("INVALID_RESPONSE", "PM 事项列表无效")
    out, seen = [], set()
    for row in rows:
        if not isinstance(row, dict) or type(row.get("id")) is not int or row["id"] <= 0 or row["id"] in seen:
            raise WharfError("INVALID_RESPONSE", "PM 事项无效或重复")
        seen.add(row["id"])
        out.append({"id": row["id"], "code": row.get("code") or "", "summary": row.get("summary") or ""})
    return {"ok": True, "code": "WHARF_DEPLOY_ISSUES_FETCHED", "issues": out}


def run(api, args):
    if args.command == "instance-targets":
        return instance_targets(api, args)
    return deploy_issues(api, args)
