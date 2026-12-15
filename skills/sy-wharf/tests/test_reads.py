"""Loopback fake Wharf and fake sy_sso.auth shared by the test modules; read-side commands. No real domains, no credentials."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

SKILLS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SKILLS / "sy-wharf"))

COMMIT = "a" * 40
DIGEST = "sha256:" + "b" * 64
PRIVATE = "fixture-private-response-never-output"
POD_YAML = """kind: Pod
metadata:
  name: app-test-rpc-748cd4798-x2gl2
  namespace: go-rpc
  labels:
    wharf.soyoung.com/app: app
    wharf.soyoung.com/instance: test-rpc
spec:
  containers:
  - name: go-rpc
    image: registry.example.invalid/grp/repo:master-aaaa
    resources:
      requests:
        cpu: 200m
        memory: 512Mi
      limits:
        cpu: '2'
        memory: 2Gi
status:
  conditions:
  - type: Ready
    status: "True"
"""
INSTANCE_YAML = """kind: Deployment
spec:
  replicas: 4
  HPA:
    enabled: true
    replicasMin: 2
    replicasMax: 8
"""
TARGET_YAML = """kind: Deployment
spec:
  template:
    spec:
      containers:
      - name: go-rpc
        image: registry.example.invalid/grp/repo:master-old
        command:
        - sy-app
      initContainers:
      - name: init
        image: busybox
"""
INFRA_TOKEN = "fixture-infra-token"
FAKE_COMMON = "class Failure(Exception):\n    def __init__(self, code):\n        super().__init__(code)\n        self.code = code\n"
# Mirrors the bridge contract in skills/sy-sso/reference.md so the package runs before and after the real bridge lands.
FAKE_BRIDGE = r"""
import importlib
import json
import os
import re
import sys
import time
from pathlib import Path

from .common import Failure

EXIT_CODES = {"INVALID_INPUT": 2, "AUTH_REQUIRED": 2, "AUTH_TIMEOUT": 3, "CONFIG_ERROR": 2, "DEPENDENCY_MISSING": 2,
              "UNSUPPORTED": 4, "UNSUPPORTED_EVENT": 4, "CANCELED": 130}


def load_sso():
    import sy_sso
    import sy_sso.auth  # noqa: F401
    return sy_sso


def state_dir(name):
    if not isinstance(name, str) or not name or "/" in name or name in (".", ".."):
        raise Failure("LOCAL_ERROR")
    path = Path.home() / ".local/state" / name
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    info = path.lstat()
    if path.is_symlink() or not path.is_dir() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise Failure("LOCAL_ERROR")
    return path


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def redact(value, secrets=()):
    def walk(item):
        if isinstance(item, dict):
            return {k: walk(v) for k, v in item.items()}
        if isinstance(item, list):
            return [walk(v) for v in item]
        if isinstance(item, str):
            for secret in sorted((s for s in secrets if s), key=lambda v: (-len(v), v)):
                item = item.replace(secret, "[redacted]")
        return item
    return walk(value)


def output(result, *, secrets=()):
    return encode(redact(result, secrets=secrets))


