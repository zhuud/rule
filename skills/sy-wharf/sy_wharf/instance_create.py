"""Create Wharf instances from same-environment templates, without deploying."""
import re

from .client import Yaml, dig, pages
from .common import (ID, WharfError, after_send, check_write_args, fail, snapshot_id,
                     text, unavailable, write_flags)
from .discovery import decode_instance

CREATE = "/api/dev/instance/create"
INFO = "/api/dev/instance/info"
LIST = "/api/dev/instance/list"
TASK = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,79}")
NAME = re.compile(r"[a-z][a-z0-9-]{0,48}[a-z0-9]")


def register(subs):
    cmd = subs.add_parser("instance-create", help="同环境自动选模板并新建实例，不部署", allow_abbrev=False)
    for flag in ("business", "app", "env", "instance", "remark"):
        cmd.add_argument("--" + flag, required=True)
    cmd.add_argument("--kind", required=True, choices=("cron", "consumer", "rpc", "web", "deployment"))
    cmd.add_argument("--source", help="可选：指定同环境的参考实例，默认自动匹配")
    cmd.add_argument("--cluster", help="限定参考实例的集群")
    cmd.add_argument("--namespace", help="限定参考实例的命名空间")
    cmd.add_argument("--task", help="Cron 任务名或 Consumer 消费组名")
    cmd.add_argument("--schedule", help="Cron 五段式调度，未传时继承")
    cmd.add_argument("--timeout-seconds", type=int, help="Cron 执行超时，预览默认 3600 秒，提交前必须显式确认")
    write_flags(cmd)


def _info(api, ref, env):
    data = api.get(INFO, ref)
    row = data.get("instance") if isinstance(data, dict) else None
    meta = decode_instance(row, ref, env)
    if (meta["instance"] != ref["instance"] or row.get("mp_id") or row.get("mp_zone")
            or not all(isinstance(x, str) and ID.fullmatch(x) for x in (meta["namespace"], meta["cluster"]))):
        raise WharfError("INVALID_RESPONSE", "实例环境、集群、分区或名称不符")
    return row


def _field(lines, start, key, value=None, *, insert=False):
    """Locate a direct child only. Never rewrite the rest of the source document."""
    indent = 0 if start < 0 else len(lines[start]) - len(lines[start].lstrip()) + 2
    found = []
    for index in range(start + 1, len(lines)):
        line = lines[index]
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        depth = len(line) - len(line.lstrip())
        if depth < indent:
            break
        if depth == indent and line.lstrip().startswith(key + ":"):
            found.append(index)
    if len(found) > 1 or (not found and not insert):
        raise WharfError("INVALID_RESPONSE", "模板字段缺失或重复: " + key)
    pos = found[0] if found else start + 1
    if value is not None:
        lines[pos:pos + len(found)] = [" " * indent + key + ": " + value]
    return pos


def _pod(raw, workload):
    # 只为解析跳过 initContainers 的多行脚本，发送时使用原文。
    if not isinstance(raw, str) or not raw or re.search(r"(?m)^ *(?:---|\.\.\.)|\bWHARF_ZONE\b", raw):
        raise WharfError("INVALID_RESPONSE", "预期普通单文档实例配置")
    clean = re.sub(r"(?ms)^( +)initContainers: *\n.*?(?=^\1[a-zA-Z]|\Z)", "", raw)
    tree = Yaml(clean).tree()
    if dig(tree, "kind") != workload:
        raise WharfError("INVALID_RESPONSE", "模板工作负载与实例类型不符")
    spec = dig(tree, "spec")
    job = dig(spec, "jobTemplate", "spec") if workload == "CronJob" else spec
    pod = dig(job, "template", "spec")
    containers = dig(pod, "containers")
    if not isinstance(containers, list) or len(containers) != 1 or not isinstance(containers[0], dict):
        raise WharfError("INVALID_RESPONSE", "无法唯一定位业务容器")
    return spec, job, pod, containers[0]


