"""Exact users, requirement bug stats and single-entry schedule edit/delete against an in-process fake PM.

The fake sits at the sy-sso AppSession seam, so transport decoding, writer binding, the ledger and the CLI
all run for real. Every handler cites the pm-server source it mirrors (read-only checkout).
"""
import copy
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sy_pm import cli
from sy_pm.common import PMError
from sy_pm.transport import Session

ORIGIN = "https://pm.example.invalid"
ME = "sample.account"
PRIVATE = "fixture-cookie-never-output"
TMP = {"id": 1, "name": "系统模版", "content": {"3": "M3-开发", "5": "M5-测试"}}
USERS = [("sample.account", "样例"), ("lin", "小林"), ("chen", "小陈"), ("gone", "离职者")]


def entry(ident, describe, user, start, end, workload, sub_task_id=3):
    # 字段与 tempDetail 的 list 行一致（EloquentSchedulingRepository.php:567-583）。
    return {"id": ident, "issue_id": 23, "scheme_id": 1, "sub_task_id": sub_task_id, "describe": describe,
            "user_name": user, "start_time": start, "end_time": end, "workload": workload, "start_date": None,
            "done_date": None, "actual_hour": "0.00", "status": "0", "status_txt": "未开始",
            "displayName": dict(USERS).get(user, ""), "is_del": 0}


class FakePM:
    def __init__(self):
        self.entries = {15: entry(15, "接口开发", "lin", "2028-03-01", "2028-03-01", "1.00"),
                        16: entry(16, "联调", "chen", "2028-03-02", "2028-03-03", "2.00", 5)}
        self.calls, self.syncs, self.oplog = [], 0, 0
        self.expired = False
        self.before_write = None
        self.ignore_writes = False
        self.bug_counts = {"total_bug": "5", "open_bug": "1", "sure_bug": "1", "resolve_bug": "2", "close_bug": "0"}
        self.bug_list_total = 0
        self.reject = {}

    def handle(self, path, body):
        self.calls.append((path, copy.deepcopy(body)))
        if self.expired:
            return {"code": -999, "message": "登录失效"}  # AuthToken.php:101-107
        if path in self.reject:
            return {"data": [], "code": self.reject[path], "message": "bad request"}
        data = getattr(self, "_" + path.rsplit("/", 1)[1].replace("-", "_"))(body)
        if isinstance(data, dict) and data.get("code") == 500:
            # SchedulingController.php:29-31 等：仓储返回 code 时原样作为业务码。
            return {"data": [], "code": 500, "message": data["msg"]}
        return {"data": data, "code": 0, "message": "操作完成！"}  # ResponseTrait.php:71-73

    def _const(self, body):
        return {"current_user": {"name": "样例", "nick_name": ME}}

    def _get_detail(self, body):
        assert body["issue_key"] in ("PM-23", "23")
        return {"key": "PM-23", "issue_id": "23", "summary": "需求", "issuetype": {"name": "产品需求"},
                "status": {"name": "开发中"}, "customfield_12463": "SY-P-19", "token": PRIVATE}

    def _get_exact_user(self, body):
        # explode(',') 后 whereIn nick_name，不过滤在职状态（CommonController.php:283-292、EloquentCommonRepository.php:1293-1302）。
        wanted = {name.lower() for name in body["text"].split(",")}
        return [{"key": n, "name": n, "displayName": d, "emailAddress": PRIVATE} for n, d in USERS if n.lower() in wanted]

    def _get_bug_info(self, body):
        assert body == {"issue_id": 23}  # pi.ID = 需求数字 ID（CommonController.php:314-340）
        return self.bug_counts

    def _get_list(self, body):
        return {"data": [], "meta": {"pagination": {"current_page": 1, "per_page": body["per_page"], "total": self.bug_list_total}}}

    def _live(self):
        return [e for e in self.entries.values() if e["issue_id"] == 23 and not e["is_del"]]

    def _temp_detail(self, body):
        # EloquentSchedulingRepository.php:458-607：没有任何未删除排期时读 $info['scheme_id'] 抛错并返回 []（:529）；
        # 传 id 时只保留该记录所在里程碑。
        live = self._live()
        if not live:
            return []
        rows = [e for e in live if not body.get("id") or e["id"] == body["id"]]
        keep = {str(e["sub_task_id"]) for e in rows} if body.get("id") else set(TMP["content"])
        detail = [{"sub_task_id": k, "sub_task_name": v,
                   "list": [{f: x for f, x in e.items() if f != "is_del"} for e in rows if str(e["sub_task_id"]) == k]}
                  for k, v in TMP["content"].items() if k in keep]
        return {"tmp": copy.deepcopy(TMP), "detail": detail}

    def _write_hook(self):
        if self.before_write:
            self.before_write(self)

    def _find(self, body):
        e = self.entries.get(body.get("id"))
        return e if e and e["issue_id"] == body.get("issue_id") and not e["is_del"] else None

    def _save(self, body):
        # saveScheduling（EloquentSchedulingRepository.php:611-800）：带 id 时按 issue_id+id+is_del=0 取记录，
        # 编辑时工时超过 2 拒绝；负责人/工时/起止变化时回写需求（:748-751）。
        self._write_hook()
        info = self._find(body)
        if not info:
            return {"code": 500, "msg": "不能保存排期：排期不存在或者不是当前需求的"}
        if float(body.get("workload", 0)) > 2:
            return {"code": 500, "msg": "不能保存排期：排期周期不能大于2天"}
        data = {k: v for k, v in body.items() if k in ("id", "issue_id", "describe", "user_name", "start_time", "end_time", "workload")}
        if not self.ignore_writes:
            info.update(data)
        if {"user_name", "workload", "start_time", "end_time"} & set(body):
            self.syncs += 1
        return dict(data, is_transition=False, plan_start_time="2028-03-01", plan_tc_time="", plan_test_time="",
                    plan_online_time="", plan_workload_total="3", real_workload_total="0")

    def _del(self, body):
        # del（EloquentSchedulingRepository.php:809-880）需 issue_id、scheme_id 非空；软删除后回写需求，控制器记操作日志。
        self._write_hook()
        if not body.get("issue_id") or not body.get("scheme_id"):
            return {"code": 500, "msg": "参数异常：不能为空scheme_id"}
        info = self._find(body)
        if not info:
            return {"code": 500, "msg": "不能删除排期：排期不存在或者不是当前需求的"}
        if not self.ignore_writes:
            info["is_del"] = 1
        self.syncs += 1
        self.oplog += 1
        return dict({k: v for k, v in info.items()}, plan_start_time="", plan_workload_total="2")


