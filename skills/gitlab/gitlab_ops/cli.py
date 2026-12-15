"""命令行入口：每个子命令返回 dict，统一以一行 JSON 输出；失败时退出码非零且 stderr 只有一行原因。"""
import argparse
import json
import sys
from pathlib import Path

from .api import Api
from .common import EXIT_CODES, Failure, clean_ref, full_sha, host, parse_remote, workspace_root
from .git import Git


class _Parser(argparse.ArgumentParser):
    """参数错误也走 JSON 契约并退出 1；argparse 默认的退出码 2 与 AUTH 冲突。"""

    def error(self, message):
        raise Failure("FAIL", f"参数错误：{message}")


def _emit(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")


def cmd_status(args, api):
    api.check_auth()
    user = api.request("GET", "user")
    return {"user": user.get("username"), "name": user.get("name"), "glab": api.version(),
            "workspace_root": str(workspace_root())}


def cmd_search(args, api):
    query = clean_ref(args.query)
    items = api.search_projects(query, group=clean_ref(args.group) if args.group else None,
                                membership=args.membership, limit=max(1, min(args.limit, 100)))
    return {"query": query, "items": items}


def cmd_repo_resolve(args, api):
    project = api.resolve(clean_ref(args.app), group=clean_ref(args.group) if args.group else None)
    return {k: project[k] for k in ("id", "path", "ssh_url", "web_url", "default_branch")}


def _resolve_base(git, base):
    for ref in (f"refs/remotes/origin/{base}", f"refs/tags/{base}", base):
        sha = git.commit_sha(ref)
        if sha:
            return sha
    raise Failure("NOT_FOUND", f"基线 {base} 在本地与 origin 中都不存在")


def _switch_branch(git, branch, default_branch, base=None):
    """返回新建分支所用的基线 SHA；分支已存在时返回 None。显式基线须是已有分支的祖先。"""
    exists = git.has_branch(f"refs/heads/{branch}") or git.has_branch(f"refs/remotes/origin/{branch}")
    if exists and base:
        base_sha = _resolve_base(git, base)
        tip = git.commit_sha(f"refs/heads/{branch}") or git.commit_sha(f"refs/remotes/origin/{branch}")
        if git.run(["merge-base", "--is-ancestor", base_sha, tip], check=False).returncode != 0:
            raise Failure("REFUSED", f"分支 {branch} 已存在且不包含基线 {base}（{base_sha[:12]}），不重建")
    if git.current_branch() == branch:
        return None
    if git.is_dirty():
        raise Failure("REFUSED", f"工作树有未提交或未跟踪的改动，不切换到 {branch}")
    if exists:
        git.run(["checkout", branch])
        return None
    if base:
        start = _resolve_base(git, base)
        git.run(["checkout", "--no-track", "-b", branch, start])
        return start
    if default_branch:
        git.run(["checkout", "-b", branch, f"origin/{default_branch}"])
        return git.commit_sha(f"refs/remotes/origin/{default_branch}")
    git.run(["checkout", "-b", branch])
    return None


def cmd_clone(args, api):
    base = clean_ref(args.base) if args.base else None
    if base and not args.branch:
        raise Failure("FAIL", "--base 只用于新建 --branch，须同时给出 --branch")
    project = api.resolve(clean_ref(args.repo))
    root = workspace_root()
    dest = Path(args.dest).expanduser().resolve() if args.dest else root / project["path"].rsplit("/", 1)[-1]
    if root not in dest.parents:
        raise Failure("FAIL", f"--dest 必须位于工作目录 {root} 之内")
    if dest.exists():
        if not (dest / ".git").exists():
            raise Failure("FAIL", f"{dest} 已存在但不是 git 仓库，不覆盖")
        git = Git(dest)
        url = git.raw_remote_url()
        remote_host, remote_path = parse_remote(url)
        if remote_host != host() or remote_path != project["path"]:
            raise Failure("FAIL", f"{dest} 的 origin（{url}）与解析结果 {project['path']} 不一致，不覆盖")
        git.run(["fetch", "origin"])
        existing = True
    else:
        dest.parent.mkdir(parents=True, exist_ok=True)
        clone_args = ["clone", *(["--branch", project["default_branch"]] if not project.get("empty_repo") else []),
                      project["ssh_url"], str(dest)]
        Git(None).run(clone_args)
        git = Git(dest)
        existing = False
    base_sha = _switch_branch(git, clean_ref(args.branch), project["default_branch"], base) if args.branch else None
    return {"path": project["path"], "default_branch": project["default_branch"], "dir": str(dest),
            "existing": existing, "branch": git.current_branch(), "head": git.head_sha(), "base_sha": base_sha}


def _project_from_repo(repo):
    """本地目录返回 (Git, origin URL, 项目路径)；否则把参数当项目路径，返回 (None, None, 路径)。"""
    path = Path(repo).expanduser().resolve()
    if not (path / ".git").exists():
        return None, None, clean_ref(repo)
    git = Git(path)
    url = git.raw_remote_url()
    remote_host, remote_path = parse_remote(url)
    if remote_host != host():
        raise Failure("FAIL", f"origin 的 host 是 {remote_host}，不是 {host()}，拒绝操作")
    return git, url, remote_path


def _local_branch(args, api, command):
    git, url, path = _project_from_repo(args.repo)
    if git is None:
        raise Failure("FAIL", f"{command} 的 --repo 必须是本地仓库目录")
    branch = clean_ref(args.branch)
    head = git.head_sha(f"refs/heads/{branch}")
    if not head:
        raise Failure("FAIL", f"本地分支 {branch} 不存在或没有提交")
    default_branch = git.default_branch_local() or api.get_project(path)["default_branch"]
    return git, url, path, branch, head, default_branch


def cmd_preview(args, api):
    git, _, path, branch, head, default_branch = _local_branch(args, api, "preview")
    git.run(["fetch", "origin", default_branch])
    return {"path": path, "branch": branch, "head": head, "default_branch": default_branch,
            **git.preview(f"refs/remotes/origin/{default_branch}", head)}


def cmd_push(args, api):
    git, url, path, branch, head, default_branch = _local_branch(args, api, "push")
    if args.expect_sha and head != full_sha(args.expect_sha, "--expect-sha"):
        raise Failure("VERSION_MISMATCH", f"HEAD {head[:12]} 与审批绑定的 {args.expect_sha[:12]} 不一致")
    if branch == default_branch and not args.allow_default_branch:
        raise Failure("REFUSED", f"{branch} 是默认分支，本人确认后才可加 --allow-default-branch")
    result = git.push(url, branch, head)
    result.update(path=path, branch=branch, head=head, idempotency_key=args.idempotency_key)
    return result


def cmd_mr_create(args, api):
    git, _, path = _project_from_repo(args.repo)
    project = api.get_project(path)
    source, target = clean_ref(args.source), clean_ref(args.target)
    opened = api.list_open_mr(project["id"], source, target)
    if opened:
        return {"path": path, "url": opened[0]["web_url"], "iid": opened[0]["iid"], "existing": True,
                "idempotency_key": args.idempotency_key}
    title = args.title or (git.log_subject(source) if git else "") or f"Merge {source} into {target}"
    description = Path(args.description_file).expanduser().read_text(encoding="utf-8") if args.description_file else ""
    mr = api.create_mr(project["id"], source, target, title, description)
    return {"path": path, "url": mr["web_url"], "iid": mr["iid"], "existing": False,
            "idempotency_key": args.idempotency_key}


def build_parser():
    parser = _Parser(prog="gitlab", description="公司 GitLab 仓库操作，stdout 输出一行 JSON")
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name, handler, **options):
        cmd = sub.add_parser(name)
        cmd.set_defaults(handler=handler)
        for flag, kwargs in options.items():
            cmd.add_argument("--" + flag.replace("_", "-"), **kwargs)
        return cmd

    add("status", cmd_status)
    add("search", cmd_search, query=dict(required=True), group=dict(), membership=dict(action="store_true"),
        limit=dict(type=int, default=20))
    add("repo-resolve", cmd_repo_resolve, app=dict(required=True), group=dict())
    add("clone", cmd_clone, repo=dict(required=True), dest=dict(), branch=dict(), base=dict())
    add("preview", cmd_preview, repo=dict(required=True), branch=dict(required=True))
    add("push", cmd_push, repo=dict(required=True), branch=dict(required=True), expect_sha=dict(),
        idempotency_key=dict(), allow_default_branch=dict(action="store_true"))
    add("mr-create", cmd_mr_create, repo=dict(required=True), source=dict(required=True),
        target=dict(required=True), title=dict(), description_file=dict(), idempotency_key=dict())
    return parser


def main(argv=None):
    api = Api()
    try:
        args = build_parser().parse_args(argv)
        _emit({"ok": True, "host": host(), **args.handler(args, api)})
        return 0
    except Failure as exc:
        _emit({"ok": False, "host": host(), "code": exc.code, "message": exc.message, **exc.details})
        sys.stderr.write(f"{exc.code}: {exc.message}\n")
        return EXIT_CODES.get(exc.code, 1)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # 未预期错误也保持 JSON 契约
        _emit({"ok": False, "host": host(), "code": "FAIL", "message": str(exc)[:300]})
        sys.stderr.write(f"FAIL: {str(exc)[:300]}\n")
        return 1
