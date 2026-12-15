"""Scripted build/ship flows, Authorization header contract, redaction and the smaller reference alignments."""
import argparse
import io
import json
import sys
from unittest import mock

from test_reads import COMMIT, DIGEST, PRIVATE, Harness, INFRA_TOKEN
from test_writes import build_row, workorder
from test_image_deploy import target_row, validate

SSO_HOME = __import__("pathlib").Path(__file__).resolve().parents[2] / "sy-sso"


def real_sso_loadable():
    try:
        import sy_sso.bridge  # noqa: F401
        from sy_sso.appauth import AppSession  # noqa: F401
        return True
    except Exception:
        return False


class Authorization(Harness):
    def test_business_requests_carry_raw_sy_infra_token_without_bearer(self):
        # 参考 client.go:386-402：除 /api/user/profile 外，每个业务请求 Authorization: <sy_infra_token 原值>。
        self.invoke("locate", "--git-url", "git@gitlab.sy.soyoung.com:grp/repo.git")
        seen = [auth for path, auth in self.wharf.authorizations]
        self.assertTrue(seen and set(seen) == {INFRA_TOKEN}, seen)
        self.assertFalse(any(a.startswith("Bearer ") for a in seen))
        profiles = [g for g in self.wharf.gets if g[0] == "/api/user/profile"]
        self.assertEqual(profiles, [], "locate must not touch profile")
        self.assertEqual(self.wharf.profile_calls, 0)

    def test_profile_is_requested_without_authorization_and_may_reissue_token(self):
        with self.session() as api:
            self.assertEqual(api.me(), "tester")
            self.assertEqual(api.me(), "tester")
        self.assertEqual(self.wharf.profile_calls, 1, "me() is cached; only write paths refresh it")
        self.assertEqual([auth for path, auth in self.wharf.authorizations if path == "/api/user/profile"], [])

    def test_write_path_rechecks_identity_once_and_sends_header(self):
        self.wharf.builds = [build_row()]
        preview = json.loads(self.invoke("build-create", "--business", "qzy", "--app", "app", "--branch", "master", "--pipeline", "457",
                                         "--remark", "构建 master").stdout)
        argv = ["build-create", "--business", "qzy", "--app", "app", "--branch", "master", "--pipeline", "457", "--remark", "构建 master",
                "--execute", "--plan", preview["plan"]["plan_id"], "--idempotency-key", "k-hdr"]
        self.wharf.profile_calls = 0
        r = self.invoke(*argv)
        self.assertEqual(r.returncode, 0, r.stderr)
        # 一次 bind_writer、一次写前复核；不再每个 plan 都打 profile。
        self.assertLessEqual(self.wharf.profile_calls, 2, self.wharf.profile_calls)
        posts = [self.wharf.posts]
        self.assertEqual(len(self.wharf.posts), 1)

    def test_cookie_values_never_reach_output(self):
        self.wharf.app_list[0]["name"] = "leak-" + INFRA_TOKEN
        r = self.invoke("locate", "--git-url", "git@gitlab.sy.soyoung.com:grp/repo.git")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn(INFRA_TOKEN, r.stdout + r.stderr)
        self.assertIn("[redacted]", r.stdout)

    def test_error_output_is_redacted_too(self):
        # 会话中途抛出的错误同样不得带出 Cookie 值：__exit__ 之后仍用已知的值脱敏。
        self.wharf.app_list[0]["name"] = "leak-" + INFRA_TOKEN
        self.wharf.app_info["app"]["gitrepo"] = {"repo_src": "git@gitlab.example.invalid:other/repo.git"}
        r = self.invoke("instance-targets", "--git-url", "git@gitlab.sy.soyoung.com:grp/repo.git")
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        err = json.loads(r.stderr)
        self.assertEqual(err["code"], "INVALID_RESPONSE")
        self.assertNotIn(INFRA_TOKEN, r.stdout + r.stderr)
        with self.session() as api:
            pass
        self.assertEqual(api.cookie_values(), [INFRA_TOKEN], "values survive __exit__ for error redaction")

    def test_cli_redacts_error_details_after_the_session_closes(self):
        import contextlib
        import io
        from sy_wharf import cli
        from sy_wharf.common import WharfError

        class Leaky:
            auth = None

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def cookie_values(self):
                return [INFRA_TOKEN]

        def boom(api, args):
            raise WharfError("WHARF_IMAGE_DEPLOY_UNCERTAIN", "结果未知", note="echo " + INFRA_TOKEN, steps=[])

        err = io.BytesIO()
        out = io.BytesIO()
        real_err, real_out = sys.stderr, sys.stdout
        sys.stderr, sys.stdout = type("S", (), {"buffer": err})(), type("S", (), {"buffer": out})()
        try:
            with mock.patch.object(cli, "dispatch", boom):
                code = cli.main(["instance-targets", "--business", "qzy", "--app", "app"], session=Leaky)
        finally:
            sys.stderr, sys.stdout = real_err, real_out
        self.assertEqual((code, out.getvalue()), (1, b""))
        self.assertEqual(json.loads(err.getvalue())["note"], "echo [redacted]")
        self.assertNotIn(INFRA_TOKEN, err.getvalue().decode())

    def test_missing_token_is_auth_required_not_an_empty_result(self):
        self.auth.SESSIONS["wharf"].token = ""
        with self.session() as api:
            from sy_wharf.common import WharfError
            with self.assertRaises(WharfError) as err:
                api.get("/api/dev/app/list", {"keyword": "repo"})
        self.assertEqual(err.exception.code, "AUTH_REQUIRED")


