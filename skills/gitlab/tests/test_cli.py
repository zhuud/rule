import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SKILL = Path(__file__).resolve().parents[1]
BIN = SKILL / "bin" / "gitlab"
sys.path.insert(0, str(SKILL))

HOST_URL = "git@gitlab.sy.soyoung.com:grp/repo.git"
PROJECT = {"id": 4474, "path_with_namespace": "grp/repo", "name": "repo",
           "ssh_url_to_repo": HOST_URL, "web_url": "https://gitlab.sy.soyoung.com/grp/repo",
           "default_branch": "master", "last_activity_at": "2026-12-04T14:10:21.513+08:00"}
OTHER = dict(PROJECT, id=9, path_with_namespace="other/repo",
             ssh_url_to_repo="git@gitlab.sy.soyoung.com:other/repo.git")
MR_NEW = "https://gitlab.sy.soyoung.com/grp/repo/-/merge_requests/new?merge_request%5Bsource_branch%5D=feature"

FAKE_GLAB = r"""#!/usr/bin/env python3
import json, os, sys
from urllib.parse import urlsplit, parse_qsl
args = sys.argv[1:]
log = os.environ.get("FAKE_GLAB_LOG")
if log:
    with open(log, "a") as fh:
        fh.write(json.dumps(args) + "\n")
if args and args[0] == "--version":
    print("glab version 1.135.0-test")
    sys.exit(0)
if args[:2] == ["auth", "status"]:
    sys.exit(0 if os.environ.get("FAKE_GLAB_AUTH", "1") == "1" else 1)
assert args[0] == "api", args
args = args[1:]
method = "GET"
if args[0] == "--method":
    method, args = args[1], args[2:]
parts = urlsplit(args[0])
path, query = parts.path, dict(parse_qsl(parts.query))
fields = {}
for i in range(1, len(args) - 1, 2):
    assert args[i] == "-f", args
    key, value = args[i + 1].split("=", 1)
    fields[key] = value
for route in json.load(open(os.environ["FAKE_GLAB_ROUTES"])):
    if route["method"] != method or route["path"] != path:
        continue
    if any(query.get(k) != v for k, v in route.get("query", {}).items()):
        continue
    if any(fields.get(k) != v for k, v in route.get("fields", {}).items()):
        continue
    if route.get("status", 200) >= 400:
        sys.stderr.write(str(route["status"]) + " " + json.dumps(route["body"]) + "\n")
        sys.exit(1)
    print(json.dumps(route["body"]))
    sys.exit(0)
sys.stderr.write('404 {"message":"404 Project Not Found"}\n')
sys.exit(1)
"""


def git(*args, cwd=None, check=True, env=None):
    done = subprocess.run(["git", *args], cwd=str(cwd) if cwd else None,
                          capture_output=True, text=True, env=env)
    if check and done.returncode != 0:
        raise AssertionError(f"git {' '.join(args)}: {done.stderr.strip()}")
    return done


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="gitlab-skill-")).resolve()
        cls.bin = cls.tmp / "bin"
        cls.bin.mkdir()
        glab = cls.bin / "glab"
        glab.write_text(FAKE_GLAB)
        glab.chmod(0o755)
        cls.routes_file = cls.tmp / "routes.json"
        cls.log = cls.tmp / "glab.log"
        cls.origin = cls._make_origin(cls.tmp / "origin.git", {"feature-1": 1})
        cls.env = dict(os.environ, PATH=f"{cls.bin}{os.pathsep}{os.environ.get('PATH', '')}",
                       GITLAB_WORKSPACE_ROOT=str(cls.tmp / "root"),
                       FAKE_GLAB_ROUTES=str(cls.routes_file), FAKE_GLAB_LOG=str(cls.log),
                       GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=f"url.{cls.origin}.insteadOf",
                       GIT_CONFIG_VALUE_0=HOST_URL, GIT_TERMINAL_PROMPT="0", GIT_SSH_COMMAND="false")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @staticmethod
    def commit_env():
        return dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
                    GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")

    @classmethod
    def _commit(cls, cwd, name, text, message):
        (cwd / name).write_text(text)
        git("add", name, cwd=cwd)
        git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", message,
            cwd=cwd, env=cls.commit_env())

    @classmethod
    def _make_origin(cls, path, branches):
        seed = cls.tmp / ("seed-" + path.name)
        shutil.rmtree(seed, ignore_errors=True)
        git("init", "-q", "-b", "master", str(seed))
        cls._commit(seed, "a.txt", "a", "c1")
        for name, extra in branches.items():
            git("checkout", "-q", "-b", name, cwd=seed)
            for i in range(extra):
                cls._commit(seed, f"{name}-{i}.txt", "x", f"{name} {i}")
            git("checkout", "-q", "master", cwd=seed)
        git("init", "-q", "--bare", "-b", "master", str(path))
        hook = path / "hooks" / "post-receive"
        hook.write_text('#!/bin/sh\necho "To create a merge request, visit:"\n' + f"echo \"  {MR_NEW}\"\n")
        hook.chmod(0o755)
        git("push", "-q", str(path), "--all", cwd=seed)
        return path

    def set_routes(self, *routes):
        self.routes_file.write_text(json.dumps(routes))
        self.log.write_text("")

    def cli(self, *args, env=None):
        done = subprocess.run([str(BIN), *args], env=env or self.env, capture_output=True, text=True)
        self.assertEqual(len(done.stdout.splitlines()), 1, done.stdout + done.stderr)
        return done.returncode, json.loads(done.stdout), done.stderr

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def clone_fixture(self, name=None):
        repo = self.tmp / (name or "work-" + self.id().rsplit(".", 1)[-1])
        git("clone", "-q", str(self.origin), str(repo), env=self.env)
        git("remote", "set-url", "origin", HOST_URL, cwd=repo, env=self.env)
        return repo

    def commit_on(self, repo, branch, name, text):
        if git("rev-parse", "--verify", "-q", f"refs/heads/{branch}", cwd=repo, check=False).returncode:
            git("checkout", "-q", "-b", branch, "origin/master", cwd=repo)
        else:
            git("checkout", "-q", branch, cwd=repo)
        self._commit(repo, name, text, f"add {name}")
        return git("rev-parse", "HEAD", cwd=repo).stdout.strip()


