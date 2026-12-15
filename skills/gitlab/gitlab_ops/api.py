"""经 glab 调用 GitLab REST API。凭据由 glab 的钥匙串、配置或 GITLAB_TOKEN 提供，不经参数。"""
import json
import re
import subprocess
from urllib.parse import quote

from .common import Failure, find_tool, host, timeout


def normalize(project):
    return {"id": project.get("id"), "path": project.get("path_with_namespace"), "name": project.get("name"),
            "ssh_url": project.get("ssh_url_to_repo"), "web_url": project.get("web_url"),
            "default_branch": project.get("default_branch"),
            "last_activity_at": project.get("last_activity_at")}


class Api:
    def __init__(self, runner=None):
        self._runner = runner

    def _exec(self, argv):
        if self._runner:
            return self._runner(argv)
        glab = find_tool("glab")
        if not glab:
            raise Failure("AUTH", f"未找到 glab：brew install glab 后执行 glab auth login --hostname {host()}")
        try:
            done = subprocess.run([glab, *argv], capture_output=True, text=True,
                                  timeout=timeout("GITLAB_API_TIMEOUT", 30))
        except subprocess.TimeoutExpired:
            raise Failure("FAIL", "GitLab API 超时，检查内网或 VPN") from None
        return done.returncode, done.stdout, done.stderr

    def check_auth(self):
        rc, _, err = self._exec(["auth", "status", "--hostname", host()])
        if rc != 0:
            raise Failure("AUTH", f"glab 未登录 {host()}：执行 glab auth login --hostname {host()}")

    def version(self):
        rc, out, _ = self._exec(["--version"])
        return out.strip().splitlines()[0] if rc == 0 and out.strip() else ""

    def request(self, method, path, fields=None):
        argv = ["api"]
        if method != "GET":
            argv += ["--method", method]
        argv.append(path)
        for key, value in (fields or {}).items():
            argv += ["-f", f"{key}={value}"]
        rc, out, err = self._exec(argv)
        if rc != 0:
            text = (err or out).strip()
            if re.search(r"\b40[13]\b|[Uu]nauthorized|[Ff]orbidden", text):
                raise Failure("AUTH", "GitLab 拒绝访问（401/403）：重新 glab auth login 或检查令牌作用域")
            if re.search(r"\b404\b|[Nn]ot [Ff]ound", text):
                raise Failure("NOT_FOUND", "GitLab 返回 404：仓库不存在或无权限")
            raise Failure("FAIL", "GitLab API 失败：" + text[-300:])
        try:
            return json.loads(out) if out.strip() else {}
        except json.JSONDecodeError:
            raise Failure("FAIL", "GitLab API 返回非 JSON：" + out[-300:]) from None

    def search_projects(self, query, group=None, membership=False, limit=20):
        params = f"search={quote(query, safe='')}&simple=true&order_by=last_activity_at&per_page={limit}"
        if membership:
            params += "&membership=true"
        path = f"groups/{quote(group, safe='')}/projects?{params}" if group else f"projects?{params}"
        return [normalize(p) for p in self.request("GET", path)]

    def get_project(self, path):
        project = self.request("GET", f"projects/{quote(path, safe='')}")
        return dict(normalize(project), empty_repo=bool(project.get("empty_repo")))

    def resolve(self, app, group=None):
        try:
            return self.get_project(app)
        except Failure as exc:
            if exc.code != "NOT_FOUND":
                raise
        items = self.search_projects(app, group=group, limit=100)
        base = app.rsplit("/", 1)[-1].lower()
        exact = [p for p in items if (p["path"] or "").lower() == app.lower()]
        if not exact:
            exact = [p for p in items if (p["path"] or "").rsplit("/", 1)[-1].lower() == base]
        if len(exact) > 1:
            raise Failure("AMBIGUOUS", f"{app} 匹配多个仓库",
                          candidates=[{k: p[k] for k in ("path", "ssh_url", "last_activity_at")} for p in exact])
        if not exact:
            raise Failure("NOT_FOUND", f"没有找到仓库 {app}")
        return exact[0]

    def list_open_mr(self, project_id, source, target):
        path = (f"projects/{project_id}/merge_requests?state=opened"
                f"&source_branch={quote(source, safe='')}&target_branch={quote(target, safe='')}")
        return self.request("GET", path)

    def create_mr(self, project_id, source, target, title, description):
        return self.request("POST", f"projects/{project_id}/merge_requests",
                            {"source_branch": source, "target_branch": target,
                             "title": title, "description": description})
