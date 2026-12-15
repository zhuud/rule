"""Cases pinned to the Wharf server source (kit/wharf, kit/wharf-webshell); each cites the file the fake mirrors."""
import argparse
import json
from unittest import mock

from test_image_deploy import target_row, provider
from test_reads import COMMIT, Harness
from test_writes import build_row, workorder


class ServerContract(Harness):
    def args(self, *argv):
        from sy_wharf.cli import parser
        return parser().parse_args(list(argv))

    def run_execute(self, argv):
        from sy_wharf.cli import execute_once, dispatch
        args = self.args(*argv)
        with self.session() as api:
            return execute_once(api, args, lambda frozen: dispatch(api, frozen))

    def create_argv(self, *more):
        return ["build-create", "--business", "qzy", "--app", "app", "--branch", "master", "--pipeline", "457", "--remark", "构建 master", *more]

    def test_build_create_reads_back_id_because_server_returns_empty_object(self):
        # wharf controllers/build.go ActionCreate 返回 gin.H{}：构建 ID 只能按提交前基线之后的唯一同意图记录读回。
        self.wharf.builds = [build_row(bid=180100, remark="构建 master")]
        with self.session() as api:
            from sy_wharf import build
            preview = build.run(api, self.args(*self.create_argv()))
        out = self.run_execute(self.create_argv("--execute", "--plan", preview["plan"]["plan_id"], "--idempotency-key", "k-new"))
        self.assertEqual((out["code"], out["verified"], out["build_id"]), ("WHARF_BUILD_SUBMITTED", True, 180288))
        self.assertEqual(self.wharf.posts[-1][1].get("build_id"), None)
        original = self.wharf.ack
        def twin(path, body):
            original(path, body)
            return original(path, body)
        self.wharf.ack = twin
        from sy_wharf.common import WharfError
        with self.assertRaises(WharfError) as err:
            self.run_execute(self.create_argv("--execute", "--plan", preview["plan"]["plan_id"], "--idempotency-key", "k-twin"))
        self.assertEqual((err.exception.code, err.exception.details["outcome"], err.exception.details["build_id"]),
                         ("WHARF_BUILD_UNVERIFIED", "succeeded", None))

    def test_branch_search_is_anchored_beyond_the_twenty_result_window(self):
        # wharf services/app.go GitBranches：keyword 交给 GitLab 搜索，只取前 20 条。
        self.wharf.branches = [{"name": "master-%02d" % i, "last_commit": {"commit_id": "b" * 40}} for i in range(25)] + \
                              [{"name": "master", "last_commit": {"commit_id": COMMIT}}]
        with self.session() as api:
            from sy_wharf import build
            out = build.run(api, self.args("build-options", "--business", "qzy", "--app", "app", "--branch", "master"))
        self.assertEqual(out["branches"], [{"name": "master", "commit_id": COMMIT}])
        self.assertEqual([q for p, q in self.wharf.gets if p == "/api/dev/app/gitBranches"][-1]["keyword"], "^master$")

    def test_build_list_status_choices_and_failure_reason(self):
        row = build_row(status=4)
        row["error"] = "step build failed"
        self.wharf.builds = [row]
        with self.session() as api:
            from sy_wharf import build
            out = build.run(api, self.args("build-list", "--business", "qzy", "--app", "app", "--status", "4"))
        self.assertEqual((out["builds"][0]["status_label"], out["builds"][0]["error"]), ("failed", "step build failed"))
        from sy_wharf.common import WharfError
        with self.assertRaises(WharfError):
            self.args("build-list", "--business", "qzy", "--app", "app", "--status", "1")

    def deploy_argv(self, *more):
        return ["image-deploy", "--business", "qzy", "--app", "app", "--env", "test", "--instance", "test-rpc", "--build-id", "180287",
                "--remark", "部署构建版本", *more]

    def test_image_deploy_ack_is_keyed_by_instance_with_workorder_status(self):
        # wharf modules/dev/cs/image.go ImageDeployResp / services/image.go imageDeployCreateWorkorder。
        self.wharf.builds = [build_row()]
        self.wharf.targets = [target_row(workflows=[{"wid": 7, "name": "测试审批", "remark": "", "providers": [provider("mode", required=False)]}])]
        preview = json.loads(self.invoke(*self.deploy_argv("--workorder-template", "7")).stdout)
        self.assertTrue(preview["plan"]["eligible"], preview["plan"]["reasons"])
        def auto(path, body):
            self.wharf.next_deploy += 1
            self.wharf.deploy_records[self.wharf.next_deploy] = {"deploy_id": self.wharf.next_deploy, "workorder_id": 66, "instance": "test-rpc",
                                                                 "status": 10, "env": {"name": "test"}, "ns": "go-rpc", "image_id": 9001,
                                                                 "version": {"branch": "master", "commit_id": COMMIT, "tag": ""}}
            return 200, {"instances": {"test-rpc": {"instance": "test-rpc", "error": "", "wid": 66, "workorder_status": "auto-approved",
                                                     "deploy_id": self.wharf.next_deploy}}}
        self.wharf.fail_post = auto
        out = json.loads(self.invoke(*self.deploy_argv("--workorder-template", "7", "--execute", "--plan", preview["plan"]["plan_id"],
                                                       "--idempotency-key", "k-auto")).stdout)
        self.assertEqual((out["verified"], out["steps"][0]["workorder_status"], out["steps"][0]["workorder_id"]), (True, "auto-approved", 66))

    def test_deploy_record_image_id_must_match(self):
        # wharf modules/dev/cs/deploy.go DeployInfo.image_id
        self.wharf.builds = [build_row()]
        self.wharf.targets = [target_row()]
        preview = json.loads(self.invoke(*self.deploy_argv()).stdout)
        original = self.wharf.ack
        def other(path, body):
            ack = original(path, body)
            self.wharf.deploy_records[ack["instances"]["test-rpc"]["deploy_id"]]["image_id"] = 1
            return ack
        self.wharf.ack = other
        r = self.invoke(*self.deploy_argv("--execute", "--plan", preview["plan"]["plan_id"], "--idempotency-key", "k-img"))
        self.assertEqual(json.loads(r.stderr)["code"], "WHARF_IMAGE_DEPLOY_UNVERIFIED")

    def test_targets_read_image_tag_and_can_not_reason(self):
        # wharf modules/dev/cs/instance.go InstanceCanDeployItem / InstanceCanDeployItemImage
        self.wharf.builds = [build_row()]
        row = target_row(can=False)
        row["can_not_reason"] = "实例存在未完成的部署任务"
        self.wharf.targets = [row]
        out = json.loads(self.invoke("instance-targets", "--business", "qzy", "--app", "app", "--env", "test").stdout)
        target = out["targets"][0]
        self.assertEqual((target["can_not_reason"], target["containers"][0]["image_tag"], target["containers"][0]["managed"]),
                         ("实例存在未完成的部署任务", "master-aaaa", True))
        row["workload"] = "StatefulSet"
        r = self.invoke("instance-targets", "--business", "qzy", "--app", "app", "--env", "test")
        self.assertEqual(json.loads(r.stderr)["code"], "INVALID_RESPONSE")

    def test_prefer_branches_follow_server_unanchored_wildcard(self):
        # wharf services/image.go preferBranchMatched：精确相等，或含 * 时 * -> .* 的不锚定正则。
        from sy_wharf.image_deploy import prefer_matched
        v = {"branch": "hotfix/release/x", "commit_id": COMMIT, "tag": ""}
        self.assertTrue(prefer_matched(v, ["release/*"]))
        self.assertFalse(prefer_matched(v, ["release/x"]))
        self.assertTrue(prefer_matched({"branch": "", "commit_id": "", "tag": "v1"}, [":tag"]))
        self.assertFalse(prefer_matched(v, ["(*"]))

    def test_workorder_nodes_use_node_key_and_node_zero_is_refused(self):
        # wharf internal/cs/workorder.go WorkorderNodeInfo；modules/workorder/cs/approve.go Node binding:"required"
        data = workorder()
        data["workorder"]["nodes"]["nodes"][2].update(status="failed", error="deploy failed", note="自动执行")
        data["workorder"]["status"] = 2
        self.wharf.workorders[19792] = data
        out = json.loads(self.invoke("workorder-detail", "--workorder", "19792").stdout)
        self.assertEqual([n["node"] for n in out["workorder"]["nodes"]], ["开始", "负责人审批", "发布", "结束"])
        self.assertEqual((out["workorder"]["nodes"][2]["error"], out["workorder"]["nodes"][2]["note"]), ("deploy failed", "自动执行"))
        r = self.invoke("workorder-approve", "--workorder", "19792", "--node", "0", "--decision", "approve", "--comment", "同意")
        self.assertEqual(json.loads(r.stderr)["code"], "INVALID_INPUT")
        r = self.invoke("workorder-detail", "--workorder", str(2 ** 31))
        self.assertEqual(json.loads(r.stderr)["code"], "INVALID_INPUT")

    def test_pm_issue_ids_are_int32(self):
        # wharf modules/dev/cs/vendor.go Ids []int32
        r = self.invoke("deploy-issues", "--id", str(2 ** 31))
        self.assertEqual(json.loads(r.stderr)["code"], "INVALID_INPUT")

    def test_deny_error_codes_are_permission_denied(self):
        # wharf internal/common/errcode/errcode.go DenyMustAppViewer = 100048
        from sy_wharf.client import envelope
        from sy_wharf.common import WharfError
        for code, expected in ((100048, "PERMISSION_DENIED"), (100001, "WHARF_REJECTED")):
            with self.subTest(code=code), self.assertRaises(WharfError) as err:
                envelope(json.dumps({"errorCode": code, "errorMsg": "x", "responseData": {}}).encode())
            self.assertEqual((err.exception.code, err.exception.details["wharf_code"]), (expected, code))