USER = {"method": "GET", "path": "user", "body": {"username": "zhudi", "name": "zhudi"}}
DIRECT = {"method": "GET", "path": "projects/grp%2Frepo", "body": PROJECT}
OPENED = {"method": "GET", "path": "projects/4474/merge_requests",
          "query": {"state": "opened", "source_branch": "feature-x", "target_branch": "master"}, "body": []}
CREATE = {"method": "POST", "path": "projects/4474/merge_requests",
          "fields": {"source_branch": "feature-x", "target_branch": "master", "title": "add x.txt"},
          "body": {"web_url": "https://gitlab.sy.soyoung.com/grp/repo/-/merge_requests/6", "iid": 6}}


class StatusSearchResolve(Base):
    def test_status_reports_login_and_workspace(self):
        self.set_routes(USER)
        rc, out, err = self.cli("status")
        self.assertEqual((rc, out["ok"], out["user"], out["host"]), (0, True, "zhudi", "gitlab.sy.soyoung.com"))
        self.assertEqual(out["workspace_root"], str(self.tmp / "root"))
        self.assertEqual(out["glab"], "glab version 1.135.0-test")

    def test_status_requires_login(self):
        self.set_routes(USER)
        rc, out, err = self.cli("status", env=dict(self.env, FAKE_GLAB_AUTH="0"))
        self.assertEqual((rc, out["ok"], out["code"]), (2, False, "AUTH"))
        self.assertIn("glab auth login --hostname gitlab.sy.soyoung.com", err)

    def test_search_normalizes_fields_and_membership(self):
        self.set_routes({"method": "GET", "path": "projects", "body": [PROJECT, OTHER],
                         "query": {"search": "repo", "simple": "true", "membership": "true", "per_page": "5"}})
        rc, out, err = self.cli("search", "--query", "repo", "--membership", "--limit", "5")
        self.assertEqual(rc, 0, err)
        self.assertEqual([i["path"] for i in out["items"]], ["grp/repo", "other/repo"])
        self.assertEqual(set(out["items"][0]),
                         {"id", "path", "name", "ssh_url", "web_url", "default_branch", "last_activity_at"})

    def test_search_rejects_blank_query(self):
        self.set_routes()
        rc, out, err = self.cli("search", "--query", "  ")
        self.assertEqual((rc, out["code"]), (1, "FAIL"))
        self.assertEqual(self.calls(), [])

    def test_resolve_direct_ambiguous_and_missing(self):
        self.set_routes(DIRECT, {"method": "GET", "path": "projects", "query": {"search": "repo"}, "body": [PROJECT, OTHER]})
        rc, out, err = self.cli("repo-resolve", "--app", "grp/repo")
        self.assertEqual((rc, out["path"], out["ssh_url"], out["default_branch"]), (0, "grp/repo", HOST_URL, "master"))
        rc, out, err = self.cli("repo-resolve", "--app", "repo")
        self.assertEqual((rc, out["code"]), (3, "AMBIGUOUS"))
        self.assertEqual([c["path"] for c in out["candidates"]], ["grp/repo", "other/repo"])
        rc, out, err = self.cli("repo-resolve", "--app", "nope")
        self.assertEqual((rc, out["code"]), (4, "NOT_FOUND"))

    def test_api_errors_and_missing_glab_map_to_auth(self):
        from gitlab_ops.api import Api
        from gitlab_ops.common import Failure
        with self.assertRaises(Failure) as ctx:
            Api(runner=lambda argv: (1, "", "401 Unauthorized")).request("GET", "user")
        self.assertEqual(ctx.exception.code, "AUTH")
        with mock.patch.dict(os.environ, {"PATH": str(self.tmp)}), mock.patch("gitlab_ops.common.TOOL_FALLBACKS", ()):
            with self.assertRaises(Failure) as ctx:
                Api().request("GET", "user")
        self.assertEqual(ctx.exception.code, "AUTH")
        self.assertIn("brew install glab", ctx.exception.message)


