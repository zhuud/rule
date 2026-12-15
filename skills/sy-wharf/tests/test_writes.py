import json
from unittest import mock

from test_reads import COMMIT, DIGEST, Harness, PRIVATE

SUBMIT = ("--execute", "--idempotency-key", "local-intent-1")


def build_row(bid=180287, status=3, user="tester", remark="构建 master"):
    return {"build_id": bid, "version": {"branch": "master", "commit_id": COMMIT, "tag": ""}, "pipeline": {"pipeline_id": 457, "name": "默认", "tag": "master"},
            "remark": remark, "creator": {"uid": user, "name": "测试"}, "created_at": 1, "start_at": 2, "end_at": 3, "status": status,
            "images": [{"id": 9001, "image": "registry.example.invalid/grp/repo:master-aaaa", "hash": DIGEST, "tag": "master-aaaa",
                        "version": {"branch": "master", "commit_id": COMMIT, "tag": ""}}], "artifact": PRIVATE}


def workorder(node=1, status=0, can=True, creator="tester", **extra):
    return {"workorder": {"id": 19792, "title": "发布示例", "kind": {"name": "deploy", "label": "部署"}, "business": {"uuid": "qzy", "name": "示例业务"},
                          "app": {"uuid": "app", "name": "示例应用", "business": "qzy"}, "creator": {"uid": creator, "name": "测试"}, "summary": "",
                          "status": status, "node": node, "can_approve": can, "can_substitute": False,
                          "nodes": {"nodes": [{"node": "开始", "type": "begin", "status": "accept", "enable_submit": False, "exec_by_system": False},
                                              {"node": "负责人审批", "status": "pending", "enable_submit": True, "exec_by_system": False},
                                              {"node": "发布", "status": "pending", "enable_submit": True, "exec_by_system": False},
                                              {"node": "结束", "type": "end", "status": "pending", "enable_submit": False, "exec_by_system": True}]},
                          "providers": {"app": "app", "env": "test", "instance": "test-rpc", "deployId": 430042, "merged": None},
                          "created_at": 1, "updated_at": 2, "channel": "", "email": PRIVATE, **extra}}