class TerminalKeepalive(Harness):
    def test_empty_binary_echo_does_not_end_the_session(self):
        # wharf-webshell business/websocket/webshell-client.go Read：空帧被原样回成空的二进制帧。
        from sy_wharf import terminal
        frames = iter([b"", b"hello", ""])
        written = []

        class Sock:
            readable = True
            def fileno(self): return 99
            def read(self): return next(frames)
            def write(self, data): written.append(data)
            def close(self): pass

        api = mock.Mock()
        api.websocket.return_value = Sock()
        out_buffer = mock.Mock()
        fake_sys = mock.Mock()
        fake_sys.stdin.isatty.return_value = True
        fake_sys.stdout.isatty.return_value = True
        fake_sys.stdin.fileno.return_value = 0
        fake_sys.stdout.fileno.return_value = 1
        fake_sys.stdout.buffer = out_buffer
        with mock.patch.multiple(terminal, sys=fake_sys, import_module=mock.Mock(),
                                 resolve=mock.Mock(return_value=({"instance": "test-rpc"}, {"pod": "p", "container": "c"}))), \
                mock.patch.object(terminal.termios, "tcgetattr"), mock.patch.object(terminal.termios, "tcsetattr"), \
                mock.patch.object(terminal.tty, "setraw"), mock.patch.object(terminal.os, "get_terminal_size", return_value=(80, 24)), \
                mock.patch.object(terminal.select, "select", return_value=([], [], [])):
            terminal.run(api, argparse.Namespace(timeout="15s"))
        out_buffer.write.assert_called_once_with(b"hello")