class FakeAuth:
    def __init__(self, server):
        self.server, self.user, self.origin, self.guards = server, ME, ORIGIN, []

    def post_json(self, path, body):
        return json.dumps(self.server.handle(path, json.loads(json.dumps(body)))).encode()

    def identity_guard(self, expected):
        self.guards.append(expected)

    def cookie_values(self):
        return [PRIVATE]


class WireSession(Session):
    def __init__(self, server):
        super().__init__()
        self.server = server

    def __enter__(self):
        self.auth = FakeAuth(self.server)
        self.origin = ORIGIN
        return self


class ScheduleEditTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        env = patch.dict(os.environ, HOME=temp.name)
        env.start()
        self.addCleanup(env.stop)
        self.pm = FakePM()

    def run_cli(self, *argv):
        out, err = io.BytesIO(), io.BytesIO()
        with redirect_stdout(io.TextIOWrapper(out, encoding="utf-8")), redirect_stderr(io.TextIOWrapper(err, encoding="utf-8")):
            rc = cli.main(list(argv), session=lambda **kw: WireSession(self.pm))
            stdout, stderr = out.getvalue(), err.getvalue()
        self.assertNotIn(PRIVATE.encode(), stdout + stderr)
        return rc, json.loads(stdout) if stdout else None, json.loads(stderr) if stderr else None

    def writes(self):
        return [path for path, _ in self.pm.calls if path in ("/api/scheduling/save", "/api/scheduling/del")]

    def ledger(self):
        return self.home / ".local/state/sy-pm/operations.sqlite3"

    # --- users --exact -------------------------------------------------------------------------
    def test_users_exact_success_rejection_and_auth(self):
        rc, out, _ = self.run_cli("users", "--exact", "lin,LIN,gone")
        self.assertEqual((rc, out), (0, [{"name": "lin", "display_name": "小林"}, {"name": "gone", "display_name": "离职者"}]))
        self.assertEqual(self.pm.calls[-1], ("/api/issue/get-exact-user", {"text": "lin,LIN,gone"}))
        rc, _, err = self.run_cli("users", "--exact", "a b")
        self.assertEqual((rc, err["code"]), (2, "INVALID_INPUT"))
        self.pm.reject["/api/issue/get-exact-user"] = 400  # CommonController.php:284-287
        rc, _, err = self.run_cli("users", "--exact", "lin")
        self.assertEqual((rc, err["code"], err["pm_code"]), (1, "PM_REJECTED", 400))
        self.pm.expired = True
        rc, _, err = self.run_cli("users", "--exact", "lin")
        self.assertEqual((rc, err["code"]), (2, "AUTH_REQUIRED"))

    # --- bug-stats -----------------------------------------------------------------------------
    def test_bug_stats_success_rejection_and_auth(self):
        rc, out, _ = self.run_cli("bug-stats", "--issue", "PM-23")
        self.assertEqual(rc, 0)
        self.assertEqual({k: out[k] for k in ("issue_key", "issue_id", "issue_code", "total", "open", "confirmed", "resolved", "closed", "other")},
                         {"issue_key": "PM-23", "issue_id": "23", "issue_code": "SY-P-19", "total": 5, "open": 1,
                          "confirmed": 1, "resolved": 2, "closed": 0, "other": 1})
        self.assertNotIn("/api/issue/get-list", [p for p, _ in self.pm.calls])
        self.pm.reject["/api/common/get-bug-info"] = 400  # CommonController.php:315-318
        rc, _, err = self.run_cli("bug-stats", "--issue", "PM-23")
        self.assertEqual((rc, err["code"]), (1, "PM_REJECTED"))
        self.pm.reject.clear()
        self.pm.expired = True
        rc, _, err = self.run_cli("bug-stats", "--issue", "PM-23")
        self.assertEqual((rc, err["code"]), (2, "AUTH_REQUIRED"))

    def test_bug_stats_zero_is_cross_checked_against_bug_list(self):
        # SQL 异常时服务端返回全零（CommonController.php:334-335），不能当作零缺陷。
        self.pm.bug_counts = {"total_bug": 0, "open_bug": 0, "sure_bug": 0, "resolve_bug": 0, "close_bug": 0}
        rc, out, _ = self.run_cli("bug-stats", "--issue", "PM-23")
        self.assertEqual((rc, out["total"]), (0, 0))
        self.pm.bug_list_total = 3
        rc, _, err = self.run_cli("bug-stats", "--issue", "PM-23")
        self.assertEqual((rc, err["code"]), (1, "INVALID_RESPONSE"))
        self.pm.bug_counts = dict(self.pm.bug_counts, total_bug=1, open_bug=2)
        self.assertEqual(self.run_cli("bug-stats", "--issue", "PM-23")[2]["code"], "INVALID_RESPONSE")

    # --- schedule-del --------------------------------------------------------------------------
    def test_delete_preview_has_zero_side_effects(self):
        rc, out, _ = self.run_cli("schedule-del", "--issue", "PM-23", "--id", "15")
        self.assertEqual((rc, out["outcome"], out["verified"], out["action"], out["after"]), (0, "preview", False, "delete", None))
        self.assertEqual((out["before"]["describe"], out["before"]["milestone"], out["before"]["user_name"]), ("接口开发", "M3-开发", "lin"))
        self.assertEqual(out["request"], {"issue_id": 23, "scheme_id": 1, "id": 15})
        self.assertTrue(any("软删除" in s for s in out["side_effects"]) and any("回写需求" in s for s in out["side_effects"]))
        self.assertRegex(out["plan_hash"], "^[0-9a-f]{64}$")
        self.assertEqual((self.writes(), self.pm.syncs, self.ledger().exists()), ([], 0, False))
        rc, _, err = self.run_cli("schedule-del", "--issue", "PM-23", "--id", "99")
        self.assertEqual((rc, err["code"], err["outcome"]), (1, "NOT_FOUND", "not_attempted"))

    def test_delete_execute_verifies_and_is_idempotent(self):
        plan = self.run_cli("schedule-del", "--issue", "PM-23", "--id", "15")[1]["plan_hash"]
        argv = ("schedule-del", "--issue", "PM-23", "--id", "15", "--execute", plan, "--idempotency-key", "del-15")
        rc, out, _ = self.run_cli(*argv)
        self.assertEqual((rc, out["outcome"], out["verified"], out["current"]), (0, "verified", True, None))
        self.assertEqual(out["steps"], [{"action": "delete", "id": 15, "outcome": "verified"}])
        self.assertEqual(out["requirement_sync"], {"plan_workload_total": "2"})
        self.assertEqual((self.writes(), self.pm.entries[15]["is_del"], self.pm.entries[16]["is_del"]), (["/api/scheduling/del"], 1, 0))
        self.assertEqual((self.pm.syncs, self.pm.oplog), (1, 1))
        self.assertEqual(self.run_cli(*argv), (0, out, None))
        self.assertEqual(self.writes(), ["/api/scheduling/del"])

    def test_delete_last_entry_reads_back_empty_detail(self):
        del self.pm.entries[16]
        plan = self.run_cli("schedule-del", "--issue", "PM-23", "--id", "15")[1]["plan_hash"]
        rc, out, _ = self.run_cli("schedule-del", "--issue", "PM-23", "--id", "15", "--execute", plan, "--idempotency-key", "last")
        self.assertEqual((rc, out["verified"]), (0, True))

    def test_delete_refuses_when_entry_changed_since_preview(self):
        plan = self.run_cli("schedule-del", "--issue", "PM-23", "--id", "15")[1]["plan_hash"]
        self.pm.entries[15]["end_time"] = "2028-03-04"
        rc, _, err = self.run_cli("schedule-del", "--issue", "PM-23", "--id", "15", "--execute", plan, "--idempotency-key", "k1")
        self.assertEqual((rc, err["code"], err["outcome"], err["steps"]), (1, "PLAN_CHANGED", "not_attempted", []))
        self.assertEqual(self.writes(), [])

    def test_delete_server_rejection_and_auth_expired(self):
        plan = self.run_cli("schedule-del", "--issue", "PM-23", "--id", "15")[1]["plan_hash"]
        self.pm.before_write = lambda pm: pm.entries[15].update(is_del=1)
        rc, _, err = self.run_cli("schedule-del", "--issue", "PM-23", "--id", "15", "--execute", plan, "--idempotency-key", "k2")
        self.assertEqual((rc, err["code"], err["pm_code"], err["outcome"], err["verified"]), (1, "PM_REJECTED", 500, "rejected", False))
        self.pm.before_write = None
        self.pm.entries[15]["is_del"] = 0
        self.pm.expired = True
        rc, _, err = self.run_cli("schedule-del", "--issue", "PM-23", "--id", "15", "--execute", plan, "--idempotency-key", "k3")
        self.assertEqual((rc, err["code"]), (2, "AUTH_REQUIRED"))
        self.pm.expired = False
        self.assertEqual(self.pm.entries[15]["is_del"], 0)

    def test_delete_unverified_when_read_back_still_finds_entry(self):
        plan = self.run_cli("schedule-del", "--issue", "PM-23", "--id", "15")[1]["plan_hash"]
        self.pm.ignore_writes = True
        rc, _, err = self.run_cli("schedule-del", "--issue", "PM-23", "--id", "15", "--execute", plan, "--idempotency-key", "k4")
        self.assertEqual((rc, err["code"], err["outcome"], err["steps"][0]["outcome"]), (1, "RECONCILE_REQUIRED", "unverified", "succeeded"))
        rc, _, err = self.run_cli("schedule-del", "--issue", "PM-23", "--id", "15", "--execute", plan, "--idempotency-key", "k4")
        self.assertEqual(err["code"], "RECONCILE_REQUIRED")
        self.assertEqual(self.writes(), ["/api/scheduling/del"])

    # --- schedule-edit -------------------------------------------------------------------------
    def test_edit_preview_shows_diff_side_effects_and_writes_nothing(self):
        rc, out, _ = self.run_cli("schedule-edit", "--issue", "PM-23", "--id", "15", "--user", "chen", "--start", "2028-03-06",
                                  "--end", "2028-03-07", "--workload", "2")
        self.assertEqual((rc, out["outcome"], out["action"]), (0, "preview", "edit"))
        self.assertEqual(out["diff"], {"user_name": {"before": "lin", "after": "chen"},
                                       "start_time": {"before": "2028-03-01", "after": "2028-03-06"},
                                       "end_time": {"before": "2028-03-01", "after": "2028-03-07"},
                                       "workload": {"before": "1.00", "after": 2.0}})
        self.assertEqual(out["request"], {"id": 15, "issue_id": 23, "user_name": "chen", "start_time": "2028-03-06",
                                          "end_time": "2028-03-07", "workload": 2.0})
        self.assertTrue(any("回写需求" in s for s in out["side_effects"]))
        rc, out, _ = self.run_cli("schedule-edit", "--issue", "PM-23", "--id", "15", "--describe", "接口开发与自测")
        self.assertEqual((rc, list(out["diff"])), (0, ["describe"]))
        self.assertTrue(any("不回写需求" in s for s in out["side_effects"]))
        self.assertEqual((self.writes(), self.pm.syncs, self.ledger().exists()), ([], 0, False))

    def test_edit_input_guards(self):
        for extra, code in ((("--start", "2028-03-05", "--end", "2028-03-05"), "INVALID_INPUT"),
                            (("--workload", "3"), "INVALID_INPUT"), (("--describe", "接口开发"), "INVALID_INPUT"),
                            (("--end", "2028-02-01", "--workload", "1"), "INVALID_INPUT"), ((), "INVALID_INPUT"),
                            (("--user", "nobody"), "NOT_FOUND")):
            rc, _, err = self.run_cli("schedule-edit", "--issue", "PM-23", "--id", "15", *extra)
            self.assertEqual((err["code"], err["outcome"]), (code, "not_attempted"), extra)
        rc, _, err = self.run_cli("schedule-edit", "--issue", "PM-23", "--id", "15", "--describe", "x", "--idempotency-key", "k")
        self.assertEqual(err["code"], "INVALID_INPUT")
        self.assertEqual(self.writes(), [])

    def test_edit_execute_verifies_and_is_idempotent(self):
        base = ("schedule-edit", "--issue", "PM-23", "--id", "15", "--user", "chen", "--workload", "0.5")
        plan = self.run_cli(*base)[1]["plan_hash"]
        argv = (*base, "--execute", plan, "--idempotency-key", "edit-15")
        rc, out, _ = self.run_cli(*argv)
        self.assertEqual((rc, out["outcome"], out["verified"], out["steps"][0]["outcome"]), (0, "verified", True, "verified"))
        self.assertEqual((out["current"]["user_name"], out["current"]["workload"]), ("chen", 0.5))
        self.assertEqual(self.pm.calls[[p for p, _ in self.pm.calls].index("/api/scheduling/save")][1],
                         {"id": 15, "issue_id": 23, "user_name": "chen", "workload": 0.5})
        self.assertEqual((self.writes(), self.pm.syncs), (["/api/scheduling/save"], 1))
        self.assertEqual(self.run_cli(*argv), (0, out, None))
        self.assertEqual(self.writes(), ["/api/scheduling/save"])
        rc, _, err = self.run_cli(*base, "--execute", plan, "--idempotency-key", "edit-15b")
        self.assertEqual((err["code"], err["outcome"]), ("INVALID_INPUT", "not_attempted"))
        self.assertEqual(self.writes(), ["/api/scheduling/save"])

    def test_edit_server_rejection_auth_and_unverified(self):
        base = ("schedule-edit", "--issue", "PM-23", "--id", "15", "--describe", "新描述")
        plan = self.run_cli(*base)[1]["plan_hash"]
        self.pm.before_write = lambda pm: pm.entries[15].update(is_del=1)
        rc, _, err = self.run_cli(*base, "--execute", plan, "--idempotency-key", "e1")
        self.assertEqual((rc, err["code"], err["outcome"]), (1, "PM_REJECTED", "rejected"))
        self.pm.before_write = None
        self.pm.entries[15]["is_del"] = 0
        self.pm.expired = True
        rc, _, err = self.run_cli(*base, "--execute", plan, "--idempotency-key", "e2")
        self.assertEqual((rc, err["code"]), (2, "AUTH_REQUIRED"))
        self.pm.expired = False
        self.pm.ignore_writes = True
        rc, _, err = self.run_cli(*base, "--execute", plan, "--idempotency-key", "e3")
        self.assertEqual((err["code"], err["outcome"], err["current"]["describe"]), ("RECONCILE_REQUIRED", "unverified", "接口开发"))
        self.assertEqual(self.pm.entries[15]["describe"], "接口开发")

    def test_transport_whitelists_single_entry_bodies(self):
        session = WireSession(self.pm).__enter__()
        session.bind_writer(ME)
        for call, body in ((session.schedule_update, {"id": 15, "issue_id": 23, "scheme_id": 1, "describe": "x"}),
                           (session.schedule_update, {"id": 15, "issue_id": 23}),
                           (session.schedule_update, {"issue_id": 23, "describe": "x"}),
                           (session.schedule_delete, {"id": 15, "issue_id": 23, "scheme_id": 1, "is_last": 1}),
                           (session.schedule_delete, {"issue_id": 23, "scheme_id": 1})):
            with self.assertRaises(PMError) as caught:
                call(body)
            self.assertEqual(caught.exception.code, "INVALID_INPUT")
        self.assertEqual(self.writes(), [])


if __name__ == "__main__":
    unittest.main()