class Clone(Base):
    def setUp(self):
        self.set_routes(DIRECT)
        shutil.rmtree(self.tmp / "root", ignore_errors=True)
        (self.tmp / "root").mkdir()

    def test_clone_tracks_remote_branch_then_is_idempotent(self):
        rc, out, err = self.cli("clone", "--repo", "grp/repo", "--branch", "feature-1")
        self.assertEqual(rc, 0, err)
        self.assertEqual((out["existing"], out["branch"], out["dir"]),
                         (False, "feature-1", str(self.tmp / "root" / "repo")))
        self.assertEqual(out["head"], git("rev-parse", "HEAD", cwd=out["dir"]).stdout.strip())
        self.assertEqual(git("rev-parse", "--abbrev-ref", "feature-1@{upstream}", cwd=out["dir"]).stdout.strip(),
                         "origin/feature-1")
        rc, out, err = self.cli("clone", "--repo", "grp/repo", "--branch", "feature-1")
        self.assertEqual(rc, 0, err)
        self.assertTrue(out["existing"])

    def test_clone_creates_missing_branch_from_default(self):
        rc, out, err = self.cli("clone", "--repo", "grp/repo", "--branch", "feature-2")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out["branch"], "feature-2")
        self.assertEqual(git("rev-parse", "HEAD", cwd=out["dir"]).stdout.strip(),
                         git("rev-parse", "origin/master", cwd=out["dir"]).stdout.strip())

    def test_clone_empty_repo_without_default_branch(self):
        empty = dict(PROJECT, empty_repo=True, ssh_url_to_repo=HOST_URL.replace("grp/repo", "grp/empty"))
        self.set_routes({"method": "GET", "path": "projects/grp%2Fempty", "body": empty})
        bare = self.tmp / "empty.git"
        git("init", "-q", "--bare", str(bare))
        env = dict(self.env, GIT_CONFIG_KEY_0=f"url.{bare}.insteadOf", GIT_CONFIG_VALUE_0=empty["ssh_url_to_repo"])
        rc, out, err = self.cli("clone", "--repo", "grp/empty", "--branch", "main", env=env)
        self.assertEqual(rc, 0, err)
        self.assertEqual((out["branch"], out["head"]), ("main", None))
        self.assertEqual(git("symbolic-ref", "--short", "HEAD", cwd=out["dir"]).stdout.strip(), "main")

    def test_clone_refuses_dest_outside_root(self):
        rc, out, err = self.cli("clone", "--repo", "grp/repo", "--dest", str(self.tmp / "outside"))
        self.assertEqual((rc, out["code"]), (1, "FAIL"))
        self.assertIn("工作目录", err)
        self.assertFalse((self.tmp / "outside").exists())

    def test_clone_existing_dir_with_other_origin_is_not_touched(self):
        other = self.tmp / "root" / "repo"
        git("clone", "-q", str(self.origin), str(other))
        git("remote", "set-url", "origin", "git@gitlab.sy.soyoung.com:other/repo.git", cwd=other)
        rc, out, err = self.cli("clone", "--repo", "grp/repo")
        self.assertEqual((rc, out["code"]), (1, "FAIL"))
        self.assertIn("不一致", err)

    def test_clone_does_not_switch_with_uncommitted_changes(self):
        self.cli("clone", "--repo", "grp/repo")
        repo = self.tmp / "root" / "repo"
        (repo / "a.txt").write_text("changed")
        git("add", "a.txt", cwd=repo)
        rc, out, err = self.cli("clone", "--repo", "grp/repo", "--branch", "feature-1")
        self.assertEqual((rc, out["code"]), (5, "REFUSED"))
        self.assertEqual(git("rev-parse", "--abbrev-ref", "HEAD", cwd=repo).stdout.strip(), "master")

    def test_clone_does_not_switch_with_untracked_files(self):
        self.cli("clone", "--repo", "grp/repo")
        repo = self.tmp / "root" / "repo"
        (repo / "new.txt").write_text("untracked")
        rc, out, err = self.cli("clone", "--repo", "grp/repo", "--branch", "feature-2")
        self.assertEqual((rc, out["code"]), (5, "REFUSED"))
        self.assertIn("未跟踪", err)
        self.assertEqual(git("rev-parse", "--abbrev-ref", "HEAD", cwd=repo).stdout.strip(), "master")
        self.assertTrue((repo / "new.txt").exists())

    def test_clone_new_branch_from_explicit_base_branch_and_sha(self):
        rc, out, err = self.cli("clone", "--repo", "grp/repo", "--branch", "feature-3", "--base", "feature-1")
        self.assertEqual(rc, 0, err)
        base = git("rev-parse", "origin/feature-1", cwd=out["dir"]).stdout.strip()
        self.assertEqual((out["branch"], out["head"], out["base_sha"]), ("feature-3", base, base))
        self.assertNotEqual(base, git("rev-parse", "origin/master", cwd=out["dir"]).stdout.strip())
        self.assertNotEqual(git("rev-parse", "--abbrev-ref", "feature-3@{upstream}", cwd=out["dir"],
                                check=False).returncode, 0)
        master = git("rev-parse", "origin/master", cwd=out["dir"]).stdout.strip()
        rc, out, err = self.cli("clone", "--repo", "grp/repo", "--branch", "feature-4", "--base", master)
        self.assertEqual(rc, 0, err)
        self.assertEqual((out["existing"], out["head"], out["base_sha"]), (True, master, master))

    def test_clone_default_base_unchanged_and_reports_base_sha(self):
        rc, out, err = self.cli("clone", "--repo", "grp/repo", "--branch", "feature-5")
        self.assertEqual(rc, 0, err)
        master = git("rev-parse", "origin/master", cwd=out["dir"]).stdout.strip()
        self.assertEqual((out["head"], out["base_sha"]), (master, master))

    def test_clone_base_errors(self):
        rc, out, err = self.cli("clone", "--repo", "grp/repo", "--branch", "feature-6", "--base", "nope")
        self.assertEqual((rc, out["code"]), (4, "NOT_FOUND"))
        rc, out, err = self.cli("clone", "--repo", "grp/repo", "--base", "master")
        self.assertEqual((rc, out["code"]), (1, "FAIL"))
        master = git("rev-parse", "origin/master", cwd=self.tmp / "root" / "repo").stdout.strip()
        rc, out, err = self.cli("clone", "--repo", "grp/repo", "--branch", "feature-1", "--base", master)
        self.assertEqual(rc, 0, err)
        self.assertEqual(out["base_sha"], None)
        repo = Path(out["dir"])
        git("checkout", "-q", "master", cwd=repo)
        self._commit(repo, "m2.txt", "m", "m2")
        unrelated = git("rev-parse", "HEAD", cwd=repo).stdout.strip()
        rc, out, err = self.cli("clone", "--repo", "grp/repo", "--branch", "feature-1", "--base", unrelated)
        self.assertEqual((rc, out["code"]), (5, "REFUSED"))
        self.assertIn("不包含基线", err)


