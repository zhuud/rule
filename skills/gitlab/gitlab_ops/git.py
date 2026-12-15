"""本地 git 操作：参数以列表传递、不经 shell，输出有上限，ssh 以 BatchMode 运行避免挂起。"""
import os
import re
import subprocess

from .common import Failure, full_sha, timeout

MR_URL = re.compile(r"remote:\s+(https?://\S+/merge_requests/new\S*)")
RANGE = re.compile(r"^\s*([0-9a-f]{7,40})\.\.([0-9a-f]{7,40})\s+\S+\s+->", re.M)
NEW_BRANCH = re.compile(r"^\s*\*\s+\[new branch\]\s+\S+\s+->", re.M)
REJECT = re.compile(r"rejected|hook declined|not allowed|pre-receive", re.I)


def _remote_lines(text):
    lines = [line[len("remote:"):].strip() for line in text.splitlines() if line.startswith("remote:")]
    return " | ".join(line for line in lines if line)[:300]


class Git:
    def __init__(self, cwd, runner=None):
        self.cwd = cwd
        self._runner = runner

    def run(self, args, check=True):
        if self._runner:
            return self._runner(args)
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0", LC_ALL="C")
        env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes")
        try:
            done = subprocess.run(["git", *args], cwd=str(self.cwd) if self.cwd else None,
                                  capture_output=True, text=True,
                                  timeout=timeout("GITLAB_GIT_TIMEOUT", 600), env=env)
        except subprocess.TimeoutExpired:
            raise Failure("FAIL", f"git {' '.join(args)} 超时") from None
        if check and done.returncode != 0:
            raise Failure("FAIL", f"git {' '.join(args)} 失败：" + (done.stderr or done.stdout).strip()[-300:])
        return done

    def raw_remote_url(self):
        return self.run(["config", "--get", "remote.origin.url"]).stdout.strip()

    def default_branch_local(self):
        done = self.run(["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], check=False)
        return done.stdout.strip().removeprefix("origin/") if done.returncode == 0 else None

    def current_branch(self):
        return self.run(["symbolic-ref", "--short", "HEAD"]).stdout.strip()

    def head_sha(self, ref="HEAD"):
        done = self.run(["rev-parse", "--verify", "--quiet", ref], check=False)
        return done.stdout.strip() if done.returncode == 0 else None

    def is_dirty(self):
        return bool(self.run(["status", "--porcelain", "--untracked-files=normal"]).stdout.strip())

    def has_branch(self, ref):
        return self.run(["rev-parse", "--verify", "--quiet", ref], check=False).returncode == 0

    def preview(self, base_ref, head, limit=30):
        """返回 head 相对 base_ref 的提交列表（新到旧，至多 limit 条）、改动文件与汇总行。"""
        log = self.run(["log", "--format=%H%x09%s", f"{base_ref}..{head}"]).stdout.splitlines()
        commits = [dict(zip(("sha", "subject"), line.split("\t", 1))) for line in log]
        files = []
        for line in self.run(["diff", "--numstat", f"{base_ref}...{head}"]).stdout.splitlines():
            added, deleted, path = line.split("\t", 2)
            files.append({"path": path, "added": added, "deleted": deleted})
        shortstat = self.run(["diff", "--shortstat", f"{base_ref}...{head}"]).stdout.strip()
        return {"commit_count": len(commits), "commits": commits[:limit], "files": files[:limit],
                "file_count": len(files), "shortstat": shortstat}

    def log_subject(self, ref):
        return self.run(["log", "-1", "--format=%s", ref], check=False).stdout.strip()

    def _full_sha(self, abbreviated):
        done = self.run(["rev-parse", "--verify", "--quiet", abbreviated], check=False)
        return done.stdout.strip() if done.returncode == 0 else abbreviated

    def commit_sha(self, ref):
        done = self.run(["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], check=False)
        return done.stdout.strip() if done.returncode == 0 else None

    def remote_sha(self, url, branch):
        done = self.run(["ls-remote", url, f"refs/heads/{branch}"], check=False)
        if done.returncode != 0:
            raise Failure("READBACK_MISMATCH", "推送后读回远端失败：" + (done.stderr or done.stdout).strip()[-200:])
        for line in done.stdout.splitlines():
            sha, _, ref = line.partition("\t")
            if ref.strip() == f"refs/heads/{branch}":
                return sha.strip()
        return None

    def push(self, url, branch, head):
        head = full_sha(head, "推送 SHA")
        done = self.run(["push", url, f"{head}:refs/heads/{branch}"], check=False)
        err = done.stderr
        if done.returncode != 0:
            if REJECT.search(err):
                raise Failure("REJECTED", "远端拒绝推送：" + (_remote_lines(err) or err.strip()[-200:]))
            raise Failure("FAIL", "推送失败：" + err.strip()[-300:])
        result = {"up_to_date": "Everything up-to-date" in err, "before": None, "after": head, "mr_url": None}
        found = RANGE.search(err)
        if found:
            result["before"] = self._full_sha(found.group(1))
        elif NEW_BRANCH.search(err):
            result["before"] = "0" * 40
        elif result["up_to_date"]:
            result["before"] = head
        found = MR_URL.search(err)
        if found:
            result["mr_url"] = found.group(1)
        remote = self.remote_sha(url, branch)
        if remote != head:
            raise Failure("READBACK_MISMATCH", f"远端 {branch} 读回为 {(remote or '不存在')[:12]}，与推送的 {head[:12]} 不一致",
                          remote_sha=remote, head=head)
        return result