class BuildFlow(Harness):
    def setUp(self):
        super().setUp()
        self.repo = self.home / "repo"
        (self.repo / ".git").mkdir(parents=True)
        import subprocess
        subprocess.run(["git", "-C", str(self.repo), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "remote", "add", "origin", "git@gitlab.sy.soyoung.com:grp/repo.git"], check=True)

    def test_build_preview_has_zero_side_effects(self):
        r = self.invoke("build", "--repo", str(self.repo), "--branch", "master")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual((out["code"], out["outcome"], out["preview"], out["submission"], out["final"]),
                         ("WHARF_BUILD_PREVIEWED", "not_submitted", True, None, None))
        self.assertEqual((out["pipeline"]["id"], out["plan"]["version"]["commit_id"], out["plan"]["remark"]), (457, COMMIT, "构建 master"))
        self.assertEqual(self.wharf.posts, [])
        # 预览只读：不调用 me()，plan.user 取 sy-sso 已验证的账号；profile 一次都不打。
        self.assertEqual(self.wharf.profile_calls, 0)
        self.assertEqual(out["plan"]["user"], "tester")
        validate(out, "build.schema.json")

    def test_build_ambiguous_pipelines_exit_three_with_candidates(self):
        self.wharf.pipelines.append({"id": 458, "kind": 1, "name": "备用", "tag": "master", "remark": ""})
        r = self.invoke("build", "--repo", str(self.repo), "--branch", "master")
        self.assertEqual((r.returncode, r.stdout), (3, ""))
        err = json.loads(r.stderr)
        self.assertEqual((err["code"], [c["id"] for c in err["candidates"]]), ("AMBIGUOUS", [457, 458]))
        r = self.invoke("build", "--repo", str(self.repo), "--branch", "master", "--pipeline", "458")
        self.assertEqual((r.returncode, json.loads(r.stdout)["pipeline"]["id"]), (0, 458))
        self.assertEqual(self.wharf.posts, [])

    def test_build_execute_submits_then_waits_to_terminal_state(self):
        # 创建后第一轮仍 pending，第二轮变为成功：等待只打到终态为止。
        self.wharf.build_steps = {"status": 0, "phase": "pending", "started_at": 1, "finished_at": 0, "timelines": []}
        polls = []
        real_reply = self.wharf.reply
        def flipping_reply(handler, payload, status=200):
            if isinstance(payload, dict) and "steps" in payload:
                polls.append(1)
                if len(polls) >= 2:
                    self.wharf.builds[0]["status"] = 3
                    payload = {"steps": {"status": 3, "phase": "succeeded", "started_at": 1, "finished_at": 2, "timelines": []}}
            return real_reply(handler, payload, status)
        self.wharf.reply = flipping_reply
        argv = ["build", "--repo", str(self.repo), "--branch", "master", "--wait", "--timeout", "20s", "--poll-interval", "1s",
                "--execute", "--idempotency-key", "k-flow"]
        r = self.invoke(*argv)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(len(self.wharf.posts), 1)
        self.assertEqual((out["submission"]["outcome"], out["submission"]["build_id"]), ("succeeded", 180287))
        self.assertEqual(out["final"]["finished"], True)
        self.assertEqual(out["outcome"], "succeeded")
        self.assertGreaterEqual(len(polls), 2)
        self.assertEqual(sum(call[0] == "/api/dev/pipeline/info" for call in self.wharf.gets), 2)
        validate(out, "build.schema.json")

    def test_build_rechecks_branch_head_before_submission(self):
        original = self.wharf.reply

        def move_head(handler, payload, status=200):
            response = original(handler, payload, status)
            if isinstance(payload, dict) and "pipeline" in payload:
                self.wharf.commits = [{"commit_id": "d" * 40}]
            return response

        self.wharf.reply = move_head
        result = self.invoke("build", "--repo", str(self.repo), "--branch", "master", "--execute", "--idempotency-key", "k-moved")
        self.assertEqual((result.returncode, result.stdout, json.loads(result.stderr)["outcome"]), (1, "", "not_submitted"))
        self.assertEqual(self.wharf.posts, [])

    def test_build_rejects_bad_poll_interval_before_submission(self):
        r = self.invoke("build", "--repo", str(self.repo), "--branch", "master", "--wait", "--poll-interval", "5m",
                        "--execute", "--idempotency-key", "k-poll")
        self.assertEqual((r.returncode, json.loads(r.stderr)["code"]), (2, "INVALID_INPUT"))
        self.assertEqual(self.wharf.posts, [])

    def test_build_execute_failed_wait_keeps_submission(self):
        self.wharf.builds = []
        original = self.wharf.ack
        def failed(path, body):
            ack = original(path, body)
            self.wharf.builds[0]["status"] = 4
            self.wharf.build_steps = {"status": 4, "phase": "failed", "started_at": 1, "finished_at": 2, "timelines": []}
            return ack
        self.wharf.ack = failed
        r = self.invoke("build", "--repo", str(self.repo), "--branch", "master", "--wait", "--timeout", "20s", "--poll-interval", "1s",
                        "--execute", "--idempotency-key", "k-fail")
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        err = json.loads(r.stderr)
        self.assertEqual((err["code"], err["outcome"], err["submission"]["outcome"], err["final"]["build"]["status"]),
                         ("WHARF_BUILD_FAILED", "succeeded", "succeeded", 4))


