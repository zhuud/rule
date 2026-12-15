import argparse
import io
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sy_pm import aggregate, cli
from sy_pm.common import PMError

GANTT = "/api/statistics/get-user-gannt"
LIST = "/api/issue/get-list"
DETAIL = "/api/issue/get-detail"
USER = "/api/issue/get-user"
EXACT = "/api/issue/get-exact-user"
VIEW = "/api/issue/get-system-view-detail"
UPDATE = "/api/issue/update-status"
ORIGIN = "https://pm.example.invalid"
PRIVATE = "fixture-private-never-output"


def fake(*replies, by_path=None):
    """Queue replies in call order, or route by request path when by_path is given.

    by_path maps a path prefix to either one fixed reply or a list consumed in order; unrouted paths
    take the next queued reply. Routing by path keeps a fixture valid when the code under test adds a
    request, which is exactly how a schedule lookup now precedes the bug list.
    """
    api = Mock(spec_set=["origin", "me", "user", "post", "form", "cookie_values"])
    api.origin = ORIGIN
    api.me.return_value = "a"
    api.user = "a"
    api.cookie_values.return_value = []
    queue = list(replies)
    routes = {k: (list(v) if isinstance(v, list) else v) for k, v in (by_path or {}).items()}

    def post(path, body=None, *args, **kwargs):
        for prefix, reply in routes.items():
            if path.startswith(prefix):
                if isinstance(reply, list):
                    return reply.pop(0)
                return reply
        return queue.pop(0)

    api.post.side_effect = post
    return api


def empty_schedule():
    """The signed-in account's own schedule with no requirements in the window."""
    return {"data": [], "meta": {"pagination": {"current_page": 1, "per_page": 100, "total": 0}}}


def paged(rows, page=1, size=50, total=None):
    return {"data": rows, "meta": {"pagination": {"current_page": page, "per_page": size, "total": len(rows) if total is None else total}}}


def view():
    """「全部需求」系统视图：搜索框不带附加筛选。"""
    return {"search": [], "group_by": "", "order_by": "created DESC"}


def person(name):
    return {"name": name, "displayName": name.upper()}


def tree(account, days):
    task = {"type": 3, "key": "t", "name": "开发", "days": days}
    demand = {"type": 2, "key": "d", "name": "需求", "issue_key": "PM-23", "children": [task]}
    return {"type": 1, "key": account, "name": account.upper(), "children": [demand]}


def bug_row(key="PM-53", issue_key="PM-23", code="SY-T-19"):
    return {"key": key, "issue_id": key[3:], "customfield_12500": "SY-Bug-" + key[3:], "summary": "s", "issuetype": "Bug",
            "status": "open", "customfield_12501": issue_key, "customfield_12604": code}


def requirement(key="PM-23"):
    return {"key": key, "issue_id": key[3:], "summary": "需求", "issuetype": {"name": "技术需求"}, "status": {"name": "开发中"},
            "customfield_12463": "SY-T-19", "customfield_12483": "https://docs.example.invalid/prd", "customfield_12490": "2028-03-05"}


def bug_detail(key="PM-53"):
    return {"key": key, "issue_id": key[3:], "summary": "Bug", "issuetype": {"name": "Bug"}, "status": {"name": "已确认"},
            "customfield_12500": "SY-Bug-53", "customfield_12501": "PM-23", "customfield_12604": "SY-T-19",
            "customfield_12600": [person("x")], "customfield_11705": "2028-03-01", "token": PRIVATE}


class AggregateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parser = argparse.ArgumentParser()
        aggregate.register(cls.parser.add_subparsers(dest="command", required=True))

    def command(self, api, *argv):
        return aggregate.run(api, self.parser.parse_args(argv))

    def rejects(self, code, api, *argv):
        with self.assertRaises(PMError) as caught:
            self.command(api, *argv)
        self.assertEqual(caught.exception.code, code)
        self.assertNotIn(PRIVATE, str(caught.exception) + json.dumps(caught.exception.details, ensure_ascii=False))
        return caught.exception.details

    def test_schedule_resolves_unique_name_and_summarises_tasks(self):
        api = fake([person("lin")], {"key": "PM-23", "customfield_12463": "SY-T-19"})
        api.post.side_effect = [[person("lin")], paged([tree("lin", {"2028-03-02": "1.5", "2028-03-01": 0, "2028-03-03": ""})], 1, 20),
                                {"key": "PM-23", "customfield_12463": "SY-T-19"}]
        out = self.command(api, "schedule", "--user", "小林", "--range", "2028-03-01", "2028-03-07")
        self.assertEqual(api.post.call_args_list[0].args, (USER, {"text": "小林", "maxResults": 50}))
        self.assertEqual(api.post.call_args_list[1].args[1]["user_name"], ["lin"])
        self.assertEqual((out["user"], out["display_name"], out["start"], out["end"]), ("lin", "LIN", "2028-03-01", "2028-03-07"))
        self.assertEqual(out["tasks"], [{"date": "2028-03-01", "issue_code": "SY-T-19", "name": "开发", "workload": 0},
                                        {"date": "2028-03-02", "issue_code": "SY-T-19", "name": "开发", "workload": "1.5"}])
        api.me.assert_not_called()
        self.assertEqual(out["pagination"], {"current_page": 1, "per_page": 20, "total": 1})

    def test_schedule_json_keeps_raw_tree(self):
        api = fake([{"name": "lin", "displayName": "L"}], paged([tree("lin", {})], 1, 20), {"key": "PM-23", "customfield_12463": "SY-T-19"})
        out = self.command(api, "schedule", "--user", "lin", "--json")
        self.assertEqual((out["rows"][0]["key"], out["tasks"] if "tasks" in out else None), ("lin", None))
        self.assertEqual(out["rows"][0]["children"][0]["issue_code"], "SY-T-19")

    def test_schedule_ambiguous_name_exits_with_candidates_and_no_gantt(self):
        api = fake([], [person("lin1"), person("lin2")])
        details = self.rejects("AMBIGUOUS", api, "schedule", "--user", "lin")
        self.assertEqual(details["candidates"], [{"name": "lin1", "display_name": "LIN1"}, {"name": "lin2", "display_name": "LIN2"}])
        self.assertEqual([c.args[0] for c in api.post.call_args_list], [EXACT, USER])
        api = fake([person("lin"), person("lin")])
        self.rejects("AMBIGUOUS", api, "schedule", "--user", "lin")
        api = fake([], [])
        self.rejects("NOT_FOUND", api, "schedule", "--user", "nobody")
        self.assertEqual(api.post.call_count, 2)

    def test_schedule_exact_account_skips_capped_fuzzy_search(self):
        # get-exact-user 按完整账号 whereIn 查询，无 50 条上限（CommonController.php:283-292）。
        api = fake([person("lin"), person("LIN")], paged([], 1, 20, 0))
        out = self.command(api, "schedule", "--user", "lin", "--range", "2028-03-01", "2028-03-02")
        self.assertEqual((out["user"], out["tasks"]), ("lin", []))
        self.assertEqual(api.post.call_args_list[0].args, (EXACT, {"text": "lin"}))
        self.assertNotIn(USER, [c.args[0] for c in api.post.call_args_list])
        self.rejects("INVALID_RESPONSE", fake([person("lin2")]), "schedule", "--user", "lin")

    def test_schedule_window_validation(self):
        for argv in (("schedule", "--user", "a", "--range", "2028-03-02", "2028-03-01"),
                     ("schedule", "--user", "a", "--range", "2028-02-30", "2028-03-01"),
                     ("schedule", "--user", "a", "--page", "0")):
            api = fake()
            self.rejects("INVALID_INPUT", api, *argv)
            self.assertEqual(api.method_calls, [])
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.parser.parse_args(["schedule", "--user", "a", "--week", "--month"])

    def test_issue_resolves_key_id_code_and_url_to_summary_or_full(self):
        api = fake(requirement())
        out = self.command(api, "issue", "--ref", "PM-23")
        self.assertEqual((out["kind"], out["key"], out["code"], out["dates"], out["prd_url"]),
                         ("requirement", "PM-23", "SY-T-19", {"deadline": "2028-03-05"}, requirement()["customfield_12483"]))
        self.assertNotIn("description_html", out)
        api = fake(bug_detail())
        out = self.command(api, "issue", "--ref", "53")
        self.assertEqual((out["kind"], out["code"], out["assignees"], out["dates"]), ("bug", "SY-Bug-53", [{"name": "x", "display_name": "X"}], {"resolved_at": "2028-03-01"}))
        api = fake(requirement())
        out = self.command(api, "issue", "--ref", ORIGIN + "/pages/project/main/list/index?issue_id=PM-23", "--full")
        self.assertEqual((out["kind"], out["description_html"] if "description_html" in out else "absent"), ("requirement", "absent") if False else ("requirement", ""))
        api = fake(requirement(), by_path={GANTT: empty_schedule(), LIST: paged([bug_row()], 1, 50, 1), VIEW: view()})
        out = self.command(api, "issue", "--ref", "SY-T-19")
        calls = [(c.args[0], c.args[1]) for c in api.post.call_args_list]
        paths = [path for path, _ in calls]
        self.assertTrue(paths and set(paths[:paths.index(LIST)]) == {GANTT}, "schedule months first, then the bug list")
        self.assertEqual(paths[-1], DETAIL, "the detail lookup comes last")
        self.assertEqual(dict(calls)[DETAIL], {"project": "PM", "issue_key": "PM-23"})
        windows = [c.args[1]["task_time"] for c in api.post.call_args_list if c.args[0] == GANTT and "task_time" in c.args[1]]
        self.assertTrue(windows and all(start[:7] == end[:7] for start, end in windows), "each schedule request stays inside one calendar month")
        self.assertEqual(out["key"], "PM-23")

    def test_issue_code_uses_documented_bug_list_path_and_verifies_full_match(self):
        api = fake(requirement(), by_path={GANTT: empty_schedule(), LIST: paged([bug_row()], 1, 50, 1), VIEW: view()})
        self.command(api, "issue", "--ref", "SY-T-19")
        body = next(c.args[1] for c in api.post.call_args_list if c.args[0] == LIST)
        self.assertEqual([c["values"] for c in body["search"] if c["key"] == "customfield_12604"], ["SY-T-19"])
        api = fake(bug_detail())
        self.assertEqual(self.command(api, "issue", "--ref", ORIGIN + "/pages/bug/main/list/index?issue_id=PM-53")["kind"], "bug")

    def test_requirement_code_reuses_details_across_months_and_checks_later_bug_pages(self):
        schedule = paged([tree("a", {})], size=100)
        api = fake(requirement(), by_path={GANTT: schedule, LIST: [paged([bug_row()], size=1, total=2),
                                                                  paged([bug_row("PM-54", "PM-24")], page=2, size=1, total=2), paged([], 1, 50, 0)], VIEW: view()})
        error = self.rejects("AMBIGUOUS", api, "issue", "--ref", "SY-T-19")
        self.assertEqual(error["candidates"], ["PM-23", "PM-24"])
        calls = api.post.call_args_list
        self.assertEqual(sum(call.args[0] == DETAIL for call in calls), 1)
        self.assertEqual([call.args[1]["page"] for call in calls if call.args[0] == LIST], [1, 2, 1])

    def test_requirement_code_checks_the_final_detail(self):
        api = fake(dict(requirement(), customfield_12463="SY-T-20"),
                   by_path={GANTT: empty_schedule(), LIST: paged([bug_row()]), VIEW: view()})
        self.rejects("INVALID_RESPONSE", api, "issue", "--ref", "SY-T-19")

    def test_issue_ambiguous_code_zero_match_and_unresolvable_refs(self):
        api = fake(by_path={GANTT: empty_schedule(), LIST: paged([bug_row("PM-51", "PM-23"), bug_row("PM-52", "PM-24")], 1, 50, 2), VIEW: view()})
        details = self.rejects("AMBIGUOUS", api, "issue", "--ref", "SY-T-19")
        self.assertEqual(details["candidates"], ["PM-23", "PM-24"])
        self.assertEqual([c.args[0] for c in api.post.call_args_list].count(LIST), 2)
        api = fake(by_path={GANTT: empty_schedule(), LIST: paged([], 1, 50, 0), VIEW: view()})
        self.rejects("NOT_FOUND", api, "issue", "--ref", "SY-T-19")
        for ref, code in (("SY-Bug-53", "UNSUPPORTED"), (ORIGIN + "/pages/project/x", "INVALID_INPUT"), (" PM-23", "INVALID_INPUT"),
                          ("title", "INVALID_INPUT"), ("https://pm.example.invalid/?issue_id=abc", "INVALID_INPUT")):
            api = fake()
            self.rejects(code, api, "issue", "--ref", ref)
            self.assertEqual(api.method_calls, [])

    def test_bug_resolve_previews_two_step_without_side_effects(self):
        api = fake({"key": "PM-53", "issue_id": "53", "summary": "Bug", "issuetype": {"name": "Bug"}, "status": {"name": "打开"},
                    "customfield_12500": "SY-Bug-53", "transitions": [{"id": "1", "name": "确认", "to": {"name": "已确认"}, "fields": []}]})
        out = self.command(api, "bug-resolve", "--bug", "https://pm.example.invalid/pages/bug/main/list/index?issue_id=53")
        self.assertEqual((out["action"], out["outcome"], [p["action"] for p in out["plan"]], out["verified"]), ("resolve", "preview", ["confirm", "resolve"], False))
        self.assertFalse(api.form.call_args_list)
        api.post.assert_called_once_with(DETAIL, {"project": "PM", "issue_key": "53"})

    def test_bug_resolve_executes_through_transition_with_same_outcome_shape(self):
        opening = {"key": "PM-53", "issue_id": "53", "summary": "Bug", "issuetype": {"name": "Bug"}, "status": {"name": "打开"},
                   "customfield_12500": "SY-Bug-53", "transitions": [{"id": "1", "name": "确认", "to": {"name": "已确认"}, "fields": []}]}
        confirmed = dict(opening, status={"name": "已确认"}, transitions=[{"id": "2", "name": "解决问题", "to": {"name": "已解决"}, "fields": []}])
        api = fake(opening, confirmed, dict(confirmed, status={"name": "已解决"}, transitions=[]))
        api.form.side_effect = [None, None]
        out = self.command(api, "bug-resolve", "--bug", "PM-53", "--execute", "--idempotency-key", "k")
        self.assertEqual((out["outcome"], out["verified"], [s["action"] for s in out["steps"]], out["status"]), ("succeeded", True, ["confirm", "resolve"], "已解决"))
        self.assertEqual([c.args[0] for c in api.form.call_args_list], [UPDATE, UPDATE])
        self.rejects("INVALID_INPUT", fake(), "bug-resolve", "--bug", "PM-53", "--idempotency-key", "k")
        details = self.rejects("INVALID_INPUT", fake(), "bug-resolve", "--bug", "SY-Bug-53", "--execute", "--idempotency-key", "k")
        self.assertEqual((details["outcome"], details["steps"]), ("not_attempted", []))

    def test_cli_exit_codes_for_ambiguous_and_not_found(self):
        for replies, argv, code in (([[], [person("lin1"), person("lin2")]], ["schedule", "--user", "lin"], 3),
                                    ([[], []], ["schedule", "--user", "lin"], 1)):
            api = fake(*replies)
            out, err = io.BytesIO(), io.BytesIO()
            with redirect_stdout(io.TextIOWrapper(out, encoding="utf-8")), redirect_stderr(io.TextIOWrapper(err, encoding="utf-8")):
                rc = cli.main(argv, session=lambda **kw: _Context(api))
                emitted, stderr = out.getvalue(), err.getvalue()
            payload = json.loads(stderr)
            self.assertEqual((rc, emitted, payload["code"]), (code, b"", {3: "AMBIGUOUS", 1: "NOT_FOUND"}[code]))
        api = fake(by_path={GANTT: empty_schedule(), LIST: paged([], 1, 50, 0), VIEW: view()})
        out, err = io.BytesIO(), io.BytesIO()
        with redirect_stdout(io.TextIOWrapper(out, encoding="utf-8")), redirect_stderr(io.TextIOWrapper(err, encoding="utf-8")):
            rc = cli.main(["issue", "--ref", "SY-T-19"], session=lambda **kw: _Context(api))
            emitted, stderr = out.getvalue(), err.getvalue()
        self.assertEqual((rc, emitted, json.loads(stderr)["code"]), (1, b"", "NOT_FOUND"))


class _Context:
    def __init__(self, api):
        self.api = api

    def __enter__(self):
        return self.api

    def __exit__(self, *args):
        return None


if __name__ == "__main__":
    unittest.main()
