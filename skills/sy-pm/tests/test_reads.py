import argparse
import io
import json
import sys
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sy_pm import reads
from sy_pm.common import PMError


GANTT = "/api/statistics/get-user-gannt"
LIST = "/api/issue/get-list"
DETAIL = "/api/issue/get-detail"
USER = "/api/issue/get-user"
SCHEDULE = {"start": "2028-02-28", "end": "2028-03-03", "user": "a", "page": 1, "page_size": 20}
ORIGIN = "https://pm.example.invalid"
PRIVATE = "unrelated-fixture-value"


def fake(*replies, user="a"):
    api = Mock(spec_set=["origin", "user", "post"])
    api.origin = ORIGIN
    api.user = user
    api.post.side_effect = replies
    return api


def paged(rows, page=1, size=50, total=None):
    return {"data": rows, "meta": {"pagination": {
        "current_page": page, "per_page": size, "total": len(rows) if total is None else total, "private": PRIVATE}}}


def person(name):
    return {"name": name, "displayName": name.upper(), "private": PRIVATE}


def raw_requirement():
    return {"key": "PM-23", "issue_id": "823", "customfield_12463": "SY-T-19", "summary": "Example requirement",
            "issuetype": {"name": "技术需求"}, "status": {"name": "  ", "value": "评审中"}, "priority": {"name": "P1"},
            "reporter": person("r"), "created": "2028-02-02", "updated": "2028-02-28 09:15:27",
            "description": PRIVATE, "private": PRIVATE}


def raw_bug():
    return {"key": "PM-53", "issue_id": "953", "customfield_12500": "SY-Bug-17", "summary": "Example defect",
            "issuetype": "Bug", "status": "已确认", "priority": "P2", "customfield_12600": "Alice",
            "customfield_12601": "Ben", "reporter": "Robin", "customfield_12501": "PM-23",
            "customfield_12604": "SY-T-19", "created": "2028-02-27", "updated": "2028-02-29", "private": PRIVATE}