class ShipFlow(Harness):
    def setUp(self):
        super().setUp()
        self.wharf.builds = [build_row()]
        self.wharf.targets = [target_row()]

    def test_ship_preview_has_zero_side_effects(self):
        r = self.invoke("ship", "--business", "qzy", "--app", "app", "--build-id", "180287", "--env", "test", "--instance", "test-rpc")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual((out["code"], out["outcome"], out["plan"]["eligible"], out["instances"]), ("WHARF_SHIP_PREVIEWED", "not_submitted", True, []))
        self.assertEqual(self.wharf.posts, [])
        self.assertEqual(self.wharf.profile_calls, 0)
        validate(out, "ship.schema.json")

    def test_ship_execute_reports_submitted_and_effective_columns(self):
        # 目标当前镜像与构建镜像不同，部署记录读回为 20 但实例版本未变：已提交 ≠ 已生效。
        self.wharf.targets = [target_row(tag="master-old")]
        self.wharf.images[9001]["tag"] = "master-old"
        self.wharf.builds[0]["images"][0]["tag"] = "master-old"
        argv = ["ship", "--business", "qzy", "--app", "app", "--build-id", "180287", "--env", "test", "--instance", "test-rpc",
                "--execute", "--idempotency-key", "k-ship"]
        r = self.invoke(*argv)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual((out["code"], out["outcome"]), ("WHARF_SHIP_SUBMITTED", "succeeded"))
        row = out["instances"][0]
        # 提交成功且记录读回为 20；但实例当前镜像仍是旧值，所以 effective=false：已提交不等于已生效。
        self.assertEqual((row["instance"], row["submitted"], row["deployment_submitted"], row["effective"]), ("test-rpc", "succeeded", True, False))
        # 一次预览计划加一次提交前复核，不再为执行重算整份计划。
        self.assertEqual(sum(call[0] == "/api/dev/image/info" for call in self.wharf.gets), 2)
        self.assertEqual(json.loads(self.invoke(*argv).stdout)["instances"], out["instances"])
        validate(out, "ship.schema.json")

    def test_ship_partial_second_rejected_still_reads_targets(self):
        self.wharf.targets.append(target_row(instance="test-consumer", tag="master-aaaa"))
        calls = []
        def fail_post(path, body):
            calls.append(body["instances"][0]["instance"])
            return (403, {}) if len(calls) == 2 else (None, None)
        self.wharf.fail_post = fail_post
        argv = ["ship", "--business", "qzy", "--app", "app", "--build-id", "180287", "--env", "test", "--instance", "test-rpc",
                "--instance", "test-consumer", "--execute", "--idempotency-key", "k-partial-ship"]
        r = self.invoke(*argv)
        self.assertEqual(r.returncode, 1)
        err = json.loads(r.stderr)
        self.assertEqual((err["code"], err["outcome"]), ("WHARF_IMAGE_DEPLOY_REJECTED", "partial"))
        self.assertEqual([(i["instance"], i["submitted"]) for i in err["instances"]], [("test-consumer", "succeeded"), ("test-rpc", "rejected")])
        self.assertEqual(err["instances"][0]["deployment_submitted"], True)
        validate({k: v for k, v in err.items() if k != "message"}, "ship.schema.json")