class Builds(Harness):
    def setUp(self):
        super().setUp()
        self.repo = None

    def args(self, *argv):
        from sy_wharf.cli import parser
        return parser().parse_args(list(argv))

    def create(self, *more):
        return self.args("build-create", "--business", "qzy", "--app", "app", "--branch", "master", "--pipeline", "457", "--remark", "构建 master", *more)

    def test_build_options_and_list(self):
        with self.session() as api:
            from sy_wharf import build
            opts = build.run(api, self.args("build-options", "--business", "qzy", "--app", "app", "--branch", "master"))
            self.assertEqual((opts["branches"][0]["commit_id"], opts["pipelines"][0]["id"]), (COMMIT, 457))
            self.wharf.builds = [build_row()]
            listing = build.run(api, self.args("build-list", "--business", "qzy", "--app", "app", "--status", "3"))
            self.assertEqual((listing["total"], listing["builds"][0]["status_label"]), (1, "succeeded"))
            self.assertNotIn(PRIVATE, json.dumps(listing))
            self.assertEqual(self.wharf.gets[-1][1]["status"], "3")

    def test_build_create_preview_has_zero_side_effects(self):
        with self.session() as api:
            from sy_wharf import build
            out = build.run(api, self.create())
        self.assertEqual((out["code"], out["outcome"], out["preview"]), ("WHARF_BUILD_PREVIEWED", "not_submitted", True))
        self.assertEqual(out["plan"]["version"]["commit_id"], COMMIT)
        self.assertTrue(out["plan"]["eligible"])
        self.assertRegex(out["plan"]["plan_id"], r"^[a-f0-9]{64}$")
        self.assertEqual(self.wharf.posts, [])
        self.assertFalse(any(m == "POST" for m, _ in self.auth.SESSIONS["wharf"].calls))
        import pathlib
        with open(str(pathlib.Path(__file__).resolve().parents[1] / "schema/build-create.schema.json")) as handle:
            self.assertIn("plan", json.load(handle)["properties"])

    def test_build_create_execute_reads_back_and_replays_from_ledger(self):
        with self.session() as api:
            from sy_wharf import build
            preview = build.run(api, self.create())
        before = len(self.wharf.posts)
        argv = ["build-create", "--business", "qzy", "--app", "app", "--branch", "master", "--pipeline", "457", "--remark", "构建 master",
                "--execute", "--plan", preview["plan"]["plan_id"], "--idempotency-key", "k-build-1"]
        r = self.invoke(*argv)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual((out["code"], out["outcome"], out["verified"]), ("WHARF_BUILD_SUBMITTED", "succeeded", True))
        self.assertEqual(out["build_id"], 180287)
        self.assertEqual(len(self.wharf.posts), before + 1)
        self.assertEqual(json.loads(self.invoke(*argv).stdout), out)
        self.assertEqual(len(self.wharf.posts), before + 1)
        r = self.invoke(*argv[:-1], "k-build-2")
        self.assertEqual((r.returncode, len(self.wharf.posts)), (0, before + 2))
        conflict = self.invoke(*(argv[:-4] + ["--remark", "另一个备注", argv[-2], argv[-1]]))
        self.assertEqual(json.loads(conflict.stderr)["code"], "KEY_CONFLICT")
        self.assertEqual(len(self.wharf.posts), before + 2)

    def run_execute(self, argv):
        """Run a write with --execute through the ledger so the writer identity is bound first."""
        from sy_wharf.cli import execute_once, dispatch
        args = self.args(*argv)
        with self.session() as api:
            return execute_once(api, args, lambda frozen: dispatch(api, frozen))

    def test_build_create_plan_mismatch_and_changed_sha_do_not_submit(self):
        with self.session() as api:
            from sy_wharf import build
            preview = build.run(api, self.create())
        from sy_wharf.common import WharfError
        with self.assertRaises(WharfError) as err:
            self.run_execute(["build-create", "--business", "qzy", "--app", "app", "--branch", "master", "--pipeline", "457", "--remark", "构建 master",
                              "--execute", "--plan", "f" * 64, "--idempotency-key", "k-stale"])
        self.assertEqual((err.exception.code, err.exception.details["outcome"]), ("WHARF_BUILD_UNAVAILABLE", "not_submitted"))
        self.assertEqual(self.wharf.posts, [])
        self.wharf.commits = [{"commit_id": "d" * 40}]
        with self.assertRaises(WharfError) as err:
            self.run_execute(["build-create", "--business", "qzy", "--app", "app", "--branch", "master", "--pipeline", "457", "--remark", "构建 master",
                              "--execute", "--plan", preview["plan"]["plan_id"], "--idempotency-key", "k-changed"])
        self.assertEqual((err.exception.code, err.exception.details["outcome"]), ("WHARF_BUILD_UNAVAILABLE", "not_submitted"))
        self.assertEqual(self.wharf.posts, [])
        with self.session() as api:
            from sy_wharf import build
            new_plan = build.run(api, self.create())["plan"]["plan_id"]
        self.assertNotEqual(new_plan, preview["plan"]["plan_id"])

    def test_build_create_unknown_and_unverified_outcomes(self):
        with self.session() as api:
            from sy_wharf import build
            preview = build.run(api, self.create())
        base = ["build-create", "--business", "qzy", "--app", "app", "--branch", "master", "--pipeline", "457", "--remark", "构建 master"]
        from sy_wharf.common import WharfError
        self.wharf.fail_post = lambda path, body: ("network", None)
        with self.assertRaises(WharfError) as err:
            self.run_execute(base + ["--execute", "--plan", preview["plan"]["plan_id"], "--idempotency-key", "k-unknown"])
        self.assertEqual((err.exception.code, err.exception.details["outcome"]), ("WHARF_BUILD_UNCERTAIN", "unknown"))
        with self.assertRaises(WharfError) as err:
            self.run_execute(base + ["--execute", "--plan", preview["plan"]["plan_id"], "--idempotency-key", "k-unknown"])
        self.assertEqual(err.exception.code, "RECONCILE_REQUIRED")
        self.wharf.fail_post = None
        self.wharf.ack = lambda path, body: {"unexpected": PRIVATE}
        with self.assertRaises(WharfError) as err:
            self.run_execute(base + ["--execute", "--plan", preview["plan"]["plan_id"], "--idempotency-key", "k-unv"])
        self.assertEqual(err.exception.code, "WHARF_BUILD_UNVERIFIED")
        self.assertNotIn(PRIVATE, str(err.exception) + json.dumps(err.exception.details))

    def test_build_status_wait_and_failure(self):
        self.wharf.builds = [build_row(status=2)]
        self.wharf.build_steps = {"status": 2, "phase": "running", "started_at": 1, "finished_at": 0, "timelines": [{"name": "build", "status": 2}]}
        with self.session() as api:
            from sy_wharf import build
            base = ["build-status", "--business", "qzy", "--app", "app", "--build-id", "180287"]
            out = build.run(api, self.args(*base))
            self.assertEqual((out["finished"], out["succeeded"]), (False, False))
            original, polls = api.get, []
            def finish(path, params=None, **kw):
                if path == "/api/dev/build/steps":
                    polls.append(1)
                    if len(polls) >= 2:
                        self.wharf.builds[0]["status"] = 3
                        self.wharf.build_steps.update(status=3)
                return original(path, params, **kw)
            with mock.patch.object(api, "get", side_effect=finish):
                out2 = build.run(api, self.args(*base, "--wait", "--timeout", "20s", "--poll-interval", "1s"))
            self.assertEqual((out2["finished"], out2["succeeded"]), (True, True))
            self.assertGreaterEqual(len(polls), 2)
            self.wharf.builds[0]["status"] = 4
            self.wharf.build_steps.update(status=4)
            from sy_wharf.common import WharfError
            with self.assertRaises(WharfError) as err:
                build.run(api, self.args(*base, "--wait", "--timeout", "3s", "--poll-interval", "1s"))
            self.assertEqual(err.exception.code, "WHARF_BUILD_FAILED")
            self.wharf.builds[0]["status"] = 2
            with self.assertRaises(WharfError) as err:
                build.run(api, self.args(*base, "--wait", "--timeout", "1s", "--poll-interval", "1s"))
            self.assertEqual(err.exception.code, "WHARF_BUILD_WAIT_INCOMPLETE")

    def test_build_list_is_one_page_and_zero_pagination_normalises(self):
        # 参考 build.go:185-219：只读一页，--page 0/--pagesize 0 归一化为 1/20；不再拉满 50 页。
        self.wharf.builds = [build_row(bid=180000 + i) for i in range(25)]
        with self.session() as api:
            from sy_wharf import build
            out = build.run(api, self.args("build-list", "--business", "qzy", "--app", "app"))
            self.assertEqual((out["page"], out["pagesize"], out["total"], len(out["builds"])), (1, 20, 25, 20))
            self.assertEqual(len([g for g in self.wharf.gets if g[0] == "/api/dev/build/list"]), 1)
            out = build.run(api, self.args("build-list", "--business", "qzy", "--app", "app", "--page", "0", "--pagesize", "0"))
            self.assertEqual((out["page"], out["pagesize"]), (1, 20))
            out = build.run(api, self.args("build-list", "--business", "qzy", "--app", "app", "--page", "2", "--pagesize", "100"))
            self.assertEqual((out["page"], out["pagesize"], len(out["builds"])), (2, 100, 0))
            self.wharf.gets.clear()
            found = build.find_build(api, {"business": "qzy", "app": "app"}, 180010)
            self.assertEqual((found["build_id"], self.wharf.gets[-1][1]["pagesize"], len(self.wharf.gets)), (180010, "100", 1))

    def test_pipeline_without_kind_zero_is_supported(self):
        # 参考 c2b28b9：无参数的 kind 0 流水线可用；kind 缺失或带参数则不可用。
        del self.wharf.pipeline_info["pipeline"]["kind"]
        with self.session() as api:
            from sy_wharf import build
            out = build.run(api, self.create())
        self.assertEqual((out["plan"]["eligible"], out["plan"]["reasons"], out["plan"]["pipeline"]["kind"]), (False, ["unsupported_pipeline_kind"], 0))
        for params in (None, {}, [], [{"name": "branch"}], {"branch": "x"}, ' {"branch":"x"} '):
            with self.subTest(params=params), self.session() as api:
                self.wharf.pipeline_info["pipeline"].update(kind=0, params=params)
                out = build.run(api, self.create())
                self.assertEqual(out["plan"]["eligible"], params in (None, {}, []))

    def test_build_status_pending_is_not_terminal(self):
        # wharf consts/argo-workflow.go:7-12：只有 0/2 继续等待；6 为跳过（终态），1 不存在。
        self.wharf.builds = [build_row(status=6)]
        self.wharf.build_steps = {"status": 6, "phase": "Skipped", "message": "", "started_at": 1, "finished_at": 2,
                                  "timelines": [{"name": "build", "step": 1, "template": "kaniko-executor", "status": 6, "message": "skipped"}]}
        with self.session() as api:
            from sy_wharf import build
            from sy_wharf.common import WharfError
            out = build.run(api, self.args("build-status", "--business", "qzy", "--app", "app", "--build-id", "180287"))
            self.assertEqual((out["finished"], out["succeeded"], out["build"]["status_label"]), (True, False, "skipped"))
            self.assertEqual(out["steps"]["timelines"][0]["template"], "kaniko-executor")
            self.wharf.builds = [build_row(status=1)]
            with self.assertRaises(WharfError) as err:
                build.run(api, self.args("build-status", "--business", "qzy", "--app", "app", "--build-id", "180287"))
            self.assertEqual(err.exception.code, "INVALID_RESPONSE")