class ReadTests(unittest.TestCase):
    def setUp(self):
        self.parser = argparse.ArgumentParser()
        reads.register(self.parser.add_subparsers(dest="command", required=True))

    def command(self, api, *argv):
        return reads.run(api, self.parser.parse_args(argv))

    def rejects(self, code, action, *args, **kwargs):
        with self.assertRaises(PMError) as caught:
            action(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)
        self.assertNotIn(PRIVATE, str(caught.exception) + repr(caught.exception.details))

    def test_users_return_only_account_and_display_name(self):
        api = fake([person("a"), person("b")], [])
        self.assertEqual(self.command(api, "users", "--text", "例"), [
            {"name": "a", "display_name": "A"}, {"name": "b", "display_name": "B"}])
        # 不传 maxResults 时服务端只返回 5 条（pm-server CommonController.php getUserInfo）。
        api.post.assert_called_once_with(USER, {"text": "例", "maxResults": 50})
        self.assertEqual(self.command(api, "users", "--text", "unknown"), [])
        for data in (None, {}, [None], [{"name": "a"}], [{"name": {"private": PRIVATE}, "displayName": "A"}],
                     [person("a")] * 51):
            self.rejects("INVALID_RESPONSE", self.command, fake(data), "users", "--text", "a")

    def test_gantt_window_matches_server_92_day_limit(self):
        # pm-server GanttController.php:242-245：超过 92 个日历日返回业务码 -1。
        self.rejects("INVALID_INPUT", self.command, fake(), "user-gantt", "--user", "a", "--start", "2028-01-01",
                     "--end", "2028-04-02")
        api = fake([])
        out = self.command(api, "user-gantt", "--user", "a", "--start", "2028-01-01", "--end", "2028-04-01")
        self.assertEqual(out["pagination"]["total"], 0)

    def test_gantt_multiuser_page_identity_and_day_quantities(self):
        task = {"type": 3, "key": "task-1", "name": "验证", "sub_task_id": "81", "id": 1,
                "start_time": "2028-02-29", "end_time": "2028-03-01", "workload": "2.5",
                "2028-02-29": 0, "2028-03-01": "1.5", "2028-02-30": PRIVATE, "private": PRIVATE}
        demand = {"type": 2, "key": "group-a", "name": "示例需求", "issue_key": "PM-23", "issue_code": "not-authoritative",
                  "priority": "高", "children": [task]}
        rows = [{"key": account, "name": account.upper(), "type": 1, "saturation_rate": "75%", "realWorkload": 2.5,
                 "children": [demand]} for account in ("a", "b")]
        api = fake(paged(rows, 2, 2, 6), {"key": "PM-23", "customfield_12463": "SY-T-19", "token": PRIVATE})
        out = self.command(api, "user-gantt", "--user", "a, b", "--start", "2028-02-28", "--end", "2028-03-03",
                           "--page", "2", "--page-size", "2", "--include-paused", "--include-exempt")
        self.assertEqual([c.args for c in api.post.call_args_list], [
            (GANTT, {"user_name": ["a", "b"], "task_time": ["2028-02-28", "2028-03-03"], "type": 2,
                     "open_department_id": [], "dept_type": "all-dept", "page": 2, "pre_page": 2,
                     "select_cancel": True, "select_white": True}), (DETAIL, {"project": "PM", "issue_key": "PM-23"})])
        self.assertEqual(out["pagination"], {"current_page": 2, "per_page": 2, "total": 6})
        self.assertNotIn(PRIVATE, json.dumps(out))
        for root in out["rows"]:
            req = root["children"][0]
            child = req["children"][0]
            self.assertEqual((root["type"], req["type"], child["type"]), (1, 2, 3))
            self.assertEqual((req["key"], req["issue_key"], req["issue_code"], child["issue_code"]),
                             ("group-a", "PM-23", "SY-T-19", "SY-T-19"))
            self.assertEqual(child["days"], {"2028-02-29": 0, "2028-03-01": "1.5"})
            self.assertEqual((child["sub_task_id"], child["workload"], child["end_time"]), ("81", "2.5", "2028-03-01"))
        self.assertEqual(api.method_calls[0][0], "post")

    def test_mine_scope_and_empty_pages(self):
        api = fake([], paged([], 2, 3, 0))
        self.assertEqual(self.command(api, "user-gantt", "--mine", "--start", "2028-02-29", "--end", "2028-02-29"),
                         {"rows": [], "pagination": {"current_page": 1, "per_page": 20, "total": 0}})
        self.assertEqual(self.command(api, "bugs", "--mine", "--page", "2", "--page-size", "3"),
                         {"rows": [], "pagination": {"current_page": 2, "per_page": 3, "total": 0}, "user": "a"})
        out = self.command(fake(paged([], 1, 50, 0)), "bugs", "--issue", "SY-P-1")
        self.assertEqual((out["rows"], out.get("user"), out["issue_code"]), ([], None, "SY-P-1"))
        self.assertEqual(api.post.call_count, 2)
        self.assertEqual(api.post.call_args_list[0].args[1]["user_name"], ["a"])
        self.assertEqual(api.post.call_args.args[1]["search"][0], {"key": "customfield_12600", "operation": "~", "values": "a"})
        for value in (None, "a,b", "Display Name", " "):
            api = fake(user=value)
            self.rejects("INVALID_RESPONSE", self.command, api, "bugs", "--mine")
            api.post.assert_not_called()

    def test_bad_input_never_resolves_mine_or_queries(self):
        commands = [("bugs",), ("bugs", "--issue", "SY-X-19"), ("bugs", "--user", "a,b"),
                    ("bugs", "--mine", "--issue", "13"), ("bugs", "--mine", "--page-size", "0"),
                    ("users", "--text", "  "), ("issue-detail", "--issue", "https://example.invalid/?issue_id=PM-23"),
                    ("bug-detail", "--bug", "SY-Bug-17"), ("issue-detail", "--issue", "007"),
                    ("user-gantt", "--mine", "--start", "2027-02-29", "--end", "2027-03-03"),
                    ("user-gantt", "--mine", "--start", "2028-03-02", "--end", "2028-03-01"),
                    ("user-gantt", "--user", "a,,b", "--start", "2028-02-29", "--end", "2028-03-03")]
        for args in commands:
            with self.subTest(args=args):
                api = fake()
                self.rejects("INVALID_INPUT", self.command, api, *args)
                self.assertEqual(api.method_calls, [])
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.parser.parse_args(["bugs", "--mine", "--user", "a"])
        self.rejects("INVALID_INPUT", reads.detail, fake(), "unknown", "PM-23")

    def test_bad_page_shapes_never_become_empty_results(self):
        for data in (None, {}, {"private": PRIVATE}, {"data": {}, "meta": {}}, {"data": []},
                     {"data": [], "meta": {"pagination": {"current_page": 1, "per_page": 20}}},
                     paged([], total=-1), paged([], total=True), paged([], page=0), paged([], size=0),
                     paged([raw_bug()], total=0), paged([raw_bug(), raw_bug()], size=1)):
            for reader, opts in ((reads.gantt, SCHEDULE), (reads.bugs, {"user": "a"})):
                with self.subTest(reader=reader.__name__, data=data):
                    self.rejects("INVALID_RESPONSE", reader, fake(data), **opts)
        self.rejects("INVALID_RESPONSE", reads.bugs, fake([]), user="a")
        self.rejects("INVALID_RESPONSE", reads.gantt, fake([{}]), **SCHEDULE)

    def test_hierarchy_and_code_lookup_fail_closed(self):
        for bad_row in ({"type": True, "key": "a"}, {"type": 2, "key": "a"}, {"type": 1, "key": ""},
                        {"type": 1, "key": "a", "children": ""}, {"type": 1, "key": "a", "children": [None]},
                        {"type": 1, "key": "a", "children": [{"type": 2, "key": "not-a-detail-key"}]},
                        {"type": 1, "key": "a", "2028-02-29": {"private": PRIVATE}}):
            api = fake(paged([bad_row], size=20))
            self.rejects("INVALID_RESPONSE", reads.gantt, api, **SCHEDULE)
            self.assertEqual(api.post.call_count, 1)
        tree = {"type": 1, "key": "a", "children": [{"type": 2, "key": "r", "issue_key": "PM-23"}]}
        for bad_detail in (None, {"key": "PM-24", "customfield_12463": "SY-T-19"}, {"key": "PM-23"},
                           {"key": "PM-23", "customfield_12463": [PRIVATE]}):
            self.rejects("INVALID_RESPONSE", reads.gantt, fake(paged([tree]), bad_detail), **SCHEDULE)
        many = {"type": 1, "key": "a", "children": [{"type": 2, "key": str(i), "issue_key": "PM-%d" % (i + 1)}
                                                    for i in range(reads.MAX_GANTT_DEMANDS + 1)]}
        api = fake(paged([many]))
        self.rejects("LIMIT_EXCEEDED", reads.gantt, api, **SCHEDULE)
        self.assertEqual(api.post.call_count, 1)

    def test_bug_intersection_request_and_normalized_fields(self):
        r = raw_bug()
        r["updated"] = None
        api = fake({"key": "PM-23", "customfield_12463": "SY-T-19"}, paged([r], 2, 1, 2))
        out = self.command(api, "bugs", "--mine", "--issue", "PM-23", "--page", "2", "--page-size", "1")
        self.assertEqual([c.args for c in api.post.call_args_list], [
            (DETAIL, {"issue_key": "PM-23", "project": "PM"}),
            (LIST, {"search": [{"key": "customfield_12600", "operation": "~", "values": "a"},
                               {"key": "customfield_12604", "operation": "~", "values": "SY-T-19"},
                               {"key": "issuetype", "operation": "=", "values": ["Bug"]},
                               {"key": "text", "operation": "=", "values": ""}], "view_id": "7", "view_type": "1",
                    "project": "PM", "groupby": [], "orderby": "created DESC,priority ASC", "page": 2, "per_page": 1})])
        self.assertEqual(out["pagination"], {"current_page": 2, "per_page": 1, "total": 2})
        self.assertEqual(out["rows"], [{"key": "PM-53", "id": "953", "bug_code": "SY-Bug-17", "summary": "Example defect",
                                        "status": "已确认", "priority": "P2", "assignee": "Alice", "todo_user": "Ben",
                                        "reporter": "Robin", "issue_key": "PM-23", "issue_code": "SY-T-19",
                                        "created": "2028-02-27", "updated": ""}])

    def test_bug_filters_and_fuzzy_matches(self):
        for code in ("SY-P-7", "SY-B-7", "SY-T-7"):
            api = fake(paged([{**raw_bug(), "customfield_12604": code}]))
            row = self.command(api, "bugs", "--issue", code)["rows"][0]
            self.assertEqual(row["issue_code"], code)
            search = api.post.call_args.args[1]["search"]
            self.assertEqual([s["key"] for s in search], ["customfield_12604", "issuetype", "text"])
            self.assertEqual(api.post.call_count, 1)
        for wrong in ({"customfield_12604": "SY-T-190"}, {"customfield_12501": "PM-230"},
                      {"key": "PM-0"}, {"issuetype": "任务"}, {"status": None}, {"issue_id": 953}):
            api = fake({"key": "PM-23", "customfield_12463": "SY-T-19"}, paged([{**raw_bug(), **wrong}]))
            self.rejects("INVALID_RESPONSE", reads.bugs, api, user="a", issue="PM-23")

    def test_requirement_detail_dates_people_prd_and_html(self):
        html = '<p>需求 &amp; 范围</p><img src="https://files.example.invalid/diagram">'
        prd = "https://docs.example.invalid/wiki/reader-fixture"
        raw = {**raw_requirement(), "customfield_10801": html, "customfield_12483": " " + prd,
               "customfield_11734": "https://docs.example.invalid/docx/design", "customfield_10971": ["V2"],
               "customfield_12455": {"value": "产品"}, "customfield_12745": {"name": "业务"},
               "customfield_12461": [person("p")], "customfield_12462": [person("a"), person("b")],
               "customfield_10811": person("t"), "customfield_10810": person("m"), "customfield_10812": person("q"),
               "customfield_10813": person("u"), "customfield_12493": [person("n")], "customfield_10828": {"value": "通过"},
               "customfield_12490": "2028-03-05", "customfield_10904": "2028-02-29", "customfield_10960": "2028-03-01",
               "customfield_12632": "2028-03-02", "customfield_12464": None, "url": "https://other.example.invalid",
               "customfield_10929": PRIVATE}
        api = fake(raw)
        d = self.command(api, "issue-detail", "--issue", "823")
        api.post.assert_called_once_with(DETAIL, {"issue_key": "823", "project": "PM"})
        self.assertEqual((d["key"], d["id"], d["url"], d["issue_code"]),
                         ("PM-23", "823", ORIGIN + "/pages/project/main/list/index?issue_id=PM-23", "SY-T-19"))
        self.assertEqual((d["type"], d["status"], d["priority"], d["summary"], d["updated"]),
                         ("技术需求", "评审中", "P1", "Example requirement", "2028-02-28 09:15:27"))
        self.assertEqual((d["description_html"], d["prd_url"], d["versions"]), (html, prd, ["V2"]))
        self.assertEqual((d["product"], d["business"], d["review_result"], d["architecture_url"]),
                         ("产品", "业务", "通过", raw["customfield_11734"]))
        self.assertEqual(d["dates"], {"deadline": "2028-03-05", "planned_start": "2028-02-29",
                                      "development_start": "2028-03-01", "baseline_test": "2028-03-02"})
        self.assertEqual(d["reporter"], {"name": "r", "display_name": "R"})
        self.assertEqual([u["name"] for u in d["tech_leads"]], ["a", "b"])
        self.assertEqual([d[k]["name"] for k in ("rd_owner", "product_manager", "qa_owner", "ui_designer")], list("tmqu"))
        self.assertEqual([d[k][0]["name"] for k in ("product_owners", "todo_users")], ["p", "n"])
        self.assertNotIn(PRIVATE, json.dumps(d))

    def test_detail_field_boundaries_and_absent_values(self):
        req = dict(raw_requirement(), customfield_10801=None, customfield_12483=None, updated=None, reporter=None)
        out = reads.detail(fake(req), "requirement", "PM-23")
        self.assertEqual((out["description_html"], out["prd_url"], out["updated"], out["dates"]), ("", "", "", {}))
        self.assertEqual((out["product_owners"], out["todo_users"], out["versions"]), ([], [], []))
        for absent in ("reporter", "product", "business", "architecture_url", "review_result", "rd_owner", "qa_owner",
                       "ui_designer", "product_manager"):
            self.assertNotIn(absent, out)
        self.assertEqual(reads.detail(fake(dict(raw_requirement(), customfield_10810=None)), "requirement", "PM-23").get("product_manager"),
                         None)
        html = "<p>复现条件<br>实际：A，期望：B。</p>"
        b = dict(raw_bug(), issuetype={"name": "Bug"}, status={"value": "已验证"}, priority={"name": "P2"},
                 reporter=person("r"), customfield_10929=html, customfield_10801=PRIVATE, customfield_12483=PRIVATE,
                 customfield_12600=[person("x"), person("y")], customfield_12601=[person("z")], customfield_10808=[person("w")],
                 customfield_10810=person("m"), customfield_12499={"value": "界面"}, customfield_11705="2028-03-01")
        api = fake(b)
        d = self.command(api, "bug-detail", "--bug", "PM-53")
        api.post.assert_called_once_with(DETAIL, {"issue_key": "PM-53", "project": "PM"})
        self.assertEqual((d["url"], d["issue_key"], d["issue_code"], d["bug_code"]),
                         (ORIGIN + "/pages/bug/main/list/index?issue_id=PM-53", "PM-23", "SY-T-19", "SY-Bug-17"))
        self.assertEqual((d["description_html"], d["cause"], d["resolved_at"]), (html, "界面", "2028-03-01"))
        for absent in ("dates", "confirmed_at", "closed_at", "prd_url", "versions"):
            self.assertNotIn(absent, d)
        self.assertEqual(d["product_manager"], {"name": "m", "display_name": "M"})
        self.assertEqual([u["name"] for u in d["assignees"]], ["x", "y"])
        self.assertEqual([d[k][0]["name"] for k in ("todo_users", "watchers")], ["z", "w"])
        self.assertNotIn("prd_url", d)
        self.assertNotIn(PRIVATE, json.dumps(d))

    def test_bad_or_unrelated_detail_is_not_an_empty_detail(self):
        raw = raw_requirement()
        for updates in ({"issue_id": "824"}, {"key": "PM-0"}, {"summary": "  "}, {"status": "empty"},
                        {"issuetype": {"name": "Bug"}}, {"customfield_12463": "SY-Bug-19"},
                        {"reporter": PRIVATE}, {"priority": {"name": [PRIVATE]}}, {"customfield_12462": ""},
                        {"customfield_12483": {}}, {"customfield_10801": []}, {"customfield_10971": {}},
                        {"customfield_10904": [PRIVATE]}):
            self.rejects("INVALID_RESPONSE", reads.detail, fake({**raw, **updates}), "requirement", "823")
        self.rejects("INVALID_RESPONSE", reads.detail, fake(raw), "bug", "PM-23")
        self.rejects("INVALID_RESPONSE", reads.detail, fake({**raw, "key": "PM-24"}), "requirement", "PM-23")

    def test_errors_from_account_list_and_enrichment_are_preserved(self):
        error = PMError("PERMISSION_DENIED", "fixture permission denied")
        for index, args in [("post", ("bugs", "--mine")), ("post", ("bugs", "--user", "a")),
                            ("post", ("issue-detail", "--issue", "PM-23")), ("post", ("users", "--text", "a"))]:
            api = fake()
            getattr(api, index).side_effect = error
            with self.assertRaises(PMError) as caught:
                self.command(api, *args)
            self.assertIs(caught.exception, error)
        tree = {"key": "a", "type": 1, "children": [{"key": "a-23", "issue_key": "PM-23", "type": 2}]}
        for action, opts, api in ((reads.gantt, SCHEDULE, fake(paged([tree], size=20), error)),
                                  (reads.bugs, {"user": "a", "issue": "PM-23"}, fake(error))):
            with self.assertRaises(PMError) as caught:
                action(api, **opts)
            self.assertIs(caught.exception, error)


if __name__ == "__main__":
    unittest.main()
