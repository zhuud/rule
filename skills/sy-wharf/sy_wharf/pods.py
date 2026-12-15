"""Instance configuration and Pod snapshot; GET only, never scaling, restart or exec."""
import datetime

from .client import Yaml, dig, url_target
from .common import ID, WharfError
from .discovery import version

LABELS = {"wharf.soyoung.com/app": "app", "wharf.soyoung.com/instance": "instance"}
STATES = ("waiting", "running", "terminated")


def register(subparsers):
    cmd = subparsers.add_parser("instance-pods", help="读取实例副本、Pod 与容器状态、资源和事件")
    cmd.add_argument("--url", help="精确 Wharf 实例页面 URL（可带 active=pods）")
    cmd.add_argument("--business", help="Wharf 业务标识")
    cmd.add_argument("--app", help="Wharf 应用标识")
    cmd.add_argument("--instance", help="Wharf 实例标识")
    cmd.add_argument("--full", action="store_true", help="输出 conditions、events、init 容器与资源配置")


def target(args):
    if args.url is not None:
        if args.business is not None or args.app is not None or args.instance is not None:
            raise WharfError("INVALID_INPUT", "--url 与 --business/--app/--instance 只能选一种")
        return url_target(args.url)
    parts = (args.business, args.app, args.instance)
    if any(p is None for p in parts) or any(not ID.fullmatch(p) for p in parts):
        raise WharfError("INVALID_INPUT", "需要 --url 或有效的 --business、--app 与 --instance")
    return {"business": parts[0], "app": parts[1], "instance": parts[2]}


def _obj(value, code="INVALID_RESPONSE", message="Wharf 响应结构无效"):
    if not isinstance(value, dict):
        raise WharfError(code, message)
    return value


def _opt_int(value):
    if value is None:
        return None
    if type(value) is not int or value < 0:
        raise WharfError("INVALID_RESPONSE", "Wharf 副本配置无效")
    return value


def _string(value, name, *, required=True):
    if value is None and not required:
        return ""
    if not isinstance(value, str) or len(value) > 4096 or not value.isprintable():
        raise WharfError("INVALID_RESPONSE", "Wharf " + name + " 无效")
    return value


def _opt_bool(value):
    if value is not None and type(value) is not bool:
        raise WharfError("INVALID_RESPONSE", "Wharf 就绪状态无效")
    return value


def _state(value):
    value = _obj(value, message="Wharf 容器状态无效")
    present = [k for k in STATES if value.get(k) is not None]
    if len(present) > 1:
        raise WharfError("INVALID_RESPONSE", "Wharf 容器状态无效")
    out = {}
    for key in present:
        body = _obj(value[key], message="Wharf 容器状态无效")
        item = {}
        for field in ("reason", "message", "startedAt", "finishedAt"):
            if body.get(field) not in (None, ""):
                item[field] = _string(body[field], "容器状态字段")
        if key == "terminated":
            if type(body.get("exitCode")) is not int:
                raise WharfError("INVALID_RESPONSE", "Wharf 容器终止状态无效")
            item["exitCode"] = body["exitCode"]
            if type(body.get("signal")) is int:
                item["signal"] = body["signal"]
        out[key] = item
    return out


def _quantities(value):
    value = _obj(value, message="Wharf 资源配置无效") if value is not None else {}
    out = {}
    for key in ("cpu", "memory"):
        if value.get(key) not in (None, ""):
            out[key] = _string(value[key], "资源数量")
    return out


def _resources(spec):
    value = spec.get("resources")
    value = _obj(value, message="Wharf 资源配置无效") if value is not None else {}
    return {"requests": _quantities(value.get("requests")), "limits": _quantities(value.get("limits"))}


def _containers(specs, statuses):
    if specs is None:
        specs = []
    if statuses is None:
        statuses = []
    if not isinstance(specs, list) or not isinstance(statuses, list):
        raise WharfError("INVALID_RESPONSE", "Wharf 容器列表无效")
    by_name = {}
    for status in statuses:
        status = _obj(status, message="Wharf 容器状态无效")
        name = status.get("name")
        if not isinstance(name, str) or not name or name in by_name or _opt_int(status.get("restartCount")) is None:
            raise WharfError("INVALID_RESPONSE", "Wharf 容器状态无效或重复")
        by_name[name] = status
    out = []
    for spec in specs:
        spec = _obj(spec, message="Wharf 容器配置无效")
        name = spec.get("name")
        if not isinstance(name, str) or not name or any(c["name"] == name for c in out):
            raise WharfError("INVALID_RESPONSE", "Wharf 容器配置无效或重复")
        status = by_name.pop(name, {})
        image = status.get("image") or spec.get("image") or ""
        out.append({"name": name, "image": _string(image, "容器镜像"), "ready": _opt_bool(status.get("ready")),
                    "started": _opt_bool(status.get("started")), "restart_count": _opt_int(status.get("restartCount")),
                    "state": _state(status.get("state")), "last_state": _state(status.get("lastState")),
                    "resources": _resources(spec)})
    if by_name:
        raise WharfError("INVALID_RESPONSE", "Wharf 容器状态与 Pod 配置不一致")
    return out