class FailureMapper:
    def __init__(self, error_cls, messages):
        self.error_cls, self.messages = error_cls, messages

    def __call__(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Failure as exc:
            raise self.error_cls(exc.code, self.messages.get(exc.code, "请求未完成")) from None
"""

FAKE_SSO = r"""
import http.client
import json
import sys
from urllib.parse import urlencode, urlsplit
from .common import Failure

SYSTEM = "wharf"
SESSIONS = {}
LOGIN_CALLS = []
GUARD = []


class AppSession:
    # Mirrors the real sy_sso.appauth.AppSession surface: cookies(), get(path, params=, headers=), request(); never injects Authorization.

    def __init__(self, origin, user, token=""):
        self.origin, self.user, self.calls, self.token = origin, user, [], token

    def cookies(self):
        return [{"name": "sy_infra_token", "value": self.token, "path": "/"}] if self.token else []

    def _request(self, method, target, body=None, headers=None):
        self.calls.append((method, target.partition("?")[0]))
        parts = urlsplit(self.origin)
        conn = (http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection)(parts.hostname, parts.port, timeout=5)
        hdrs = {"Accept": "application/json, text/plain, */*", "Referer": self.origin + "/dev/mp"}
        if body is not None:
            hdrs["Content-Type"] = "application/json"
            hdrs["Origin"] = self.origin
        for name, value in (headers or {}).items():
            hdrs[name] = value
        try:
            conn.request(method, target, body=body, headers=hdrs)
            res = conn.getresponse()
            status, raw = res.status, res.read()
            incoming = res.headers.get_all("Set-Cookie", [])
        except (OSError, http.client.HTTPException):
            raise Failure("REQUEST_ERROR") from None
        finally:
            conn.close()
        for line in incoming:
            name, _, value = line.partition(";")[0].partition("=")
            if name.strip() == "sy_infra_token":
                self.token = value.strip()
        if status in (401, 403) or 300 <= status < 400:
            raise Failure("AUTH_REQUIRED")
        if status != 200:
            raise Failure("REQUEST_ERROR")
        return raw

    def request(self, method, path, *, params=None, body=None, content_type=None, headers=None):
        target = path + ("?" + urlencode(params) if params else "")
        return self._request(method, target, body, headers)

    def get(self, path, *, params=None, headers=None):
        return self.request("GET", path, params=params, headers=headers)

    def post_json(self, path, body, *, headers=None):
        return self.request("POST", path, body=json.dumps(body).encode(), content_type="application/json", headers=headers)

    def websocket(self, path, *, params, timeout):
        raise Failure("REQUEST_ERROR")

    def identity_guard(self, expected_user):
        GUARD.append((self.user, expected_user))
        if self.user != expected_user:
            raise Failure("IDENTITY_MISMATCH")


def login(system, *, interactive=True):
    LOGIN_CALLS.append(system)
    return {"ok": True, "code": "AUTHENTICATED", "system": system}


def status(system):
    if system not in SESSIONS:
        raise Failure("AUTH_REQUIRED")
    return {"ok": True, "code": "AUTHENTICATED", "system": system, "user": SESSIONS[system].user}


def app_session(system):
    if system not in SESSIONS:
        raise Failure("AUTH_REQUIRED")
    return SESSIONS[system]
"""


USER = "tester"


def write_fake_sso(home, origin, user=None):
    pkg = home / "sy_sso"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "common.py").write_text(FAKE_COMMON)
    (pkg / "auth.py").write_text("ORIGIN = " + repr(origin) + "\nUSER = " + repr(user or "tester") + "\n" + FAKE_SSO
                                  + "\nINFRA_TOKEN = " + repr(INFRA_TOKEN) + "\nSESSIONS['wharf'] = AppSession(ORIGIN, USER, token=INFRA_TOKEN)\n")
    (pkg / "bridge.py").write_text(FAKE_BRIDGE)


class FakeWharf:
    def __init__(self, *, user="tester"):
        self.user = user
        self.posts = []
        self.gets = []
        self.status = 200
        self.builds = []
        self.build_steps = []
        self.deploy_records = {}
        self.instances = {}
        self.targets = {}
        self.workorders = {}
        self.todo = []
        self.build_log = b""
        self.log_envelope = None
        self.errors = {}
        self.issues = []
        self.pods = {}
        self.next_deploy = 5000
        self.fail_post = None
        self.infra_token = INFRA_TOKEN
        self.profile_calls = 0
        self.authorizations = []
        self.app_info = {"app": {"uuid": "app", "name": "示例应用", "business": {"uuid": "qzy"},
                                 "gitrepo": {"repo_src": "git@gitlab.sy.soyoung.com:grp/repo.git"},
                                 "config": {"instance_prefer_branches": {"test": ["master", "feature/*"]}}}}
        self.app_list = [{"uuid": "app", "name": "示例应用", "business": {"uuid": "qzy", "name": "示例业务"},
                          "gitrepo_http": "https://gitlab.sy.soyoung.com/grp/repo.git", "gitrepo": "git@gitlab.sy.soyoung.com:grp/repo.git", "secret": PRIVATE}]
        self.instance_list = [{"instance": "test-rpc", "env": {"name": "test", "label": "测试"}, "cluster": {"cluster": "test", "name": "测试集群"},
                               "ns": "go-rpc", "workload": "Deployment", "status": 1, "version": {"branch": "master", "commit_id": COMMIT, "tag": ""},
                               "updated_at": 1700000000}]
        self.branches = [{"name": "master", "last_commit": {"commit_id": COMMIT}}, {"name": "feature/x", "last_commit": {"commit_id": "c" * 40}}]
        self.commits = [{"commit_id": COMMIT}]
        self.pipelines = [{"id": 457, "kind": 1, "name": "默认", "tag": "master", "remark": ""}]
        self.pipeline_info = {"pipeline": {"id": 457, "kind": 1, "name": "默认", "tag": "master", "params": None, "yaml": "kind: pipeline"}}
        self.images = {9001: {"id": 9001, "image": "registry.example.invalid/grp/repo:master-" + COMMIT[:4], "hash": DIGEST, "tag": "master-" + COMMIT[:4],
                              "version": {"branch": "master", "commit_id": COMMIT, "tag": ""}}}

    def start(self):
        outer = self
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.origin = "http://127.0.0.1:%d" % self.server.server_port
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def reply(self, handler, payload, status=200):
        body = json.dumps({"errorCode": 0, "responseData": payload, "debug": PRIVATE}).encode()
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)

    def page(self, rows, page, size):
        return {"page": page, "pagesize": size, "total": len(rows), "data": rows[(page - 1) * size:page * size]}

    def _handler(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                url = urlsplit(self.path)
                q = {k: v if len(v) > 1 else v[0] for k, v in parse_qs(url.query).items()}
                outer.gets.append((url.path, q))
                p = url.path
                if p == "/api/user/profile":
                    outer.profile_calls += 1
                    if self.headers.get("Authorization"):
                        return self._reject(401)
                    body = json.dumps({"errorCode": 0, "responseData": {"uid": outer.user}}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Set-Cookie", "sy_infra_token=" + outer.infra_token + "; Path=/; HttpOnly")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                # 业务请求必须以 Authorization 原值携带 sy_infra_token，无 Bearer；profile 不带。
                if self.headers.get("Authorization") != outer.infra_token:
                    return self._reject(401)
                outer.authorizations.append((p, self.headers.get("Authorization")))
                if p in outer.errors:
                    body = json.dumps({"errorCode": outer.errors[p], "errorMsg": PRIVATE}).encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if p == "/api/dev/app/list":
                    return outer.reply(self, outer.page(outer.app_list, int(q["page"]), int(q["pagesize"])))
                if p == "/api/dev/instance/list":
                    rows = [r for r in outer.instance_list if not q.get("env") or r["env"]["name"] == q["env"]]
                    return outer.reply(self, outer.page(rows, int(q["page"]), int(q["pagesize"])))
                if p == "/api/dev/app/info":
                    return outer.reply(self, outer.app_info)
                if p == "/api/dev/app/gitBranches":
                    # GitLab 分支搜索：^ 与 $ 锚定首尾，其余为子串；服务端只取前 20 条（wharf services/app.go GitBranches）。
                    kw = q.get("keyword") or ""
                    head, tail = kw.startswith("^"), kw.endswith("$") and len(kw) > 1
                    term = kw[1 if head else 0:len(kw) - (1 if tail else 0)]
                    rows = [b for b in outer.branches if (b["name"] == term if head and tail else b["name"].startswith(term) if head
                                                          else b["name"].endswith(term) if tail else term in b["name"])]
                    return outer.reply(self, {"branches": rows[:20]})
                if p == "/api/dev/app/gitCommits":
                    return outer.reply(self, {"commits": outer.commits})
                if p == "/api/dev/pipeline/search":
                    return outer.reply(self, {"pipelines": outer.pipelines})
                if p == "/api/dev/pipeline/info":
                    info = outer.pipeline_info if int(q["pipeline_id"]) == outer.pipeline_info["pipeline"]["id"] else dict(outer.pipeline_info, pipeline=dict(outer.pipeline_info["pipeline"], id=int(q["pipeline_id"])))
                    return outer.reply(self, info)
                if p == "/api/dev/build/list":
                    # wharf services/build.go List：pipeline_id/status 精确过滤；keyword 为数字时 id=kw，否则或 pipeline_name=kw、remark LIKE。
                    rows = [b for b in outer.builds if (not q.get("pipeline_id") or b["pipeline"]["pipeline_id"] == int(q["pipeline_id"]))
                            and (q.get("status") is None or b["status"] == int(q["status"]))
                            and (not q.get("keyword") or (q["keyword"].isdigit() and b["build_id"] == int(q["keyword"])) or q["keyword"] in b["remark"])]
                    return outer.reply(self, outer.page(rows, int(q["page"]), int(q["pagesize"])))
                if p == "/api/dev/build/steps":
                    return outer.reply(self, {"steps": outer.build_steps})
                if p == "/api/dev/image/info":
                    return outer.reply(self, {"image": outer.images[int(q["image_id"])]})
                if p == "/api/dev/instance/canDeploys":
                    rows = [r for r in outer.targets if (not q.get("env") or r["env"]["name"] == q["env"]) and (not q.get("instance") or r["instance"] == q["instance"])]
                    return outer.reply(self, {"instances": rows})
                if p == "/api/dev/vendor/searchPmIssues":
                    return outer.reply(self, {"issues": outer.issues})
                if p == "/api/dev/deploy/info":
                    return outer.reply(self, {"deploy": outer.deploy_records[int(q["deploy_id"])]})
                if p == "/api/dev/instance/info":
                    return outer.reply(self, outer.instances[q["instance"]])
                if p == "/api/dev/instance/pods":
                    return outer.reply(self, outer.pods[q["instance"]])
                if p == "/api/workorder/approval/info":
                    return outer.reply(self, outer.workorders[int(q["wid"])])
                if p == "/api/workorder/approval/listTodo":
                    # wharf modules/workorder/services/approve.go:67-88,177-190：本人待审批记录，app/kind 精确，keyword 匹配 ID 或标题；mgorm/paginate.go:85-87 空结果 page=1。
                    rows = [r for r in outer.todo if (not q.get("app") or r["app"]["uuid"] == q["app"]) and (not q.get("kind") or r["kind"]["name"] == q["kind"])
                            and (not q.get("keyword") or str(r["id"]) == q["keyword"] or q["keyword"] in r["title"])]
                    page, size = int(q.get("page", 1)), int(q.get("pagesize", 20))
                    return outer.reply(self, dict(outer.page(rows, page, size), page=page if rows else 1))
                if p == "/api/dev/build/log/follow":
                    # wharf modules/dev/controllers/build.go:210-241：拒绝时为 JSON 信封（errcode/gin.go:94-112），否则直接写日志正文且不带长度。
                    if outer.log_envelope is not None:
                        body = json.dumps(outer.log_envelope).encode()
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(outer.build_log)
                    return
                handler.send_response(404)
                handler.end_headers()

            def do_POST(self):
                if self.headers.get("Authorization") != outer.infra_token:
                    return self._reject(401)
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                outer.posts.append((self.path, body))
                if outer.fail_post:
                    code, payload = outer.fail_post(self.path, body)
                    if code == "network":
                        self.close_connection = True
                        return
                    if code is None:
                        return outer.reply(self, outer.ack(self.path, body))
                    return outer.reply(self, payload, code) if code == 200 else self._reject(code)
                return outer.reply(self, outer.ack(self.path, body))

            def _reject(self, code):
                self.send_response(code)
                self.end_headers()

        return Handler

    def ack(self, path, body):
        if path == "/api/dev/build/create":
            bid = 180287 + len([b for b in self.builds if True])
            self.builds.insert(0, {"build_id": bid, "version": body["version"], "pipeline": {"pipeline_id": body["pipeline_id"], "name": "默认", "tag": "master"},
                                   "remark": body["remark"], "creator": {"uid": self.user, "name": "测试"}, "status": 0, "images": []})
            # wharf controllers/build.go ActionCreate 只返回 gin.H{}，不带 build_id。
            return {}
        if path == "/api/dev/image/deploy":
            inst = body["instances"][0]
            self.next_deploy += 1
            self.deploy_records[self.next_deploy] = {"deploy_id": self.next_deploy, "workorder_id": 0, "instance": inst["instance"], "status": 20,
                                                     "env": {"name": "test"}, "ns": "go-rpc", "cluster": {"name": "测试集群"},
                                                     "image_id": body["image_id"], "version": self.images[body["image_id"]]["version"]}
            # wharf modules/dev/cs/image.go ImageDeployResp：instances 以实例名为键，workorder_status 仅自动审批时为 auto-approved。
            return {"instances": {inst["instance"]: {"instance": inst["instance"], "deploy_id": self.next_deploy, "wid": 0, "error": ""}}}
        if path == "/api/dev/instance/deploy":
            rec = self.deploy_records[body["deploy_id"]]
            rec["status"] = 20
            return {}
        return {}


class Harness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        os.environ.update(HOME=self.tmp.name, PYTHONDONTWRITEBYTECODE="1")
        os.environ.pop("SY_WHARF_ORIGIN", None)
        self.wharf = FakeWharf().start()
        self.addCleanup(self.wharf.stop)
        os.environ["SY_WHARF_ORIGIN"] = "http://127.0.0.1:%d" % self.wharf.server.server_port
        self.sso = self.home / "sso"
        write_fake_sso(self.sso, self.wharf.origin, self.wharf.user)
        os.environ["SY_SSO_HOME"] = str(self.sso)
        for name in [n for n in sys.modules if n == "sy_sso" or n.startswith("sy_sso.")]:
            del sys.modules[name]
        if str(self.sso) in sys.path:
            sys.path.remove(str(self.sso))
        sys.path.insert(0, str(self.sso))
        import sy_sso.auth as auth
        self.auth = auth
        self.auth.SESSIONS["wharf"] = auth.AppSession(self.wharf.origin, self.wharf.user, token=self.wharf.infra_token)
        from sy_wharf.client import load_sso
        from sy_wharf.common import state_dir
        load_sso()
        self.state = state_dir("sy-wharf")
        self.addCleanup(self._forget)

    def _forget(self):
        for name in [n for n in sys.modules if n == "sy_sso" or n.startswith("sy_sso.")]:
            del sys.modules[name]
        for key in ("SY_WHARF_ORIGIN", "SY_SSO_HOME", "HOME"):
            os.environ.pop(key, None)
        if str(self.sso) in sys.path:
            sys.path.remove(str(self.sso))

    def session(self):
        from sy_wharf.client import Session
        return Session()

    def invoke(self, *args):
        import subprocess
        env = dict(os.environ)
        return subprocess.run([sys.executable, "-B", "-S", str(SKILLS / "sy-wharf/bin/sy-wharf"), *args], capture_output=True, text=True, env=env, timeout=15)


import json
import subprocess
import unittest


POD_ROW = {"pod": "app-test-rpc-748cd4798-x2gl2", "ip": "10.0.0.1", "namespace": "go-rpc", "node": "node-1", "node_ip": "10.1.0.1",
           "phase": "Running", "started_at": 1700000001, "deleted_at": 0, "containers": [
               {"name": "go-rpc", "image": "registry.example.invalid/grp/repo:master-aaaa", "ready": True, "started": True, "restartCount": 2,
                "state": {"running": {"startedAt": "2026-01-01T00:00:00Z"}}, "lastState": {}}],
           "init_containers": [], "events": [{"type": "Normal", "reason": "Scheduled", "message": "ok", "created_at": 1, "source": {"component": "default-scheduler"}}],
           "artifact": PRIVATE}
POD_ROW["yaml"] = POD_YAML


class Locate(Harness):

    def test_locate_by_git_url_matches_full_repository(self):
        self.wharf.app_list.append({"uuid": "fork", "name": "fork", "business": {"uuid": "qzy"}, "gitrepo_http": "https://gitlab.sy.soyoung.com/other/repo.git"})
        with self.session() as api:
            from sy_wharf import discovery
            import argparse
            args = argparse.Namespace(repo=None, remote="origin", git_url="git@gitlab.sy.soyoung.com:grp/repo.git", keyword=None, env=None)
            out = discovery.locate(api, args)
        self.assertEqual((out["match"], out["repository"]), ("repository", "gitlab.sy.soyoung.com/grp/repo"))
        self.assertEqual([a["app"] for a in out["applications"]], ["app"])
        inst = out["applications"][0]["instances"][0]
        self.assertEqual((inst["instance"], inst["environment"], inst["pods_url"]), ("test-rpc", "test", api.origin + "/dev/app/qzy/app/instance/test-rpc?active=pods"))
        self.assertNotIn(PRIVATE, json.dumps(out))
        self.assertNotIn("user:pw", json.dumps(out))

    def test_locate_keyword_returns_candidates_and_env_filters(self):
        with self.session() as api:
            from sy_wharf import discovery
            import argparse
            ns = lambda **kw: argparse.Namespace(**{**dict(repo=None, remote="origin", git_url=None, keyword="repo", env=None), **kw})
            both = discovery.locate(api, ns())
            self.assertEqual(both["match"], "keyword")
            self.assertEqual(self.wharf.gets[-2][1]["keyword"], "repo")
            only = discovery.locate(api, ns(env="test"))
            self.assertEqual(len(only["applications"][0]["instances"]), 1)
            none = discovery.locate(api, ns(env="prod"))
            self.assertEqual(none["applications"][0]["instances"], [])
        self.assertTrue(all("POST" not in m for m, _ in self.auth.SESSIONS["wharf"].calls))

    def test_locate_rejects_multiple_sources_before_network(self):
        with self.session() as api:
            from sy_wharf import discovery
            from sy_wharf.common import WharfError
            import argparse
            ns = argparse.Namespace(repo=".", remote="origin", git_url="x", keyword="y", env=None)
            with self.assertRaises(WharfError) as err:
                discovery.locate(api, ns)
            self.assertEqual(err.exception.code, "INVALID_INPUT")
        self.assertEqual(self.wharf.gets, [])

    def test_locate_from_local_repo_reads_only_remote(self):
        repo = self.home / "repo"
        (repo / ".git").mkdir(parents=True)
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "https://gitlab.sy.soyoung.com/grp/repo.git"], check=True)
        r = self.invoke("locate", "--repo", str(repo))
        self.assertEqual((r.returncode, json.loads(r.stdout)["match"]), (0, "repository"), r.stderr)

    def test_bad_envelope_and_auth_are_not_empty_results(self):
        from sy_wharf.client import envelope
        from sy_wharf.common import WharfError
        for body, code in ((b'{"errorCode":0}', "INVALID_RESPONSE"), (b'{"errorCode":401}', "AUTH_REQUIRED"), (b'{"errorCode":403}', "WHARF_REJECTED"),
                           (b'{"errorCode":7,"responseData":{}}', "WHARF_REJECTED"), (b"[]", "INVALID_RESPONSE"), (b"nope", "INVALID_RESPONSE")):
            with self.subTest(body=body), self.assertRaises(WharfError) as err:
                envelope(body)
            self.assertEqual(err.exception.code, code)

    def test_status_and_login_delegate_to_sy_sso(self):
        r = self.invoke("status")
        self.assertEqual((r.returncode, json.loads(r.stdout)), (0, {"ok": True, "code": "AUTHENTICATED", "system": "wharf", "user": "tester"}))
        self.assertEqual(self.invoke("login").returncode, 0)
        with self.session() as api:
            api.login()
        self.assertEqual(self.auth.LOGIN_CALLS, ["wharf"])
        self.auth.SESSIONS.clear()
        from sy_wharf.common import WharfError
        with self.assertRaises(WharfError) as err:
            self.session().__enter__()
        self.assertEqual((err.exception.code, str(err.exception)), ("AUTH_REQUIRED", "Wharf 需要本人登录；运行 sy-sso login --system wharf"))


class Pods(Harness):
    def setUp(self):
        super().setUp()
        self.wharf.instances["test-rpc"] = {"instance": {"instance": "test-rpc", "env": {"name": "test", "label": "测试"}, "cluster": {"cluster": "test", "name": "测试集群"},
                                                           "ns": "go-rpc", "workload": "Deployment", "status": 1, "image": {"version": {"branch": "master", "commit_id": COMMIT}},
                                                           "yaml": INSTANCE_YAML, "env_vars": PRIVATE}}
        pending = dict(POD_ROW, pod="app-test-rpc-748cd4798-pending", phase="Pending", started_at=1700000002, yaml=POD_YAML.replace("x2gl2", "pending").replace('status: "True"', 'status: "Unknown"'))
        pending["containers"] = [dict(POD_ROW["containers"][0], ready=None)]
        self.wharf.pods["test-rpc"] = {"cluster": "test", "ns": "go-rpc", "pods": [POD_ROW, pending]}

    def test_instance_pods_separates_ready_and_containers(self):
        args = ["instance-pods", "--business", "qzy", "--app", "app", "--instance", "test-rpc"]
        r = self.invoke(*args)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["code"], "WHARF_INSTANCE_PODS_FETCHED")
        self.assertEqual((out["instance"]["configured_replicas"], out["instance"]["autoscaling"]["max_replicas"]), (4, 8))
        self.assertEqual((out["summary"]["total"], out["summary"]["running"], out["summary"]["pending"]), (2, 1, 1))
        self.assertEqual((out["summary"]["ready"], out["summary"]["readiness_unknown"]), (1, 1))
        self.assertEqual(out["pods"][0]["pod"], "app-test-rpc-748cd4798-pending")
        self.assertEqual((out["pods"][0]["ready"], out["pods"][0]["containers_ready"]), (None, None))
        self.assertEqual((out["pods"][1]["ready"], out["pods"][1]["containers_ready"], out["pods"][1]["restart_count"]), (True, True, 2))
        full = json.loads(self.invoke(*args + ["--full"]).stdout)
        self.assertEqual(full["pods"][1]["containers"][0]["resources"]["limits"], {"cpu": "2", "memory": "2Gi"})
        self.assertEqual((full["pods"][1]["containers"][0]["ready"], full["pods"][1]["containers"][0]["ready"]), (True, True))
        # 默认精简：summary + 每 Pod 的 phase/ready/restart_count/containers[].ready；--full 才带其余字段。
        self.assertEqual(set(out["pods"][1]), {"pod", "phase", "display_status", "ready", "containers_ready", "restart_count", "containers"})
        self.assertEqual(out["pods"][1]["containers"], [{"name": "go-rpc", "ready": True}])
        self.assertNotIn(PRIVATE, r.stdout + json.dumps(full))

    def test_url_form_and_rejections(self):
        url = self.wharf.origin.replace("http://127.0.0.1", "https://wharf.sy.soyoung.com") if False else None
        from sy_wharf.client import url_target
        from sy_wharf.common import WharfError
        self.assertEqual(url_target("https://wharf.sy.soyoung.com/dev/app/qzy/app/instance/test-rpc"), {"business": "qzy", "app": "app", "instance": "test-rpc"})
        for bad in ("https://wharf.sy.soyoung.com/dev/app/qzy/app/instance/test-rpc?mpId=3", "https://evil.example/dev/app/q/z/i",
                    "https://wharf.sy.soyoung.com/dev/app/qzy/app/instance/test-rpc/", "https://wharf.sy.soyoung.com/dev/app/q/z/i#x"):
            with self.assertRaises(WharfError):
                url_target(bad)
        r = self.invoke("instance-pods", "--url", "https://wharf.sy.soyoung.com/dev/app/qzy/app/instance/test-rpc?active=pods", "--business", "qzy")
        self.assertEqual((r.returncode, json.loads(r.stderr)["code"]), (2, "INVALID_INPUT"))
        self.assertEqual(self.wharf.gets, [])

    def test_pod_not_belonging_to_instance_is_rejected(self):
        bad = dict(POD_ROW, yaml=POD_YAML.replace("instance: test-rpc", "instance: other-rpc"))
        self.wharf.pods["test-rpc"]["pods"] = [bad]
        r = self.invoke("instance-pods", "--business", "qzy", "--app", "app", "--instance", "test-rpc")
        self.assertEqual((r.returncode, r.stdout, json.loads(r.stderr)["code"]), (1, "", "INVALID_RESPONSE"))

    def test_missing_pods_key_is_not_zero_replicas(self):
        self.wharf.pods["test-rpc"] = {"cluster": "test", "ns": "go-rpc"}
        r = self.invoke("instance-pods", "--business", "qzy", "--app", "app", "--instance", "test-rpc")
        self.assertEqual(json.loads(r.stderr)["code"], "INVALID_RESPONSE")
        self.wharf.pods["test-rpc"] = {"cluster": "test", "ns": "go-rpc", "pods": []}
        self.assertEqual(json.loads(self.invoke("instance-pods", "--business", "qzy", "--app", "app", "--instance", "test-rpc").stdout)["summary"]["total"], 0)