class Push(Base):
    def setUp(self):
        self.set_routes(DIRECT)
        self.origin = self._make_origin(self.tmp / f"origin-{self.id().rsplit('.', 1)[-1]}", {"feature-1": 1})
        self.env = dict(self.env, GIT_CONFIG_KEY_0=f"url.{self.origin}.insteadOf")
        self.repo = self.clone_fixture()
        self.head = self.commit_on(self.repo, "feature-x", "x.txt", "x")

    def origin_sha(self, ref):
        return git("rev-parse", ref, cwd=self.origin).stdout.strip()

    def test_push_new_branch_reports_sha_and_mr_url(self):
        rc, out, err = self.cli("push", "--repo", str(self.repo), "--branch", "feature-x", "--idempotency-key", "k1")
        self.assertEqual(rc, 0, err)
        self.assertEqual((out["after"], out["before"], out["up_to_date"], out["head"], out["idempotency_key"]),
                         (self.head, "0" * 40, False, self.head, "k1"))
        self.assertEqual(out["mr_url"], MR_NEW)
        self.assertEqual(out["path"], "grp/repo")
        self.assertEqual(self.origin_sha("feature-x"), self.head)

    def test_push_again_reports_up_to_date(self):
        self.cli("push", "--repo", str(self.repo), "--branch", "feature-x")
        rc, out, err = self.cli("push", "--repo", str(self.repo), "--branch", "feature-x")
        self.assertEqual(rc, 0, err)
        self.assertEqual((out["up_to_date"], out["before"], out["after"]), (True, self.head, self.head))

    def test_push_default_branch_requires_confirmation_flag(self):
        head = self.commit_on(self.repo, "master", "m.txt", "m")
        rc, out, err = self.cli("push", "--repo", str(self.repo), "--branch", "master")
        self.assertEqual((rc, out["code"]), (5, "REFUSED"))
        self.assertIn("--allow-default-branch", err)
        self.assertNotEqual(self.origin_sha("master"), head)
        rc, out, err = self.cli("push", "--repo", str(self.repo), "--branch", "master", "--allow-default-branch")
        self.assertEqual(rc, 0, err)
        self.assertEqual(out["after"], head)
        self.assertNotEqual(out["before"], "0" * 40)

    def test_push_expect_sha_mismatch(self):
        rc, out, err = self.cli("push", "--repo", str(self.repo), "--branch", "feature-x", "--expect-sha", "d" * 40)
        self.assertEqual((rc, out["code"]), (7, "VERSION_MISMATCH"))
        rc, out, err = self.cli("push", "--repo", str(self.repo), "--branch", "feature-x", "--expect-sha", self.head[:12])
        self.assertEqual((rc, out["code"]), (1, "FAIL"))
        self.assertIn("40", err)
        with self.assertRaises(AssertionError):
            self.origin_sha("feature-x")
        rc, out, err = self.cli("push", "--repo", str(self.repo), "--branch", "feature-x", "--expect-sha", self.head)
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.origin_sha("feature-x"), self.head)

    def test_push_sends_exact_sha_even_if_branch_moves(self):
        from gitlab_ops.git import Git
        calls = []

        def runner(args):
            calls.append(args)
            out = f"{self.head}\trefs/heads/feature-x\n" if args[0] == "ls-remote" else ""
            return subprocess.CompletedProcess(args, 0, out, " * [new branch]      x -> feature-x\n")
        result = Git(self.repo, runner=runner).push("url", "feature-x", self.head)
        self.assertEqual(calls[0], ["push", "url", f"{self.head}:refs/heads/feature-x"])
        self.assertEqual(calls[1], ["ls-remote", "url", "refs/heads/feature-x"])
        self.assertEqual(result["after"], self.head)
        from gitlab_ops.common import Failure
        with self.assertRaises(Failure) as ctx:
            Git(self.repo, runner=runner).push("url", "feature-x", "feature-x")
        self.assertEqual(ctx.exception.code, "FAIL")

    def test_push_readback_mismatch_exits_8(self):
        other = git("rev-parse", "master", cwd=self.origin).stdout.strip()
        hook = self.origin / "hooks" / "post-receive"
        hook.write_text(f"#!/bin/sh\ngit update-ref refs/heads/feature-x {other}\n")
        rc, out, err = self.cli("push", "--repo", str(self.repo), "--branch", "feature-x", "--expect-sha", self.head)
        self.assertEqual((rc, out["code"], out["remote_sha"], out["head"]), (8, "READBACK_MISMATCH", other, self.head))
        self.assertIn("读回", err)

    def test_push_readback_failure_exits_8(self):
        from gitlab_ops.git import Git
        from gitlab_ops.common import Failure

        def runner(args):
            if args[0] == "ls-remote":
                return subprocess.CompletedProcess(args, 128, "", "fatal: unable to access")
            return subprocess.CompletedProcess(args, 0, "", " * [new branch]      x -> feature-x\n")
        with self.assertRaises(Failure) as ctx:
            Git(self.repo, runner=runner).push("url", "feature-x", self.head)
        self.assertEqual(ctx.exception.code, "READBACK_MISMATCH")
        with self.assertRaises(Failure) as ctx:
            Git(self.repo, runner=lambda args: subprocess.CompletedProcess(args, 0, "", "")).push("url", "feature-x", self.head)
        self.assertEqual(ctx.exception.code, "READBACK_MISMATCH")

    def test_push_refuses_other_host(self):
        git("remote", "set-url", "origin", "git@github.com:grp/repo.git", cwd=self.repo)
        rc, out, err = self.cli("push", "--repo", str(self.repo), "--branch", "feature-x")
        self.assertEqual(rc, 1)
        self.assertIn("github.com", err)

    def test_push_non_fast_forward_is_rejected(self):
        other = self.clone_fixture("other")
        self.commit_on(other, "feature-x", "other.txt", "o")
        git("push", "-q", "origin", "feature-x", cwd=other, env=self.env)
        rc, out, err = self.cli("push", "--repo", str(self.repo), "--branch", "feature-x")
        self.assertEqual((rc, out["code"]), (6, "REJECTED"))
        self.assertIn("拒绝", err)

    def test_push_without_local_branch_fails(self):
        rc, out, err = self.cli("push", "--repo", str(self.repo), "--branch", "nope")
        self.assertEqual((rc, out["code"]), (1, "FAIL"))

    def test_preview_lists_commits_and_files_against_default_branch(self):
        rc, out, err = self.cli("preview", "--repo", str(self.repo), "--branch", "feature-x")
        self.assertEqual(rc, 0, err)
        self.assertEqual((out["head"], out["default_branch"], out["commit_count"], out["file_count"]),
                         (self.head, "master", 1, 1))
        self.assertEqual(out["commits"], [{"sha": self.head, "subject": "add x.txt"}])
        self.assertEqual(out["files"], [{"path": "x.txt", "added": "1", "deleted": "0"}])
        self.assertIn("1 file changed", out["shortstat"])
        self.assertEqual(self.origin_sha("refs/heads/master"), git("rev-parse", "origin/master", cwd=self.repo).stdout.strip())


