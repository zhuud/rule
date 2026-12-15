import argparse
import io
import json
import sys
import unittest
from types import SimpleNamespace
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL))
from sy_pm import flow
from sy_pm.common import PMError


T0 = datetime(2024, 3, 30, 16, 30, 12, 900000, tzinfo=timezone.utc)
ME = "fixture-account"


def demand(n):
    return {"type": 2, "key": "gantt-node-" + str(n), "issue_key": "PM-" + str(n),
            "issue_code": "SY-P-" + str(n), "children": [{"type": 3, "key": "task", "workload": "0.25"}]}


def person(name, *demands):
    return {"type": 1, "key": name, "name": "展示名", "children": list(demands)}


def bug(n):
    return {"key": "PM-" + str(n), "id": str(n + 5000), "bug_code": "SY-Bug-" + str(n),
            "assignee": "我的展示名", "issue_key": "PM-1", "issue_code": "SY-P-1"}


def detail(kind, n, **changes):
    row = {"key": "PM-" + str(n), "id": str(n + 5000), "url": "https://pm.invalid/item?issue_id=PM-" + str(n),
           "type": "需求" if kind == "requirement" else "Bug", "priority": "P2", "summary": "合成 #" + str(n),
           "description_html": "<p>合成描述</p>", "updated": "2024-03-31 00:30:12",
           "reporter": {"name": "fixture-reporter", "display_name": "报告人", "email": "forbidden-marker"}}
    if kind == "requirement":
        row.update(issue_code="SY-P-" + str(n), prd_url="https://docs.invalid/prd",
                   architecture_url="https://docs.invalid/design", dates={"planned_start": "2024-04-01",
                   "deadline": "2024-04-22", "baseline_start": "2024-01-01"})
    else:
        row.update(bug_code="SY-Bug-" + str(n), issue_key="PM-1", issue_code="SY-P-1",
                   assignees=[{"name": ME, "display_name": "我的展示名"}])
    row.update(changes)
    return row


def make_page(rows, number, size):
    return {"rows": rows[(number - 1) * size:number * size],
            "pagination": {"current_page": number, "per_page": size, "total": len(rows)}}


class FakePM:
    def __init__(self):
        self.people, self.bug_rows, self.details = [], [], {}
        self.calls = []
        self.api = SimpleNamespace(user=ME)

    def gantt(self, api, *, user, start, end, page_size, page, records):
        self.calls.append(("gantt", user, start, end, page, page_size))
        return make_page(self.people, page, page_size)

    def bugs(self, api, *, user, page_size, page, issue=None):
        self.calls.append(("bugs", user, issue, page, page_size))
        return make_page(self.bug_rows, page, page_size)

    def detail(self, api, kind, ref, records):
        self.calls.append(("detail", kind, ref))
        return self.details[kind, ref]

    def add_bug(self, n, **changes):
        self.bug_rows.append(bug(n))
        self.details["bug", "PM-" + str(n)] = detail("bug", n, **changes)

    def add_requirement(self, n, **changes):
        self.people.append(person(ME, demand(n)))
        self.details["requirement", "PM-" + str(n)] = detail("requirement", n, **changes)


def build_args(*argv):
    parser = argparse.ArgumentParser()
    flow.register(parser.add_subparsers(dest="command", required=True))
    return parser.parse_args(argv)