def _render(raw, args, workload):
    spec, job, pod, container = _pod(raw, workload)
    command = container.get("command")
    if args.kind != "deployment" and (not isinstance(command, list) or not command or not all(isinstance(v, str) for v in command)):
        raise WharfError("INVALID_RESPONSE", "缺少标准启动命令")
    lines = raw.split("\n")
    cron = args.kind == "cron"
    if args.kind != "deployment" and (command[0] != "/usr/local/bin/sy-app" or container.get("args")):
        raise WharfError("INVALID_RESPONSE", "参考实例不是标准 sy-app 业务入口")
    if cron:
        if (len(command) != 2 or not TASK.fullmatch(command[1]) or command[1] == args.task
                or spec.get("suspend") is True or spec.get("concurrencyPolicy") != "Forbid"
                or pod.get("restartPolicy") not in (None, "Never", "OnFailure")):
            raise WharfError("INVALID_RESPONSE", "请选择禁止并发且未暂停的标准 CronJob")
    elif args.kind == "consumer":
        if len(command) not in (2, 3) or command[1] != "consumer" or command[-1] == args.task:
            raise WharfError("INVALID_RESPONSE", "参考实例不是可区分的消费入口")
    elif args.kind in ("web", "rpc") and command[1:] not in ([["web"], []] if args.kind == "web" else [["rpc"]]):
        raise WharfError("INVALID_RESPONSE", "参考启动命令与服务类型不符")
    if args.task:
        root = _field(lines, -1, "spec")
        parent = _field(lines, _field(lines, root, "jobTemplate"), "spec") if cron else root
        template = _field(lines, parent, "template")
        containers = _field(lines, _field(lines, template, "spec"), "containers")
        indent = len(lines[containers]) - len(lines[containers].lstrip())
        matches = []
        for n in range(containers+1, len(lines)):
            line = lines[n]
            depth = len(line)-len(line.lstrip())
            if line.strip() and (depth < indent or (depth == indent and not line.strip().startswith("- "))):
                break
            if line.strip() == "command:" and depth == indent + 2:
                matches.append(n)
        if len(matches) != 1:
            raise WharfError("INVALID_RESPONSE", "无法定位标准主容器命令")
        pos = matches[0] + 1
        prefix = " " * (indent + 2) + "- "
        if lines[pos:pos+len(command)] != [prefix + part for part in command]:
            raise WharfError("INVALID_RESPONSE", "命令格式不支持安全替换")
        new = command[:1 if cron else 2] + [args.task]
        lines[pos:pos+len(command)] = [prefix + part for part in new]
        if cron:
            _field(lines, _field(lines, template, "spec"), "restartPolicy", "Never", insert=True)
            pod["restartPolicy"] = "Never"
            if args.schedule:
                _field(lines, root, "schedule", "'" + args.schedule + "'")
            _field(lines, parent, "activeDeadlineSeconds", str(args.timeout_seconds or 3600), insert=True)
            _field(lines, parent, "backoffLimit", "0", insert=True)
            job.update(activeDeadlineSeconds=args.timeout_seconds or 3600, backoffLimit=0)
            if args.schedule:
                spec["schedule"] = args.schedule
        container["command"] = new
    updated = "\n".join(lines)
    actual = _pod(updated, workload)[0]
    if actual != spec:
        raise WharfError("INVALID_RESPONSE", "实例变更超出命令或定时任务字段")
    return updated, spec, container

def _prepare(api, args):
    ref = {"business": args.business, "app": args.app}
    workload = "CronJob" if args.kind == "cron" else "Deployment"
    rows = pages(api.get, LIST, ref, label="实例列表")
    if not all(isinstance(r, dict) and isinstance(r.get("instance"), str) for r in rows):
        raise WharfError("INVALID_RESPONSE", "实例清单不完整")
    if any(r["instance"] == args.instance for r in rows):
        raise WharfError("INVALID_INPUT", "同应用已有同名实例，不能重复创建")
    candidates = []
    for row in rows:
        if (dig(row, "env", "name") != args.env or row.get("workload") != workload or row.get("status") != 11
                or row.get("MPId") or row.get("mp_id") or row.get("mp_zone")
                or (args.cluster and dig(row, "cluster", "cluster") != args.cluster)
                or (args.namespace and row.get("ns") != args.namespace)):
            continue
        src = row["instance"]
        if args.source and src != args.source:
            continue
        words = set(re.split("[-_.]", src.lower()))
        if not args.source and args.kind not in ("cron", "deployment") and args.kind not in words:
            continue
        canonical = src in (args.env + "-" + args.kind, args.kind + "-" + args.env)
        overlap = len(words.intersection(args.instance.lower().split("-")))
        candidates.append(((canonical, overlap, row.get("updated_at") or 0, src), row))
    for _, row in sorted(candidates, key=lambda x: x[0], reverse=True)[:8]:
        meta = decode_instance(row, ref, args.env)
        src = _info(api, dict(ref, instance=meta["instance"]), args.env)
        tpl = dig(src, "tpl", "id") or 0
        if (src["status"] != 11 or src["workload"] != workload or meta["cluster"] != src["cluster"]["cluster"]
                or meta["namespace"] != src["ns"] or type(tpl) is not int or tpl < 0):
            raise WharfError("INVALID_RESPONSE", "模板状态或环境与列表不一致")
        raw = src.get("yaml")
        try:
            updated, spec, container = _render(raw, args, workload)
            if meta["instance"] in updated:
                raise WharfError("INVALID_RESPONSE", "模板包含固定的来源实例名")
        except WharfError as exc:
            if args.source or exc.code != "INVALID_RESPONSE":
                raise
            continue
        break
    else:
        raise WharfError("INVALID_INPUT", "未找到同环境匹配模板，请核对类型、集群或指定 --source")
    body = dict(ref, instance=args.instance, env=args.env, cluster=meta["cluster"], ns=meta["namespace"],
                tpl_id=tpl, remark=args.remark, yaml=updated)
    plan = {k: v for k, v in body.items() if k != "yaml"}
    confirm = args.kind == "cron" and args.timeout_seconds is None
    plan.update(user=api.me(), source=meta["instance"], kind=args.kind, workload=workload,
                deploy=False, eligible=not confirm, source_hash=snapshot_id(raw),
                configuration_hash=snapshot_id(updated), container=container.get("name"),
                image_id=container.get("imageID") or container.get("imageId"),
                timeout_confirmation_required=confirm)
    if args.kind != "deployment":
        plan["command"] = container["command"]
    if args.kind == "cron":
        plan.update(schedule=spec["schedule"], timeout_seconds=args.timeout_seconds or 3600,
                    backoff_limit=0, restart_policy="Never", concurrency_policy=spec["concurrencyPolicy"])
    else:
        plan["replicas"] = spec.get("replicas")
    plan["plan_id"] = snapshot_id([api.origin, plan, body])
    return plan, body