def _conditions(value):
    value = value if isinstance(value, list) else []
    out, seen = [], set()
    for item in value:
        item = _obj(item, message="Wharf Pod 条件无效")
        kind, status = item.get("type"), item.get("status")
        if not isinstance(kind, str) or not kind or kind in seen or status not in ("True", "False", "Unknown"):
            raise WharfError("INVALID_RESPONSE", "Wharf Pod 条件无效")
        seen.add(kind)
        out.append({"type": kind, "status": status, **{k: _string(item[k], "Pod 条件") for k in ("reason", "message") if item.get(k)}})
    return out


def _events(value):
    value = value if isinstance(value, list) else []
    out = []
    for item in value:
        item = _obj(item, message="Wharf Pod 事件无效")
        source = _obj(item.get("source"), message="Wharf Pod 事件无效")
        if type(item.get("created_at")) is not int:
            raise WharfError("INVALID_RESPONSE", "Wharf Pod 事件无效")
        out.append({"type": _string(item.get("type"), "事件类型"), "reason": _string(item.get("reason"), "事件原因"),
                    "message": _string(item.get("message"), "事件消息", required=False), "created_at": item["created_at"],
                    "source": {"component": _string(source.get("component"), "事件来源", required=False)}})
    return out


def decode_instance_runtime(data, ref):
    data = _obj(data)
    wire = _obj(data.get("instance"), message="Wharf 实例响应无效")
    env, cluster = _obj(wire.get("env"), message="Wharf 实例响应无效"), _obj(wire.get("cluster"), message="Wharf 实例响应无效")
    if wire.get("instance") != ref["instance"] or not wire.get("ns") or not cluster.get("cluster") or not env.get("name") \
            or type(wire.get("status")) is not int:
        raise WharfError("INVALID_RESPONSE", "Wharf 实例标识或上下文无效")
    config = Yaml(wire.get("yaml")).tree()
    spec = dig(config, "spec")
    if not isinstance(spec, dict) or not config.get("kind"):
        raise WharfError("INVALID_RESPONSE", "Wharf 实例配置无效")
    replicas, hpa = _opt_int(spec.get("replicas")), spec.get("HPA")
    autoscaling = None
    if hpa is not None:
        hpa = _obj(hpa, message="Wharf HPA 配置无效")
        low, high = _opt_int(hpa.get("replicasMin")), _opt_int(hpa.get("replicasMax"))
        if low is not None and high is not None and low > high:
            raise WharfError("INVALID_RESPONSE", "Wharf HPA 配置无效")
        metrics = hpa.get("metrics") if isinstance(hpa.get("metrics"), list) else []
        autoscaling = {"enabled": _opt_bool(hpa.get("enabled")), "min_replicas": low, "max_replicas": high, "metrics": [
            {"metric": _string(_obj(m, message="Wharf HPA 指标无效").get("metric"), "HPA 指标"),
             "value": _opt_int(_obj(m, message="Wharf HPA 指标无效").get("value"))} for m in metrics]}
    image = _obj(wire.get("image"), message="Wharf 实例响应无效")
    return {"business": ref["business"], "app": ref["app"], "instance": wire["instance"], "environment": env["name"],
            "environment_label": env.get("label") or "", "cluster": cluster["cluster"], "cluster_label": cluster.get("name") or "",
            "namespace": wire["ns"], "workload": _string(wire.get("workload"), "workload"), "status": wire["status"],
            "version": version(image.get("version")), "configured_replicas": replicas, "autoscaling": autoscaling}


