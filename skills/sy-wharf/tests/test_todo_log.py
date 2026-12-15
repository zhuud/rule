import json
import unittest

from test_reads import Harness, INFRA_TOKEN, PRIVATE
from test_writes import build_row, workorder

ESC = "\x1b"


def header(pod):
    # wharf internal/common/ansi/ansi.go:45-53 + workflows/log.go:53：标题带颜色转义，换行在复位码之前。
    return ESC + "[0;31m=============== " + pod + " ===============\n" + ESC + "[0m"


def todo_row(wid=19792, node=1, **extra):
    # wharf modules/workorder/cs/approve.go:17-42 ApproveListResp/ApproveListItem；status 取自 wp.status（services/approve.go:79,246）。
    return dict({"id": wid, "title": "发布示例", "business": {"uuid": "qzy", "name": "示例业务"}, "app": {"uuid": "app", "business": "qzy", "name": "示例应用"},
                 "kind": {"name": "deploy", "label": "部署", "type": "primary"}, "summary": "摘要",
                 "current_node": {"node": node, "node_name": "负责人审批", "targets": [{"uid": "tester", "name": "测试", "email": PRIVATE, "avatar": "", "open_id": PRIVATE}]},
                 "status": 0, "creator": {"uid": "alice", "name": "A", "email": PRIVATE, "avatar": "", "open_id": ""}, "created_at": 1700000000, "read": False}, **extra)


class Todo(Harness):
    def test_lists_pending_approvals_with_detail_and_approve_handles(self):
        self.wharf.todo = [todo_row(), todo_row(wid=19700, node=2, title="其他", read=True)]
        r = self.invoke("workorder-todo", "--pagesize", "10", "--app", "app")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual((out["code"], out["total"], out["page"], out["pagesize"]), ("WHARF_WORKORDER_TODO_FETCHED", 2, 1, 10))
        first = out["workorders"][0]
        self.assertEqual((first["id"], first["url"], first["current_node"]["node"], first["process_status"], first["read"]),
                         (19792, self.wharf.origin + "/workorder/19792", 1, 0, False))
        self.assertEqual(first["current_node"]["targets"], [{"uid": "tester", "name": "测试"}])
        self.assertEqual(out["workorders"][1]["current_node"]["node"], 2)
        path, query = self.wharf.gets[-1]
        self.assertEqual((path, query), ("/api/workorder/approval/listTodo", {"page": "1", "pagesize": "10", "app": "app"}))
        self.assertNotIn(PRIVATE, r.stdout)
        self.wharf.workorders[19792] = workorder()
        detail = json.loads(self.invoke("workorder-detail", "--workorder", str(first["id"])).stdout)["workorder"]
        self.assertEqual((detail["node"], detail["can_approve"]), (first["current_node"]["node"], True))

    def test_empty_list_and_bad_pagination(self):
        r = self.invoke("workorder-todo", "--page", "3")
        out = json.loads(r.stdout)
        self.assertEqual((r.returncode, out["page"], out["total"], out["workorders"]), (0, 1, 0, []))
        self.wharf.todo = [{"id": "x", "title": "t", "status": 0}]
        r = self.invoke("workorder-todo")
        self.assertEqual((r.returncode, json.loads(r.stderr)["code"]), (1, "INVALID_RESPONSE"))
        r = self.invoke("workorder-todo", "--pagesize", "101")
        self.assertEqual((r.returncode, json.loads(r.stderr)["code"]), (2, "INVALID_INPUT"))

    def test_server_rejection_and_expired_auth(self):
        self.wharf.errors["/api/workorder/approval/listTodo"] = 100001
        r = self.invoke("workorder-todo")
        err = json.loads(r.stderr)
        self.assertEqual((r.returncode, err["code"], err["wharf_code"], r.stdout), (1, "WHARF_REJECTED", 100001, ""))
        self.assertNotIn(PRIVATE, r.stderr)
        self.wharf.infra_token = "rotated-elsewhere"
        r = self.invoke("workorder-todo")
        self.assertEqual((r.returncode, json.loads(r.stderr)["code"]), (2, "AUTH_REQUIRED"))