class FlowTest(unittest.TestCase):
    def setUp(self):
        self.pm = FakePM()
        p = patch.object(flow, "reads", self.pm)
        p.start()
        self.addCleanup(p.stop)
        clock = patch.object(flow, "_now", side_effect=lambda: self.pm.calls.append(("sample",)) or T0)
        self.clock = clock.start()
        self.addCleanup(clock.stop)

    def pull(self, *opts):
        return flow.run(self.pm.api, build_args("pull", "--assignee", "me", *opts))

    def assert_error(self, code, *opts):
        with self.assertRaises(PMError) as ctx:
            self.pull(*opts)
        self.assertEqual(ctx.exception.code, code)
        self.assertEqual(ctx.exception.details, {})
        self.assertNotIn("forbidden-marker", str(ctx.exception))

    def test_description_truncates_by_default_and_full_only_on_request(self):
        self.pm.add_bug(13)
        self.pm.details["bug", "PM-13"]["description_html"] = "复" * 3000
        short = self.pull()["items"][0]["description"]
        suffix = "…[已截断，--with-description 取全文]"
        self.assertEqual(short, "复" * flow.DESCRIPTION_LIMIT + suffix)
        full = self.pull("--with-description")["items"][0]["description"]
        self.assertEqual(full, "复" * 3000)
        self.pm.details["bug", "PM-13"]["description_html"] = "短正文"
        self.assertEqual(self.pull()["items"][0]["description"], "短正文")

    def test_normalized_contract_exact_scope_and_truthful_empty_fields(self):
        self.pm.add_requirement(7, apps=["forbidden-marker"], estimate="forbidden-marker", workspace="forbidden-marker")
        self.pm.people[0]["children"].append(demand(7))
        self.pm.people.append(person(ME + "-other", demand(99)))
        self.pm.add_bug(8)
        self.pm.add_bug(9, assignees=[{"name": ME + "2", "display_name": ME}],
                        reporter={"name": ME}, todo_users=[{"name": ME}])
        self.pm.add_bug(10, assignees=[])
        result = self.pull()
        self.assertEqual(set(result), {"items", "nextCursor"})
        self.assertEqual(result["nextCursor"], "2024-03-30T16:30:12Z")
        self.assertEqual([i["source"]["externalId"] for i in result["items"]], ["PM-7", "PM-8"])
        req, defect = result["items"]
        self.assertEqual(set(req), {"type", "title", "description", "source", "meta"})
        self.assertEqual(req["type"], "requirement")
        self.assertEqual(req["description"], "<p>合成描述</p>")
        self.assertEqual(req["title"], "合成 #7")
        self.assertEqual(set(req["source"]), {"kind", "mode", "externalId", "url", "rawType", "contentHash", "syncedAt"})
        self.assertEqual((req["source"]["kind"], req["source"]["mode"], req["source"]["rawType"]), ("pm", "script", "需求"))
        self.assertRegex(req["source"]["contentHash"], r"^sha256:[0-9a-f]{64}$")
        self.assertEqual(req["meta"], {"assignee": ME, "reporter": "fixture-reporter", "priority": "P2",
                                     "plannedStartAt": "2024-04-01", "dueAt": "2024-04-22", "estimate": "",
                                     "requirementRef": "", "apps": [], "links": ["https://docs.invalid/design", "https://docs.invalid/prd"],
                                     "taskNumber": "SY-P-7"})
        self.assertEqual((defect["meta"]["requirementRef"], defect["meta"]["taskNumber"]), ("PM-1", "SY-Bug-8"))
        self.assertEqual((defect["type"], defect["source"]["rawType"], defect["meta"]["links"]), ("bug", "Bug", []))
        self.assertNotIn("forbidden-marker", json.dumps(result))
        self.assertEqual(self.pm.calls[0:2], [("sample",), ("gantt", ME, "2024-02-29", "2024-04-30", 1, 20)])
        self.assertIn(("bugs", ME, None, 1, 50), self.pm.calls)
        self.assertEqual(self.pm.calls.count(("detail", "requirement", "PM-7")), 1)
        self.assertNotIn(("detail", "requirement", "PM-99"), self.pm.calls)

    def test_task_number_comes_from_listed_code_and_is_omitted_when_absent(self):
        self.pm.add_requirement(3, issue_code="")
        self.pm.people[0]["children"][0]["issue_code"] = ""
        self.pm.add_bug(4)
        self.pm.add_bug(5, bug_code=None)
        self.pm.bug_rows[-1].pop("bug_code")
        items = {i["source"]["externalId"]: i for i in self.pull()["items"]}
        self.assertEqual(set(items), {"PM-3", "PM-4", "PM-5"})
        self.assertNotIn("taskNumber", items["PM-3"]["meta"])
        self.assertNotIn("taskNumber", items["PM-5"]["meta"])
        self.assertEqual(items["PM-4"]["meta"]["taskNumber"], "SY-Bug-4")
        self.assertEqual(items["PM-5"]["meta"]["requirementRef"], "PM-1")

    def test_task_number_must_match_detail_and_be_path_safe(self):
        self.pm.add_bug(4)
        original_row, original_detail = dict(self.pm.bug_rows[0]), dict(self.pm.details["bug", "PM-4"])
        for row, changes in [({}, {"bug_code": ""}), ({"bug_code": ""}, {})]:
            with self.subTest(row=row, changes=changes):
                self.pm.bug_rows[0] = {**original_row, **row}
                self.pm.details["bug", "PM-4"] = {**original_detail, **changes}
                self.assert_error("INVALID_RESPONSE")
        self.pm.bug_rows[0] = {**original_row, "bug_code": "-"}
        self.pm.details["bug", "PM-4"] = {**original_detail, "bug_code": "-"}
        item, = self.pull()["items"]
        self.assertNotIn("taskNumber", item["meta"])
        for value in ("../x", "a b"):
            with self.subTest(invalid=value):
                self.pm.bug_rows[0] = {**original_row, "bug_code": value}
                self.pm.details["bug", "PM-4"] = {**original_detail, "bug_code": value}
                self.assert_error("INVALID_RESPONSE")

    def test_numeric_bug_lookup_uses_canonical_detail_key_and_not_associated_requirement(self):
        self.pm.add_bug(13, issue_key="", description_html="", reporter=None, priority="")
        self.pm.bug_rows[0].pop("key")
        self.pm.details["bug", "5013"] = self.pm.details.pop(("bug", "PM-13"))
        item, = self.pull()["items"]
        self.assertEqual((item["source"]["externalId"], item["meta"]["requirementRef"]), ("PM-13", "SY-P-1"))
        self.assertEqual((item["description"], item["meta"]["reporter"], item["meta"]["priority"]), ("", "", ""))
        self.assertIn(("detail", "bug", "5013"), self.pm.calls)

    def test_cursor_closed_overlap_offsets_missing_updates_and_concurrent_changes(self):
        dates = ["2024-03-31 00:30:11", "2024-03-31 00:30:12", "2024-03-30T13:30:12-03:00",
                 "2024-03-30T16:30:12.9Z", "2024-03-30T16:30:12.99Z", None, "2024-03-31", "2024-03-30"]
        for n, value in enumerate(dates, 1):
            self.pm.add_bug(n, updated=value)
            self.pm.bug_rows[-1]["updated"] = "2001-01-01"  # 详情缺时间不可用列表旧时间排除。
        first = self.pull("--since", "2024-03-31T00:30:12.56+0800")
        ids = lambda r: {i["source"]["externalId"] for i in r["items"]}
        self.assertEqual(ids(first), {"PM-2", "PM-3", "PM-4", "PM-6", "PM-7"})
        self.clock.side_effect = lambda: T0 + timedelta(seconds=5)
        second = self.pull("--since", first["nextCursor"])
        self.assertEqual(ids(second), ids(first) | {"PM-5"})
        self.assertEqual(second["nextCursor"], "2024-03-30T16:30:17Z")

    def test_content_hash_tracks_only_normalized_business_fields(self):
        self.pm.add_bug(4)
        row = self.pm.details["bug", "PM-4"]
        first = self.pull()["items"][0]["source"]
        self.clock.side_effect = lambda: T0 + timedelta(days=1)
        row.update(updated="2024-03-31T16:30:11Z", ignored="abc")
        second = self.pull("--since", "2024-03-30T16:30:11Z")["items"][0]["source"]
        self.assertNotEqual(first["syncedAt"], second["syncedAt"])
        self.assertEqual(first["contentHash"], second["contentHash"])
        row["description_html"] += "新复现步骤"
        self.assertNotEqual(second["contentHash"], self.pull()["items"][0]["source"]["contentHash"])

    def test_calendar_membership_does_not_make_a_detail_change_stream(self):
        previous = self.pull()["nextCursor"]
        self.pm.add_requirement(7, updated="2024-02-01")
        self.clock.side_effect = lambda: T0 + timedelta(days=2)
        self.assertEqual(self.pull("--since", previous)["items"], [])
        self.assertEqual([x["source"]["externalId"] for x in self.pull()["items"]], ["PM-7"])
        self.pm.people.clear()
        self.assertEqual(self.pull()["items"], [])  # 无删除标记。

    def test_valid_window_and_empty_complete_scan(self):
        r = self.pull("--start", "2024-02-29", "--end", "2024-02-29")
        self.assertEqual(r, {"items": [], "nextCursor": "2024-03-30T16:30:12Z"})
        self.assertIn(("gantt", ME, "2024-02-29", "2024-02-29", 1, 20), self.pm.calls)

    def test_window_over_gantt_limit_asks_host_to_split(self):
        # pm-server GanttController.php:242-245 拒绝超过 92 天；task-flow 遇 LIMIT_EXCEEDED 二分窗口。
        self.assert_error("LIMIT_EXCEEDED", "--start", "2024-01-01", "--end", "2024-04-02")
        self.pull("--start", "2024-01-01", "--end", "2024-04-01")

    def test_argument_rejection_before_any_pm_read(self):
        for opts in [("--start", "2024-02-22"), ("--end", "2024-02-22"), ("--since", ""),
                     ("--start", "2024-04-31", "--end", "2024-05-01"),
                     ("--start", "2024-04-02", "--end", "2024-04-01"),
                     ("--start", "2024-01-01", "--end", "2024-12-31"),
                     ("--since", "2024-03-30"), ("--since", "2024-03-30T16:30:12"),
                     ("--since", "2024-03-30T16:30:12X1Z"), ("--since", "2024-03-30T16:30:12.900001Z"),
                     ("--since", "2024-03-30T16:30:12+99:99"), ("--since", "2024-03-30T16:31:00Z")]:
            with self.subTest(opts=opts):
                self.assert_error("INVALID_INPUT", *opts)
        for argv in [("pull",), ("pull", "--assignee", "bob"), ("pull", "--assignee", "me", "--include-all"),
                     ("writeback", "--event", "done")]:
            with self.subTest(argv=argv), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                build_args(*argv)

    def test_all_pages_checked_despite_empty_filtered_pages(self):
        self.pm.people = [person(ME + "-a"), person(ME + "-b"), person(ME, demand(15))]
        self.pm.details["requirement", "PM-15"] = detail("requirement", 15)
        for n in (11, 12, 13):
            self.pm.add_bug(n, assignees=[{"name": ME if n == 13 else ME + "-a"}])
        with patch.object(flow, "BUG_PAGE_SIZE", 1), patch.object(flow, "GANTT_PAGE_SIZE", 1):
            self.assertEqual([x["source"]["externalId"] for x in self.pull()["items"]], ["PM-13", "PM-15"])
        self.assertEqual([c[-2] for c in self.pm.calls if c[0] == "bugs"], [1, 2, 3])
        self.assertEqual([c[-2] for c in self.pm.calls if c[0] == "gantt"], [1, 2, 3])

    def test_broken_page_contract_never_returns_partial_results(self):
        self.pm.add_bug(1)
        self.pm.add_bug(2)
        normal = self.pm.bugs
        second = bug(2)
        for diff in [None, {"rows": []}, {"rows": [bug(1)]}, {"rows": [second, second]},
                     {"rows": [None]}, {"rows": [{"key": "forbidden-marker"}]}, {"pagination": None},
                     {"pagination": {"current_page": 2, "total": 3, "per_page": 1}},
                     {"pagination": {"current_page": 1, "total": 2, "per_page": 1}},
                     {"pagination": {"current_page": 2, "total": 2, "per_page": 2}},
                     {"pagination": {"current_page": 2, "total": True, "per_page": 1}},
                     {"pagination": {"current_page": 2, "total": 2}}]:
            def broken(*args, **kwargs):
                out = normal(*args, **kwargs)
                return (None if diff is None else {**out, **diff}) if kwargs["page"] == 2 else out
            with self.subTest(diff=diff), patch.object(flow, "BUG_PAGE_SIZE", 1), patch.object(self.pm, "bugs", broken):
                self.assert_error("INVALID_RESPONSE")
        self.assertFalse(any(call[0] == "detail" for call in self.pm.calls))

    def test_limits_no_partial_result_or_unbounded_detail_reads(self):
        self.pm.add_bug(1)
        self.pm.add_bug(2)
        with patch.object(flow, "BUG_PAGE_SIZE", 1), patch.object(flow, "MAX_PAGES", 1):
            self.assert_error("LIMIT_EXCEEDED")
        with patch.object(flow, "MAX_DETAILS", 1):
            self.assert_error("LIMIT_EXCEEDED")
        self.assertFalse(any(call[0] == "detail" for call in self.pm.calls))
        self.pm.details["bug", "PM-2"]["description_html"] = "长" * 600
        with patch.object(flow, "MAX_OUTPUT", 1000):
            self.assert_error("OUTPUT_LIMIT")

    def test_detail_errors_are_generic_and_stop_before_any_cursor(self):
        self.pm.add_bug(1)
        self.pm.add_bug(2)
        original = self.pm.details["bug", "PM-2"]
        for changes in [{"key": "PM-100"}, {"bug_code": "forbidden-marker"}, {"type": "需求"},
                        {"updated": "forbidden-marker"}, {"assignees": None}, {"description_html": {}},
                        {"url": "https://user:forbidden-marker@pm.invalid/item"}]:
            with self.subTest(changes=changes):
                self.pm.details["bug", "PM-2"] = {**original, **changes}
                self.assert_error("INVALID_RESPONSE")
        with patch.object(self.pm, "detail", side_effect=PMError("AUTH_REQUIRED", "先登录")):
            self.assert_error("AUTH_REQUIRED")

    def test_missing_identity_cannot_expand_to_a_multi_account_scan(self):
        for invalid in (None, "", " ", "fixture-account,other", "two names"):
            self.pm.api.user = invalid
            with self.subTest(identity=invalid):
                self.assert_error("INVALID_RESPONSE")
        self.assertFalse(any(c[0] in ("gantt", "bugs", "detail") for c in self.pm.calls))