class Alignments(Harness):
    def test_build_id_and_image_id_may_be_given_together(self):
        # 参考 image_deploy.go:128-157：--build-id 与 --image-id 同时给出时校验镜像属于该构建。
        self.wharf.builds = [build_row()]
        self.wharf.builds[0]["images"].append(dict(self.wharf.builds[0]["images"][0], id=9002, image="registry.example.invalid/grp/repo:other"))
        self.wharf.images[9002] = dict(self.wharf.images[9001], id=9002, image="registry.example.invalid/grp/repo:other")
        self.wharf.targets = [target_row(tag="other")]
        from sy_wharf.image_deploy import deploy_image
        from sy_wharf.common import WharfError
        with self.session() as api:
            image = deploy_image(api, {"business": "qzy", "app": "app"}, 180287, 9002)
            self.assertEqual(image["id"], 9002)
        r = self.invoke("image-deploy", "--business", "qzy", "--app", "app", "--build-id", "180287", "--image-id", "9002",
                        "--env", "test", "--instance", "test-rpc", "--remark", "部署构建版本")
        self.assertEqual((r.returncode, json.loads(r.stdout)["plan"]["image"]["id"]), (0, 9002), r.stderr)
        # 镜像 ID 不属于该构建的产物列表：预检失败，不请求 image/info。
        with self.session() as api:
            self.wharf.builds[0]["images"] = [self.wharf.builds[0]["images"][0]]
            self.wharf.gets.clear()
            with self.assertRaises(WharfError) as err:
                deploy_image(api, {"business": "qzy", "app": "app"}, 180287, 9002)
            self.assertEqual(err.exception.code, "WHARF_IMAGE_DEPLOY_PREFLIGHT")
            self.assertEqual([g for g in self.wharf.gets if g[0] == "/api/dev/image/info"], [], "must stop before image/info")
        r = self.invoke("image-deploy", "--business", "qzy", "--app", "app", "--env", "test", "--instance", "test-rpc", "--remark", "部署构建版本")
        self.assertEqual(json.loads(r.stderr)["code"], "INVALID_INPUT")

    def test_terminal_requires_container(self):
        r = self.invoke("pod-terminal", "--business", "qzy", "--app", "app", "--instance", "test-rpc", "--pod", "x")
        self.assertEqual((r.returncode, json.loads(r.stderr)["code"]), (2, "INVALID_INPUT"))
        self.assertEqual(self.wharf.gets, [])

    def test_keyword_rejects_blank_and_url_edge_cases(self):
        from sy_wharf.client import url_target
        from sy_wharf.common import WharfError
        for bad in ("https://wharf.sy.soyoung.com/dev/app/qzy/app/instance/test-rpc?", "https://u:p@wharf.sy.soyoung.com/dev/app/qzy/app/instance/test-rpc"):
            with self.subTest(bad=bad), self.assertRaises(WharfError):
                url_target(bad)
        self.assertEqual(url_target("https://wharf.sy.soyoung.com/dev/app/qzy/app/instance/test-rpc?active=pods")["instance"], "test-rpc")
        for blank in (" ", "   "):
            r = self.invoke("locate", "--keyword", blank)
            self.assertEqual(json.loads(r.stderr)["code"], "INVALID_INPUT")
        # 参考 targets.go:364-367 只拒绝空关键字，纯空白仍会发给服务端；与 locate 的规则不同。
        r = self.invoke("deploy-issues", "--keyword", " ")
        self.assertEqual((r.returncode, json.loads(r.stdout)["issues"]), (0, []))

    def test_repository_identity_accepts_userinfo_and_matches(self):
        # 参考 discovery.go:26-58 + discovery_test.go:101：user:pass@host/repo.git 可用，userinfo 不进入结果。
        self.wharf.app_list[0]["gitrepo_http"] = "https://private-user:private-password@gitlab.sy.soyoung.com/grp/repo.git"
        r = self.invoke("locate", "--git-url", "https://gitlab.sy.soyoung.com/grp/repo.git")
        self.assertEqual((r.returncode, json.loads(r.stdout)["match"]), (0, "repository"), r.stderr)
        self.assertNotIn("private-", r.stdout)
        from sy_wharf.discovery import repository_identity
        self.assertEqual(repository_identity("https://user:pw@gitlab.sy.soyoung.com:443/grp/repo.git"), "gitlab.sy.soyoung.com/grp/repo")
        self.assertEqual(repository_identity("ssh://git@gitlab.sy.soyoung.com:22/grp/repo.git"), "gitlab.sy.soyoung.com/grp/repo")
        self.assertEqual(repository_identity("https://gitlab.sy.soyoung.com:8443/grp/repo.git"), "gitlab.sy.soyoung.com:8443/grp/repo")
        for bad in ("https://gitlab.sy.soyoung.com/grp/repo.git?", "https://gitlab.sy.soyoung.com/grp/repo.git#x", "https://gitlab.sy.soyoung.com/repo"):
            with self.subTest(bad=bad), self.assertRaises(Exception):
                repository_identity(bad)

    def test_workorder_url_requires_https_prefix_and_no_trailing_query(self):
        from sy_wharf.workorder import workorder_id
        from sy_wharf.common import WharfError
        self.assertEqual(workorder_id("https://wharf.sy.soyoung.com/workorder/19792"), 19792)
        for bad in ("http://wharf.sy.soyoung.com/workorder/19792", "https://wharf.sy.soyoung.com/workorder/19792?",
                    "https://u:p@wharf.sy.soyoung.com/workorder/19792", "https://wharf.sy.soyoung.com/workorder/19792?x=1"):
            with self.subTest(bad=bad), self.assertRaises(WharfError):
                workorder_id(bad)

    def test_approval_readback_mismatch_keeps_observed_workorder(self):
        # 参考 workorder.go:280-291：读回不一致时保留 observed 供排障，而不是丢弃。
        self.wharf.workorders[19792] = workorder()
        self.wharf.ack = lambda path, body: {}
        r = self.invoke("workorder-approve", "--workorder", "19792", "--node", "1", "--decision", "approve", "--comment", "同意",
                        "--idempotency-key", "k-obs", "--execute")
        err = json.loads(r.stderr)
        self.assertEqual((r.returncode, err["code"], err["outcome"]), (1, "WHARF_APPROVAL_UNVERIFIED", "succeeded"))
        self.assertEqual((err["workorder"]["id"], err["workorder"]["nodes"][1]["status"]), (19792, "pending"))

    def test_unavailable_preview_is_non_zero_with_not_submitted(self):
        self.wharf.workorders[19792] = workorder(status=1)
        r = self.invoke("workorder-approve", "--workorder", "19792", "--node", "1", "--decision", "approve", "--comment", "同意")
        self.assertEqual((r.returncode, r.stdout, json.loads(r.stderr)["outcome"]), (1, "", "not_submitted"))
        self.assertEqual(self.wharf.posts, [])