class BuildLog(Harness):
    BASE = ("build-log", "--business", "qzy", "--app", "app", "--build-id", "180287")

    def setUp(self):
        super().setUp()
        self.wharf.builds = [build_row(status=4)]
        # BuildTimeline 带 pod（wharf internal/dao/wharf/model/tb_build.go:11-22）。
        self.wharf.build_steps = {"status": 4, "phase": "Failed", "message": "exit 1", "started_at": 1, "finished_at": 3,
                                  "timelines": [{"name": "clone", "pod": "wf-1-clone", "step": 1, "status": 3},
                                                {"name": "build", "pod": "wf-1-build", "step": 2, "status": 4}]}
        log = (header("wf-1-clone") + "Cloning https://deploy:s3cretpw@git.example.invalid/grp/repo.git\n"
               + header("wf-1-build") + "step 1\nexport DB_PASSWORD=hunter2\ncurl -H 'Authorization: Bearer abcdefghijklmnop'\n"
               + "cookie leak " + INFRA_TOKEN + "\nmkdir -p /app\nerror: boom\n")
        # MinIO 归档按 8 KiB 缓冲写出并补 NUL（workflows/log.go:102-109）。
        self.wharf.build_log = log.encode() + b"\x00" * 64

    def logs(self):
        return [p for p, _ in self.wharf.gets if p == "/api/dev/build/log/follow"]

    def test_tail_is_cleaned_masked_and_flagged(self):
        r = self.invoke(*self.BASE, "--tail-lines", "4")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual((out["code"], out["build"]["status_label"], out["pods"]), ("WHARF_BUILD_LOG_FETCHED", "failed", ["wf-1-clone", "wf-1-build"]))
        self.assertEqual((out["line_count"], out["total_lines"], out["truncated"], out["stream_error"]), (4, 9, True, None))
        self.assertTrue(out["log"].endswith("mkdir -p /app\nerror: boom"))
        self.assertNotIn(INFRA_TOKEN, r.stdout)
        self.assertIn("[redacted]", out["log"])
        full = json.loads(self.invoke(*self.BASE).stdout)
        for secret in ("hunter2", "abcdefghijklmnop", "s3cretpw", ESC, "\x00"):
            self.assertNotIn(secret, full["log"])
        self.assertIn("Cloning https://[redacted]@git.example.invalid/", full["log"])
        self.assertIn("export DB_PASSWORD=[redacted]", full["log"])
        self.assertIn("mkdir -p /app", full["log"])
        self.assertTrue(full["log"].startswith("=============== wf-1-clone ===============\n"))
        self.assertGreaterEqual(full["redacted_lines"], 3)
        self.assertFalse(full["truncated"])
        _, query = [g for g in self.wharf.gets if g[0] == "/api/dev/build/log/follow"][-1]
        self.assertEqual(query, {"business": "qzy", "app": "app", "build_id": "180287"})

    def test_step_slices_its_pod_section(self):
        out = json.loads(self.invoke(*self.BASE, "--step", "build").stdout)
        self.assertEqual(out["step"], {"name": "build", "pod": "wf-1-build", "status": 4})
        self.assertTrue(out["log"].startswith("step 1\n"))
        self.assertNotIn("Cloning", out["log"])
        r = self.invoke(*self.BASE, "--step", "nope")
        self.assertEqual((r.returncode, json.loads(r.stderr)["code"], json.loads(r.stderr)["steps"]), (1, "NOT_FOUND", ["clone", "build"]))

    def test_running_build_is_refused_before_streaming(self):
        self.wharf.builds = [build_row(status=2)]
        r = self.invoke(*self.BASE)
        self.assertEqual((r.returncode, json.loads(r.stderr)["code"], r.stdout), (1, "WHARF_BUILD_LOG_UNAVAILABLE", ""))
        self.assertEqual(self.logs(), [])

    def test_server_rejection_envelope_and_trailer(self):
        self.wharf.log_envelope = {"errorCode": 104400, "errorMsg": PRIVATE}
        r = self.invoke(*self.BASE)
        self.assertEqual((r.returncode, json.loads(r.stderr)["code"], json.loads(r.stderr)["wharf_code"]), (1, "WHARF_REJECTED", 104400))
        self.wharf.log_envelope = {"errorCode": 100048, "errorMsg": "deny"}
        self.assertEqual(json.loads(self.invoke(*self.BASE).stderr)["code"], "PERMISSION_DENIED")
        self.assertNotIn(PRIVATE, r.stderr)
        self.wharf.log_envelope = None
        # 推流开始后出错，gin 在已写正文后追加 JSON 信封（services/build.go:544-557 + errcode/gin.go:109-112）。
        self.wharf.build_log = (header("wf-1-build") + "partial\n").encode() + b'{"errorCode":100001,"errorMsg":"x","responseData":null}'
        out = json.loads(self.invoke(*self.BASE).stdout)
        self.assertEqual((out["log"], out["stream_error"]), ("=============== wf-1-build ===============\npartial", {"wharf_code": 100001}))

    def test_expired_auth(self):
        self.wharf.infra_token = "rotated-elsewhere"
        r = self.invoke(*self.BASE)
        self.assertEqual((r.returncode, json.loads(r.stderr)["code"]), (2, "AUTH_REQUIRED"))

    def test_large_log_stays_within_output_contract(self):
        self.wharf.build_log = (header("wf-1-build") + ("x" * 20000 + "\n") * 200 + ('"\\\t' * 3000 + "\n") * 400).encode()
        r = self.invoke(*self.BASE, "--tail-lines", "5000")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertLess(len(r.stdout.encode()), 1 << 20)
        out = json.loads(r.stdout)
        self.assertTrue(out["truncated"])
        self.assertLessEqual(len(out["log"].encode()), 256 << 10)

    def test_build_status_failure_points_to_log(self):
        r = self.invoke("build-status", "--business", "qzy", "--app", "app", "--build-id", "180287")
        out = json.loads(r.stdout)
        self.assertEqual(out["log_hint"], {"command": "build-log", "build_id": 180287, "step": "build"})
        self.wharf.builds = [build_row(status=3)]
        self.wharf.build_steps.update(status=3)
        self.assertNotIn("log_hint", json.loads(self.invoke("build-status", "--business", "qzy", "--app", "app", "--build-id", "180287").stdout))


if __name__ == "__main__":
    unittest.main()
