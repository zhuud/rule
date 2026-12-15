"""Repository identity normalisation, application resolution and instance discovery."""
import datetime
import re
import subprocess
from urllib.parse import urlsplit

from .client import pages
from .common import ID, WharfError

SCP = re.compile(r"^(?:[^@\s/:]+@)?([A-Za-z0-9.-]+):(.+)$")
MAX_APPS = 20


def repository_identity(raw):
    invalid = WharfError("INVALID_INPUT", "Git 仓库地址须为含主机和仓库路径的 HTTPS、HTTP、SSH 或 scp 风格地址")
    if not isinstance(raw, str) or not raw or len(raw) > 2048 or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in raw):
        raise invalid
    if "://" not in raw:
        match = SCP.fullmatch(raw)
        if not match:
            raise invalid
        raw = "ssh://" + match[1] + "/" + match[2]
    try:
        parts = urlsplit(raw)
        host = parts.hostname or ""
        port = parts.port
    except ValueError:
        raise invalid from None
    # 只比较仓库身份： userinfo 不进入结果，默认端口归一化。
    if (not host or "#" in raw or parts.query or parts.fragment or "?" in raw
            or parts.scheme not in ("https", "http", "ssh")):
        raise invalid
    default = {"https": 443, "http": 80, "ssh": 22}[parts.scheme]
    if port is not None and port != default:
        host = host.lower() + ":" + str(port)
    repo = parts.path.strip("/")
    if repo.endswith(".git"):
        repo = repo[:-4]
    seg = repo.strip("/").split("/")
    if len(seg) < 2 or any(not ID.fullmatch(s) for s in seg):
        raise invalid
    return host.lower() + "/" + "/".join(seg)