def run(api, args):
    check_write_args(args)
    if (not all(ID.fullmatch(x) for x in (args.business, args.app, args.env))
            or any(x is not None and not ID.fullmatch(x) for x in (args.source, args.cluster, args.namespace))
            or not NAME.fullmatch(args.instance) or args.instance == args.source
            or len(args.app + args.instance) > 50 or not args.remark.isprintable()
            or (args.kind in ("cron", "consumer")) != (args.task is not None)
            or (args.task is not None and (not TASK.fullmatch(args.task) or args.task.lower() in ("yes", "no", "on", "off", "true", "false", "null")))
            or (args.kind != "cron" and (args.timeout_seconds is not None or args.schedule is not None))
            or (args.timeout_seconds is not None and not 0 < args.timeout_seconds < 2**63)
            or (args.schedule is not None and not re.fullmatch(r"[0-9*/,-]+(?: [0-9*/,-]+){4}", args.schedule))):
        raise WharfError("INVALID_INPUT", "环境、实例类型、名称、任务、超时或计划参数无效")
    text(args.remark, "--remark", 1, 200)
    plan, body = _prepare(api, args)
    result = dict(ok=True, code="WHARF_INSTANCE_PREVIEWED", preview=not args.execute,
                  plan=plan, outcome="not_submitted", verified=False, steps=[])
    if not args.execute:
        return result
    if not plan["eligible"]:
        raise unavailable("WHARF_INSTANCE_UNAVAILABLE", "Cron 超时须经本人确认并传入 --timeout-seconds 后重新预览", result)
    if args.plan != plan["plan_id"]:
        raise unavailable("WHARF_INSTANCE_UNAVAILABLE", "来源或计划已变化，请重新预览", result)
    step = dict(instance=args.instance, outcome="unknown", verified=False)
    result["steps"].append(step)
    try:
        api.post(CREATE, body)
    except (Exception, KeyboardInterrupt) as exc:
        raise after_send(exc, result, step, "WHARF_INSTANCE", "创建结果未知，先查实例，禁止重提") from None
    step["outcome"] = result["outcome"] = "succeeded"
    ref = {k: body[k] for k in ("business", "app", "instance")}
    try:
        created = _info(api, ref, args.env)
        if (created["cluster"]["cluster"] != body["cluster"] or created["workload"] != plan["workload"]
                or created.get("yaml") != body["yaml"] or created.get("remark") != args.remark
                or created["ns"] != body["ns"] or (dig(created, "tpl", "id") or 0) != body["tpl_id"]):
            raise ValueError()
    except (Exception, KeyboardInterrupt):
        raise fail("WHARF_INSTANCE_UNVERIFIED", "已提交但未确认配置一致，只读核对，不重放", result) from None
    step["verified"] = True
    return dict(result, code="WHARF_INSTANCE_CREATED", verified=True, status=created["status"],
                url=api.origin + "/dev/app/{business}/{app}/instance/{instance}".format(**ref))
