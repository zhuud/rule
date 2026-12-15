import argparse
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sy_pm import aggregate, scheduling
from sy_pm.common import PMError

GANTT = "/api/statistics/get-user-gannt"
VIEW = "/api/issue/get-system-view-detail"
LIST = "/api/issue/get-list"
DETAIL = "/api/issue/get-detail"
TEMP = "/api/scheduling/temp-detail"
CODE = "SY-P-20260791"
BACKEND = "M4-开发-后端（包含算法）"
JOINT = "M4-开发-联调（包含提测）"


def paged(rows, page=1, size=50, total=None):
    return {"data": rows, "meta": {"pagination": {"current_page": page, "per_page": size,
                                                  "total": len(rows) if total is None else total}}}


def requirement_row(key="PM-25140", code=CODE, issuetype="需求"):
    return {"key": key, "issue_id": key[3:], "summary": "需求", "issuetype": issuetype, "customfield_12463": code}


def requirement_record(key="PM-25140", code=CODE):
    return {"key": key, "issue_id": key[3:], "summary": "需求", "issuetype": {"name": "需求"},
            "status": {"name": "待排期"}, "priority": {"name": "高"}, "customfield_12463": code,
            "customfield_10971": [], "created": "", "updated": ""}


def entry(ident):
    return {"id": ident, "describe": "任务" + str(ident), "user_name": "u", "start_time": "2026-12-10",
            "end_time": "2026-12-11", "workload": "2.0", "status": 0, "status_txt": "未开始"}


def template_payload():
    return {"tmp": {"id": 1, "content": {"3": BACKEND, "4": JOINT}},
            "detail": [{"sub_task_id": "3", "sub_task_name": BACKEND, "list": [entry(7277), entry(7278)]},
                       {"sub_task_id": "4", "sub_task_name": JOINT, "list": [entry(7285)]}]}


class FakeApi:
    origin = "https://pm.example.invalid"
    user = "me"

    def __init__(self, *, rows=(), bugs=(), detail=None, temp=None):
        self.rows, self.bugs, self.detail, self.temp = list(rows), list(bugs), detail, temp
        self.calls = []

    def post(self, path, body):
        self.calls.append((path, body))
        if path == GANTT:
            return []
        if path == VIEW:
            return {"search": [{"key": "project", "operation": "=", "values": "PM"}],
                    "group_by": "", "order_by": "created DESC"}
        if path == LIST:
            return paged(self.bugs if body.get("view_id") == "7" else self.rows)
        if path == DETAIL:
            return self.detail
        if path == TEMP:
            return self.temp
        raise AssertionError(path)


class RequirementLookupTests(unittest.TestCase):
    def test_view_search_resolves_code_and_ignores_other_rows(self):
        api = FakeApi(rows=[requirement_row(), requirement_row("PM-1", "SY-P-2026079"),
                            requirement_row("PM-2", CODE, "Bug")])
        self.assertEqual(aggregate.resolve_requirement_code(api, CODE), "PM-25140")
        searches = [body for path, body in api.calls if path == LIST and body.get("view_id") == "1"]
        self.assertEqual(len(searches), 1)
        self.assertIn({"key": "text", "operation": "=", "values": CODE}, searches[0]["search"])
        self.assertNotIn("project", [item["key"] for item in searches[0]["search"]])
        self.assertEqual([path for path, _ in api.calls].count(VIEW), 1)

    def test_view_search_reports_ambiguity_and_not_found(self):
        with self.assertRaises(PMError) as caught:
            aggregate.resolve_requirement_code(FakeApi(rows=[requirement_row(), requirement_row("PM-25141")]), CODE)
        self.assertEqual(caught.exception.code, "AMBIGUOUS")
        self.assertEqual(caught.exception.details["candidates"], ["PM-25140", "PM-25141"])
        with self.assertRaises(PMError) as caught:
            aggregate.resolve_requirement_code(FakeApi(), CODE)
        self.assertEqual(caught.exception.code, "NOT_FOUND")

    def test_requirement_accepts_business_code_and_rejects_bug_refs(self):
        api = FakeApi(detail=requirement_record())
        with patch.object(aggregate, "resolve_requirement_code", return_value="PM-25140") as resolve:
            item, detail = scheduling.requirement(api, CODE)
        resolve.assert_called_once_with(api, CODE)
        self.assertEqual((item["key"], detail["key"], detail["issue_code"]), ("PM-25140", "PM-25140", CODE))
        with self.assertRaises(PMError) as caught:
            scheduling.requirement(api, "SY-Bug-53")
        self.assertEqual(caught.exception.code, "INVALID_INPUT")
        with patch.object(aggregate, "resolve_requirement_code", return_value="PM-25140"):
            with self.assertRaises(PMError) as caught:
                scheduling.requirement(FakeApi(detail=requirement_record(code="SY-P-1")), CODE)
        self.assertEqual(caught.exception.code, "INVALID_RESPONSE")

    def test_schedule_list_groups_rows_and_filters_milestone(self):
        api = FakeApi(detail=requirement_record(), temp=template_payload())
        out = scheduling.list_run(api, argparse.Namespace(issue="PM-25140", milestone=None))
        self.assertEqual((out["ok"], out["issue"], out["issue_key"], out["total"]), (True, CODE, "PM-25140", 3))
        self.assertEqual([item["milestone"] for item in out["milestones"]], [BACKEND, JOINT])
        self.assertEqual([row["id"] for row in out["milestones"][0]["rows"]], [7277, 7278])
        self.assertEqual(out["milestones"][0]["rows"][0]["status_txt"], "未开始")
        filtered = scheduling.list_run(api, argparse.Namespace(issue="PM-25140", milestone=JOINT))
        self.assertEqual((filtered["total"], [item["milestone"] for item in filtered["milestones"]]), (1, [JOINT]))
        with self.assertRaises(PMError) as caught:
            scheduling.list_run(api, argparse.Namespace(issue="PM-25140", milestone="M9-不存在"))
        self.assertEqual(caught.exception.code, "INVALID_INPUT")


if __name__ == "__main__":
    unittest.main()