class Workorders(Harness):
    def args(self, *argv):
        from sy_wharf.cli import parser
        return parser().parse_args(list(argv))

    def setUp(self):
        super().setUp()
        self.wharf.workorders[19792] = workorder()

    def test_detail_and_preview(self):
        r = self.invoke("workorder-detail", "--workorder", "https://wharf.sy.soyoung.com/workorder/19792")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["workorder"]["node"], 1)
        self.assertNotIn(PRIVATE, r.stdout)
        r = self.invoke("workorder-approve", "--workorder", "19792", "--node", "1", "--decision", "approve", "--comment", "同意")
        out = json.loads(r.stdout)
        self.assertEqual((out["code"], out["outcome"], out["node_name"]), ("WHARF_APPROVAL_PREVIEWED", "not_submitted", "负责人审批"))
        self.assertEqual(self.wharf.posts, [])

    def test_approve_execute_reads_back_original_node(self):
        def approved(path, body):
            self.assertEqual(body, {"wid": "19792", "node": 1, "accepted": True, "comment": "同意"})
            data = workorder(node=2)
            data["workorder"]["nodes"]["nodes"][1].update(status="accept", operator={"uid": "tester", "name": "测试"}, comment="同意")
            self.wharf.workorders[19792] = data
            return {}
        self.wharf.ack = approved
        r = self.invoke("workorder-approve", "--workorder", "19792", "--node", "1", "--decision", "approve", "--comment", "同意", *SUBMIT)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual((out["code"], out["outcome"], out["verified"], out["steps"][0]["verified"]), ("WHARF_APPROVAL_SUBMITTED", "succeeded", True, True))

    def test_approve_unavailable_rejected_and_unverified(self):
        self.wharf.workorders[19792] = workorder(can=False)
        r = self.invoke("workorder-approve", "--workorder", "19792", "--node", "1", "--decision", "approve", "--comment", "同意")
        # 计划不可用不是成功：stdout 为空，stderr 带 not_submitted，退出码非零。
        self.assertEqual((r.returncode, r.stdout, json.loads(r.stderr)["code"], json.loads(r.stderr)["outcome"]), (1, "", "WHARF_APPROVAL_UNAVAILABLE", "not_submitted"))
        self.wharf.workorders[19792] = workorder()
        self.wharf.fail_post = lambda path, body: (403, {})
        r = self.invoke("workorder-approve", "--workorder", "19792", "--node", "1", "--decision", "reject", "--comment", "驳回", *SUBMIT)
        self.assertEqual((r.returncode, json.loads(r.stderr)["code"], json.loads(r.stderr)["outcome"]), (1, "WHARF_APPROVAL_REJECTED", "rejected"))
        self.wharf.fail_post = None
        self.wharf.ack = lambda path, body: {}
        r = self.invoke("workorder-approve", "--workorder", "19792", "--node", "1", "--decision", "approve", "--comment", "同意", "--idempotency-key", "k-2", "--execute")
        self.assertEqual(json.loads(r.stderr)["code"], "WHARF_APPROVAL_UNVERIFIED")
        again = self.invoke("workorder-approve", "--workorder", "19792", "--node", "1", "--decision", "approve", "--comment", "同意", "--idempotency-key", "k-2", "--execute")
        self.assertEqual((again.returncode, json.loads(again.stderr)["code"]), (1, "RECONCILE_REQUIRED"))
        self.assertEqual(len(self.wharf.posts), 2)

    def approved(self):
        data = workorder(node=3)
        for n in data["workorder"]["nodes"]["nodes"][1:3]:
            n.update(status="accept", operator={"uid": "leader", "name": "负责人"}, comment="同意")
        self.wharf.workorders[19792] = data

    def test_workorder_deploy_preview_eligible_then_execute_partial(self):
        self.approved()
        self.wharf.deploy_records[430042] = {"deploy_id": 430042, "workorder_id": 19792, "instance": "test-rpc", "status": 10, "env": {"name": "test"}, "ns": "go-rpc",
                                             "cluster": {"name": "测试集群"}, "version": {"branch": "master", "commit_id": COMMIT, "tag": ""}}
        self.wharf.instances["test-rpc"] = {"instance": {"instance": "test-rpc", "deploying_id": 430042, "ns": "go-rpc", "env": {"name": "test"}, "cluster": {"name": "测试集群"}}}
        r = self.invoke("workorder-deploy", "--workorder", "19792")
        out = json.loads(r.stdout)
        self.assertTrue(out["plan"]["eligible"])
        self.assertEqual(self.wharf.posts, [])
        self.wharf.instances["test-rpc"]["instance"]["deploying_id"] = 0
        r = self.invoke("workorder-deploy", "--workorder", "19792", "--execute", "--plan", out["plan"]["plan_id"], "--idempotency-key", "k-dep")
        self.assertEqual(json.loads(r.stderr)["code"], "WHARF_DEPLOY_PREFLIGHT_FAILED")
        self.assertEqual(self.wharf.posts, [])
        self.wharf.instances["test-rpc"]["instance"]["deploying_id"] = 430042
        self.wharf.fail_post = lambda path, body: (403, {"errorCode": 403})
        refused = self.invoke("workorder-deploy", "--workorder", "19792", "--execute", "--plan", out["plan"]["plan_id"],
                              "--idempotency-key", "k-denied")
        failure = json.loads(refused.stderr)
        self.assertEqual((refused.returncode, failure["code"], failure["outcome"]), (1, "WHARF_DEPLOY_REJECTED", "rejected"))
        self.wharf.fail_post = None
        r = self.invoke("workorder-deploy", "--workorder", "19792", "--execute", "--plan", out["plan"]["plan_id"], "--idempotency-key", "k-dep2")
        self.assertEqual(r.returncode, 0, r.stderr)
        done = json.loads(r.stdout)
        self.assertEqual((done["code"], done["outcome"], done["steps"][0]["submission_verified"]), ("WHARF_DEPLOY_SUBMITTED", "succeeded", True))

    def test_workorder_deploy_not_creator_or_not_ready_is_unavailable(self):
        self.wharf.workorders[19792] = workorder(creator="someone-else")
        self.wharf.deploy_records[430042] = {"deploy_id": 430042, "workorder_id": 19792, "instance": "test-rpc", "status": 20, "env": {"name": "test"}, "ns": "go-rpc",
                                             "cluster": {"name": "测试集群"}, "version": {"branch": "master", "commit_id": COMMIT, "tag": ""}}
        out = json.loads(self.invoke("workorder-deploy", "--workorder", "19792").stdout)
        self.assertEqual((out["plan"]["eligible"], out["steps"][0]["outcome"]), (False, "skipped"))
        self.assertIn("current_user_is_not_creator", out["plan"]["reasons"])
        r = self.invoke("workorder-deploy", "--workorder", "19792", "--execute", "--plan", out["plan"]["plan_id"], "--idempotency-key", "k")
        self.assertEqual((json.loads(r.stderr)["code"], self.wharf.posts), ("WHARF_DEPLOY_UNAVAILABLE", []))