class Usage(Base):
    def test_argument_errors_keep_json_contract_and_exit_1(self):
        for args in (["bogus"], ["push", "--repo", "x"], ["search"]):
            rc, out, err = self.cli(*args)
            self.assertEqual((rc, out["ok"], out["code"]), (1, False, "FAIL"), args)
            self.assertEqual(len(err.splitlines()), 1, err)


class MrCreate(Base):
    def test_existing_open_mr_is_returned_without_creating(self):
        self.set_routes(DIRECT, dict(OPENED, body=[{"web_url": "https://gitlab.sy.soyoung.com/grp/repo/-/merge_requests/5", "iid": 5}]))
        rc, out, err = self.cli("mr-create", "--repo", "grp/repo", "--source", "feature-x", "--target", "master")
        self.assertEqual(rc, 0, err)
        self.assertEqual((out["existing"], out["iid"]), (True, 5))
        self.assertFalse([c for c in self.calls() if c[:2] == ["api", "--method"]])

    def test_creates_mr_with_commit_title_and_key(self):
        self.set_routes(DIRECT, OPENED, CREATE)
        repo = self.clone_fixture("mr")
        self.commit_on(repo, "feature-x", "x.txt", "x")
        rc, out, err = self.cli("mr-create", "--repo", str(repo), "--source", "feature-x", "--target", "master",
                                "--idempotency-key", "k9")
        self.assertEqual(rc, 0, err)
        self.assertEqual((out["existing"], out["iid"], out["idempotency_key"]), (False, 6, "k9"))
        self.assertIn(["api", "--method", "POST", "projects/4474/merge_requests", "-f", "source_branch=feature-x",
                       "-f", "target_branch=master", "-f", "title=add x.txt", "-f", "description="], self.calls())


class Secrets(Base):
    def test_token_never_appears_in_outputs(self):
        self.set_routes(USER, DIRECT)
        env = dict(self.env, GITLAB_TOKEN="SECRET-TOKEN-123")
        for args in (["status"], ["repo-resolve", "--app", "grp/repo"], ["push", "--repo", str(self.tmp), "--branch", "x"]):
            rc, out, err = self.cli(*args, env=env)
            self.assertNotIn("SECRET-TOKEN-123", err)
            self.assertNotIn("SECRET-TOKEN-123", json.dumps(out))


if __name__ == "__main__":
    unittest.main()