def decode_pod(row, instance):
    row = _obj(row)
    if not isinstance(row.get("pod"), str) or not row["pod"] or row.get("namespace") != instance["namespace"]:
        raise WharfError("INVALID_RESPONSE", "Wharf Pod 标识或响应无效")
    config = Yaml(row.get("yaml")).tree()
    meta, spec, status = dig(config, "metadata"), dig(config, "spec"), dig(config, "status")
    if (config.get("kind") != "Pod" or not isinstance(meta, dict) or meta.get("name") != row["pod"]
            or meta.get("namespace") != row["namespace"] or not isinstance(spec, dict) or not spec.get("containers")
            or not isinstance(status, dict)):
        raise WharfError("INVALID_RESPONSE", "Wharf Pod 配置或标识无效")
    labels = meta.get("labels") if isinstance(meta.get("labels"), dict) else {}
    for label, expected in LABELS.items():
        if labels.get(label) not in (None, "") and labels[label] != instance[expected]:
            raise WharfError("INVALID_RESPONSE", "Wharf Pod 不属于请求的实例")
    containers = _containers(spec.get("containers"), row.get("containers"))
    init = _containers(spec.get("initContainers"), row.get("init_containers"))
    pod = {"pod": row["pod"], "ip": _string(row.get("ip"), "Pod IP", required=False), "namespace": row["namespace"],
           "node": _string(row.get("node"), "节点", required=False), "node_ip": _string(row.get("node_ip"), "节点 IP", required=False),
           "phase": row.get("phase") or "Unknown", "display_status": row.get("phase") or "Unknown", "ready": None,
           "containers_ready": None, "ready_containers": 0, "total_containers": len(containers), "restart_count": 0,
           "init_restart_count": 0, "started_at": row.get("started_at") if type(row.get("started_at")) is int else 0,
           "conditions": _conditions(status.get("conditions")), "containers": containers, "init_containers": init,
           "events": _events(row.get("events"))}
    if not isinstance(pod["phase"], str):
        raise WharfError("INVALID_RESPONSE", "Wharf Pod 阶段无效")
    deletion = meta.get("deletionTimestamp")
    if deletion in (None, "") and type(row.get("deleted_at")) is int and row["deleted_at"] > 0:
        deletion = datetime.datetime.fromtimestamp(row["deleted_at"], datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if deletion not in (None, ""):
        pod["deletion_timestamp"] = deletion
    if pod.get("deletion_timestamp"):
        pod["display_status"] = "Terminating"
    elif pod["events"] and pod["events"][0]["type"] == "Warning" and pod["events"][0]["reason"]:
        pod["display_status"] = pod["events"][0]["reason"]
    for condition in pod["conditions"]:
        if condition["type"] == "Ready" and condition["status"] != "Unknown":
            pod["ready"] = condition["status"] == "True"
    all_ready, some_not = True, False
    for container in containers:
        if container["ready"] is None:
            all_ready = False
        elif container["ready"]:
            pod["ready_containers"] += 1
        else:
            all_ready, some_not = False, True
        pod["restart_count"] += container["restart_count"] or 0
    if all_ready or some_not:
        pod["containers_ready"] = all_ready
    for container in init:
        pod["init_restart_count"] += container["restart_count"] or 0
    return pod


def summarize(pods):
    keys = ("total", "running", "pending", "failed", "succeeded", "unknown", "terminating", "ready", "readiness_unknown",
            "running_with_all_containers_ready", "restart_count", "init_restart_count", "warning_events")
    summary = dict.fromkeys(keys, 0)
    summary["total"] = len(pods)
    for pod in pods:
        phase = pod["phase"].lower() if pod["phase"] in ("Running", "Pending", "Failed", "Succeeded") else "unknown"
        summary[phase] += 1
        if pod.get("deletion_timestamp"):
            summary["terminating"] += 1
        else:
            if pod["ready"] is None:
                summary["readiness_unknown"] += 1
            elif pod["ready"]:
                summary["ready"] += 1
            if pod["phase"] == "Running" and pod["containers_ready"]:
                summary["running_with_all_containers_ready"] += 1
        summary["restart_count"] += pod["restart_count"]
        summary["init_restart_count"] += pod["init_restart_count"]
        summary["warning_events"] += sum(1 for e in pod["events"] if e["type"] == "Warning")
    return summary


def instance_pods(api, args):
    ref = target(args)
    params = {"business": ref["business"], "app": ref["app"], "instance": ref["instance"]}
    instance = decode_instance_runtime(api.get("/api/dev/instance/info", params), ref)
    data = _obj(api.get("/api/dev/instance/pods", params))
    if not isinstance(data.get("pods"), list) or data.get("cluster") != instance["cluster"] or data.get("ns") != instance["namespace"]:
        raise WharfError("INVALID_RESPONSE", "Wharf Pod 列表无效或与实例上下文不一致")
    pods, seen = [], set()
    for row in data["pods"]:
        pod = decode_pod(row, instance)
        if pod["pod"] in seen:
            raise WharfError("INVALID_RESPONSE", "Wharf Pod 列表含重复 Pod")
        seen.add(pod["pod"])
        pods.append(pod)
    pods.sort(key=lambda p: (-p["started_at"], p["pod"]))
    summary = summarize(pods)
    if not getattr(args, "full", False):
        pods = [brief(p) for p in pods]
    return {"ok": True, "code": "WHARF_INSTANCE_PODS_FETCHED", "instance": instance, "summary": summary, "pods": pods,
            "fetched_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


def brief(pod):
    """Default output: phase, readiness, restarts and per-container readiness only; --full restores the rest."""
    return {"pod": pod["pod"], "phase": pod["phase"], "display_status": pod["display_status"], "ready": pod["ready"],
            "containers_ready": pod["containers_ready"], "restart_count": pod["restart_count"],
            "containers": [{"name": c["name"], "ready": c["ready"]} for c in pod["containers"]],
            **({"deletion_timestamp": pod["deletion_timestamp"]} if pod.get("deletion_timestamp") else {})}