class FlowCLIIntegrationTest(unittest.TestCase):
    @contextmanager
    def capture(self):
        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        err = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with redirect_stdout(out), redirect_stderr(err):
            yield out.buffer, err.buffer

    def test_real_reader_to_cli_only_fetches_mocked_data(self):
        from sy_pm import cli

        counts = []
        api = Mock(user=ME, origin="https://pm.invalid", cookie_values=Mock(return_value=[]))
        body = {"key": "PM-3", "issue_id": "7", "customfield_12463": "SY-P-33", "summary": "合成联调",
                "issuetype": {"name": "需求"}, "status": {"name": "New"}, "customfield_10801": "<p>详情</p>",
                "updated": "2024-03-31 00:30:12", "unexpected": "forbidden-marker"}

        def read_only(path, params):
            counts.append(path)
            if path == "/api/statistics/get-user-gannt":
                self.assertEqual(params["user_name"], [ME])
                row = person(ME, {"type": 2, "key": "gantt-3", "issue_key": "PM-3"})
                return {"data": [row], "meta": {"pagination": {"per_page": 20, "current_page": 1, "total": 1}}}
            if path == "/api/issue/get-list":
                return {"data": [], "meta": {"pagination": {"per_page": 50, "current_page": 1, "total": 0}}}
            if path == "/api/issue/get-detail":
                self.assertEqual(params["issue_key"], "PM-3")
                return body
            self.fail("unexpected PM call")

        api.post.side_effect = read_only

        @contextmanager
        def session(*, interactive):
            self.assertFalse(interactive)
            yield api

        with self.capture() as (out, err), patch.object(flow, "_now", return_value=T0):
            self.assertEqual(cli.main(["pull", "--assignee", "me", "--since", "2024-03-30T16:30:12Z"], session), 0)
            self.assertEqual(err.getvalue(), b"")
            result = json.loads(out.getvalue())
            self.assertNotIn(b"forbidden-marker", out.getvalue())
        self.assertEqual(result["nextCursor"], "2024-03-30T16:30:12Z")
        item, = result["items"]
        self.assertEqual((item["source"]["externalId"], item["title"], item["description"]), ("PM-3", "合成联调", "<p>详情</p>"))
        self.assertEqual(set(counts), {"/api/statistics/get-user-gannt", "/api/issue/get-list", "/api/issue/get-detail"})
        self.assertEqual(counts.count("/api/issue/get-detail"), 1)
        body["updated"] = "invalid date forbidden-marker"
        with self.capture() as (out, err), patch.object(flow, "_now", return_value=T0):
            self.assertNotEqual(cli.main(["pull", "--assignee", "me"], session), 0)
            self.assertEqual(out.getvalue(), b"")
            self.assertEqual(json.loads(err.getvalue())["code"], "INVALID_RESPONSE")
            self.assertNotIn(b"forbidden-marker", err.getvalue())
            self.assertNotIn(b"nextCursor", err.getvalue())

    def test_all_events_nonzero_before_session_body_or_cursor(self):
        from sy_pm import cli

        for event in ("done", "blocked", "comment"):
            args = ["writeback", "--id", "PM-8", "--event", event, "--body-file", "no-such-body", "--idempotency-key", "synthetic-key"]
            with self.subTest(event=event), self.capture() as (out, err):
                with patch("builtins.open", side_effect=AssertionError("unexpected body read")):
                    with patch.object(Path, "open", side_effect=AssertionError("unexpected path read")):
                        self.assertEqual(cli.main(args, Mock(side_effect=AssertionError("unexpected PM session"))), 4)
                self.assertEqual(out.getvalue(), b"")
                self.assertEqual(json.loads(err.getvalue())["code"], "UNSUPPORTED_EVENT")
                for text in (b"no-such-body", b"synthetic-key", b"nextCursor"):
                    self.assertNotIn(text, err.getvalue())


if __name__ == "__main__":
    unittest.main()