def local_git_remote(directory, remote="origin"):
    if (not isinstance(directory, str) or not directory.strip() or not isinstance(remote, str) or not remote
            or remote.startswith("-") or any(c in directory + remote for c in "\x00\r\n")):
        raise WharfError("INVALID_INPUT", "仓库目录和 remote 名称必须有效")
    try:
        done = subprocess.run(["git", "-C", directory, "remote", "get-url", "--", remote], capture_output=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        raise WharfError("INVALID_INPUT", "无法读取所选 Git remote；核对 --repo 与 --remote") from None
    raw = done.stdout
    if done.returncode != 0 or len(raw) > 16 << 10:
        raise WharfError("INVALID_INPUT", "无法读取所选 Git remote；核对 --repo 与 --remote")
    raw = raw.decode("utf-8", "replace").rstrip("\n").rstrip("\r")
    if not raw or "\n" in raw or "\r" in raw:
        raise WharfError("INVALID_INPUT", "所选 Git remote 必须解析为唯一的仓库地址")
    return raw


def version(value):
    if not isinstance(value, dict):
        return {"branch": "", "commit_id": "", "tag": ""}
    out = {"branch": value.get("branch") or "", "commit_id": value.get("commit_id") or "", "tag": value.get("tag") or ""}
    if any(not isinstance(v, str) or len(v) > 255 for v in out.values()):
        raise WharfError("INVALID_RESPONSE", "Wharf 版本信息无效")
    return out


def decode_application(row):
    if not isinstance(row, dict):
        raise WharfError("INVALID_RESPONSE", "Wharf 应用记录无效")
    app, business = row.get("uuid"), row.get("business")
    business_id = business.get("uuid") if isinstance(business, dict) else None
    if not isinstance(app, str) or not ID.fullmatch(app) or not isinstance(business_id, str) or not ID.fullmatch(business_id):
        raise WharfError("INVALID_RESPONSE", "Wharf 应用标识无效")
    repository = ""
    for raw in (row.get("gitrepo_http"), row.get("gitrepo")):
        if raw in (None, ""):
            continue
        identity = repository_identity(raw)
        if repository and repository != identity:
            raise WharfError("INVALID_RESPONSE", "Wharf 应用的两个仓库地址不一致")
        repository = identity
    return {"business": business_id, "business_label": (business.get("name") or "") if isinstance(business, dict) else "",
            "app": app, "name": row.get("name") or "", "repository": repository, "instances": []}


def decode_instance(row, app, environment):
    if not isinstance(row, dict):
        raise WharfError("INVALID_RESPONSE", "Wharf 实例记录无效")
    env, cluster = row.get("env"), row.get("cluster")
    name = row.get("instance")
    if (not isinstance(name, str) or not ID.fullmatch(name) or not isinstance(env, dict) or not ID.fullmatch(env.get("name") or "")
            or not isinstance(cluster, dict) or not cluster.get("cluster") or not row.get("ns") or not row.get("workload")
            or type(row.get("status")) is not int or (environment and env["name"] != environment)
            or (row.get("MPId") is not None and row["MPId"] != 0)):
        raise WharfError("INVALID_RESPONSE", "Wharf 实例上下文无效或属于不支持的 MP 实例")
    return {"instance": name, "environment": env["name"], "environment_label": env.get("label") or "",
            "cluster": cluster["cluster"], "cluster_label": cluster.get("name") or "", "namespace": row["ns"],
            "workload": row["workload"], "status": row["status"], "version": version(row.get("version")),
            "updated_at": row.get("updated_at") or 0, "pods_url": ""}


def matching_applications(api, repository, keyword):
    rows = pages(api.get, "/api/dev/app/list", {"keyword": keyword}, label="应用列表")
    apps, seen = [], set()
    for row in rows:
        app = decode_application(row)
        key = app["business"] + "/" + app["app"]
        if key in seen:
            raise WharfError("INVALID_RESPONSE", "Wharf 应用列表含重复应用")
        seen.add(key)
        if not repository or app["repository"] == repository:
            apps.append(app)
    if len(apps) > MAX_APPS:
        raise WharfError("LIMIT_EXCEEDED", "匹配到超过 20 个 Wharf 应用；缩小关键词")
    return apps


def application_source(args):
    """Resolve --repo/--git-url or --business/--app into (git_url, business, app); never fetches."""
    repo, git, business, app = args.repo, args.git_url, args.business, args.app
    if repo and git or args.remote != "origin" and (git or not repo and business):
        raise WharfError("INVALID_INPUT", "--repo 与 --git-url 只能选一个；--remote 只用于本地仓库")
    if (business is None) != (app is None):
        raise WharfError("INVALID_INPUT", "--business 与 --app 必须同时提供")
    if business is not None and (not ID.fullmatch(business) or not ID.fullmatch(app)):
        raise WharfError("INVALID_INPUT", "--business 与 --app 必须是精确的 Wharf 标识")
    if git is not None and not git:
        raise WharfError("INVALID_INPUT", "--git-url 不能为空")
    if repo or (not git and business is None):
        git = local_git_remote(repo or ".", args.remote)
    if git is None and business is None:
        raise WharfError("INVALID_INPUT", "需要 Git 仓库或显式 --business 与 --app")
    return git, business, app


def resolve_application(api, git_url, business, app):
    repository = ""
    if git_url:
        repository = repository_identity(git_url)
        matches = [a for a in matching_applications(api, repository, repository.rsplit("/", 1)[1])
                   if business is None or (a["business"], a["app"]) == (business, app)]
        if len(matches) != 1:
            raise WharfError("AMBIGUOUS", "仓库必须精确匹配一个 Wharf 应用；先 locate 再用 --business 与 --app 选择")
        business, app = matches[0]["business"], matches[0]["app"]
    data = api.get("/api/dev/app/info", {"business": business, "app": app})
    wire = data.get("app") if isinstance(data, dict) else None
    config = wire.get("config") if isinstance(wire, dict) else None
    if (not isinstance(wire, dict) or wire.get("uuid") != app or not isinstance(wire.get("business"), dict)
            or wire["business"].get("uuid") != business or not isinstance(config, dict)):
        raise WharfError("INVALID_RESPONSE", "Wharf 应用标识已变化或信息不完整")
    observed = repository_identity((wire.get("gitrepo") or {}).get("repo_src") if isinstance(wire.get("gitrepo"), dict) else None)
    if repository and observed != repository:
        raise WharfError("INVALID_RESPONSE", "Wharf 应用仓库与所选仓库不一致")
    prefer = config.get("instance_prefer_branches")
    return {"application": {"business": business, "app": app, "name": wire.get("name") or "", "repository": observed},
            "prefer_branches": prefer if isinstance(prefer, dict) else {}}


def locate(api, args):
    sources = [s for s in (args.repo, args.git_url, args.keyword) if s is not None]
    if len(sources) > 1 or (args.remote != "origin" and (args.git_url is not None or args.keyword is not None)):
        raise WharfError("INVALID_INPUT", "--repo、--git-url、--keyword 只能选一个；--remote 只用于本地仓库")
    if (args.git_url is not None and not args.git_url) or (args.keyword is not None and not args.keyword):
        raise WharfError("INVALID_INPUT", "--git-url 与 --keyword 提供时不能为空")
    if args.keyword is not None and (not args.keyword.strip() or len(args.keyword.encode()) > 128
                                     or any(ord(c) < 32 or ord(c) == 127 for c in args.keyword)):
        raise WharfError("INVALID_INPUT", "--keyword 须为 1..128 字节的非空白文本且不含控制字符")
    if args.env is not None and not ID.fullmatch(args.env):
        raise WharfError("INVALID_INPUT", "--env 必须是精确的 Wharf 环境标识")
    if args.repo or (args.git_url is None and args.keyword is None):
        git = local_git_remote(args.repo or ".", args.remote)
    else:
        git = args.git_url
    keyword = args.keyword
    repository = ""
    if git:
        repository = repository_identity(git)
        keyword = repository.rsplit("/", 1)[1]
    apps = matching_applications(api, repository, keyword)
    for app in apps:
        params = {"business": app["business"], "app": app["app"]}
        if args.env:
            params["env"] = args.env
        for row in pages(api.get, "/api/dev/instance/list", params, label="实例列表"):
            instance = decode_instance(row, app, args.env)
            instance["pods_url"] = api.origin + "/dev/app/%s/%s/instance/%s?active=pods" % (
                app["business"], app["app"], instance["instance"])
            app["instances"].append(instance)
        app["instances"].sort(key=lambda i: (i["environment"], i["instance"]))
    apps.sort(key=lambda a: (a["business"], a["app"]))
    return {"ok": True, "code": "WHARF_LOCATED", "match": "repository" if repository else "keyword",
            "repository": repository, "keyword": keyword, "environment": args.env, "applications": apps,
            "fetched_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
