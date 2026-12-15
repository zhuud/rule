import argparse
import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sy_pm import create, writes
from sy_pm.common import PMError


PRIVATE = "fixture-private-response-never-output"
DETAIL = "/api/issue/get-detail"
FIELDS = "/api/issue/get-fields"
CREATE = "/api/issue/create-issue"
UPDATE = "/api/issue/update-status"
IDENTITY = {"key": "PM-82", "issue_id": "173", "customfield_12500": "SY-Bug-723"}
SUBMIT = ("--execute", "--idempotency-key", "local-intent-1")


def field(key, name, kind, **extras):
    return dict(key=key, name=name, field_type=kind, **extras)


def action(name="确认", tid="19", target="处理中", fields=()):
    return {"id": tid, "name": name, "to": {"value": target}, "fields": list(fields)}


def record(status="打开", flows=(), **changes):
    return {**IDENTITY, "issuetype": {"name": "Bug"}, "status": {"name": status}, "summary": "离线示例",
            "transitions": list(flows), "artifact": PRIVATE, **changes}


def schema():
    return [field("summary", "主题", "input", required=True), field("description", "描述", "rich-text"),
            field("priority", "优先级", "single-select", required=True, allowedValues=[{"value": "P2"}]),
            field("group", "所属业务", "single-select", required=True, allowedValues=[{"id": 3, "value": "组"}]),
            field("product", "所属产品", "single-select", required=True,
                  allowedValues=[{"value": "甲"}, {"value": "乙"}], linkageValue={"3": [{"value": "乙"}]}),
            field("assignees", "经办人", "multi-userpick", required=True), field("manager", "负责人", "single-userpick"),
            field("linked", "关联需求", "input-single-select"), field("serial", "编号", "input", is_readonly=True),
            field("project", "项目", "single-select", required=True, is_hidden=True), field("attachment", "附件", "upload-file")]


INPUT = {"主题": "离线示例", "description": "<p>本地测试</p>", "优先级": "P2", "group": "组", "product": "乙",
         "assignees": ["test.a", "test.b"], "manager": "test.c", "linked": "SY-T-77"}


class Api:
    origin = "https://pm.invalid"

    def __init__(self, *, metadata=(), details=(), acknowledgements=(), users=("tester",)):
        self.metadata = list(metadata)
        self.details = list(details)
        self.acks = list(acknowledgements)
        self.users = list(users)
        self.calls = []
        self.writes = []

    def take(self, queue):
        if not queue:
            raise AssertionError("unexpected request")
        value = queue.pop(0)
        if isinstance(value, BaseException):
            raise value
        return copy.deepcopy(value)

    def me(self):
        self.calls.append("me")
        return self.take(self.users)

    def post(self, route, payload):
        self.calls.append((route, payload))
        if route == FIELDS:
            return {"create": self.take(self.metadata), "debug": PRIVATE}
        if route == DETAIL:
            return self.take(self.details)
        raise AssertionError("unexpected route")

    def form(self, route, fields, files):
        if route not in (CREATE, UPDATE):
            raise AssertionError("unexpected write route")
        self.calls.append(route)
        self.writes.append((route, fields, files))
        return self.take(self.acks)


class Mutations(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parser = argparse.ArgumentParser()
        writes.register(cls.parser.add_subparsers(dest="command", required=True))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "fields.json"

    def put(self, obj):
        self.path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        return str(self.path)

    def params(self, *argv):
        return self.parser.parse_args(argv)

    def command(self, api, *argv):
        return writes.run(api, self.params(*argv))

    def failed(self, api, code, *argv):
        with self.assertRaises(PMError) as err:
            self.command(api, *argv)
        self.assertEqual(err.exception.code, code)
        safe = json.dumps(err.exception.details, ensure_ascii=False) + str(err.exception)
        self.assertNotIn(PRIVATE, safe)
        self.assertNotIn(str(self.root), safe)
        self.assertNotIn("local-intent-1", safe)
        return err.exception.details

    def create(self, *more):
        return ("bug-create", "--fields-file", str(self.path), *more)

    def status(self, which="resolve", *more):
        return ("bug-status", "--bug", "PM-82", "--action", which, *more)

    def test_paths_and_execute_pair_are_exact(self):
        self.assertEqual(set(writes.COMMANDS), {"bug-actions", "bug-status", "bug-create-fields", "bug-create"})
        args = self.params(*self.create("--attachment", "img 1", "--attachment", "图 2"))
        self.assertEqual(writes.intent_files(args), [str(self.path), "img 1", "图 2"])
        for argv in (("bug-actions", "--bug", "173"), ("bug-create-fields",), self.status()):
            self.assertEqual(writes.intent_files(self.params(*argv)), [])
        for extra in (("--execute",), ("--idempotency-key", "x"), ("--execute", "--idempotency-key", "bad key")):
            api = Api()
            self.assertEqual(self.failed(api, "INVALID_INPUT", *self.status("confirm", *extra))["steps"], [])
            self.assertEqual(api.calls, [])

    def test_create_fields_and_preview_never_write_or_leak(self):
        items = schema()
        items[0].update(default=PRIVATE, credential=PRIVATE)
        items[2]["allowedValues"][0]["debug"] = PRIVATE
        self.put(dict(INPUT, description=PRIVATE))
        pic = self.root / "截图 1.png"
        pic.write_bytes(b"test-content")
        api = Api(metadata=[items, items])
        shape = self.command(api, "bug-create-fields")
        self.assertIn({"value": "P2"}, shape["fields"][2]["values"])
        self.assertEqual(shape["fields"][4]["linkage"], {"3": [{"value": "乙"}]})
        self.assertTrue(shape["fields"][3]["required"])
        self.assertTrue(shape["fields"][-2]["hidden"])
        result = self.command(api, *self.create("--attachment", str(pic)))
        self.assertEqual((result["outcome"], result["verified"], result["steps"]), ("preview", False, []))
        self.assertEqual(result["attachments"], [{"name": pic.name, "size": 12}])
        self.assertIn("description", result["fields"])
        self.assertNotIn(PRIVATE, json.dumps([shape, result]))
        self.assertNotIn(str(self.root), json.dumps(result))
        self.assertEqual(api.calls, [(FIELDS, {"issue_type": "Bug", "project": "PM", "action": "create"})] * 2)
        self.assertEqual(api.writes, [])

    def test_create_encodes_form_and_binary_files_then_reads_back(self):
        self.put(INPUT)
        pic, log = self.root / "假图.png", self.root / "s, log"
        pic.write_bytes(bytes([0, 144, 255]))
        log.write_bytes(b"\nlog")
        api = Api(metadata=[schema()], details=[record()], acknowledgements=[{"issue_id": 173, "opaque": PRIVATE}])
        result = self.command(api, *self.create("--attachment", str(pic), "--attachment", str(log), *SUBMIT))
        self.assertEqual((result["verified"], result["ref"], result["bug_code"]), (True, "PM-82", "SY-Bug-723"))
        self.assertEqual(api.calls, ["me", (FIELDS, {"issue_type": "Bug", "project": "PM", "action": "create"}), CREATE,
                                    (DETAIL, {"project": "PM", "issue_key": "173"})])
        (route, wire, files), = api.writes
        self.assertEqual(route, CREATE)
        self.assertEqual(files, [("attachment[0]", pic.name, pic.read_bytes()), ("attachment[1]", log.name, log.read_bytes())])
        self.assertEqual(wire, {"project": "PM", "issuetype": "Bug", "summary": "离线示例", "description": INPUT["description"],
                                "priority": '{"value":"P2"}', "group": '{"value":"组"}', "product": '{"value":"乙"}',
                                "assignees": '[{"name":"test.a"},{"name":"test.b"}]', "manager": '{"name":"test.c"}',
                                "linked": "SY-T-77", "serial": ""})
        self.assertNotIn(PRIVATE, json.dumps(result))

    def test_create_uses_current_required_options_linkage_and_type_allowlist(self):
        cases = [({}, INPUT | {"priority": "P0"}), ({}, INPUT | {"secret-field": PRIVATE}), ({}, INPUT | {"project": "ALT"}),
                 ({}, INPUT | {"assignees": ["a b"]}), ({}, INPUT | {"product": "甲"}), ({}, INPUT | {"summary": "duplicate"}),
                 ({}, INPUT | {"serial": "12"}), ({}, INPUT | {"linked": "PM-21"}), ({}, INPUT | {"group": ""}),
                 # pm-server IssueController.php:483-504, 571-582：主题 max:100，拒绝 4 字节字符。
                 ({}, INPUT | {"主题": "长" * 101}), ({}, INPUT | {"主题": "截图\U0001F600"}),
                 ({"linkageValue": {"3": [{"value": "甲"}]}}, INPUT)]
        for mods, values in cases:
            with self.subTest(changes=list(mods), input_keys=list(values)):
                items = schema()
                items[4].update(mods)
                self.put(values)
                api = Api(metadata=[items])
                err = self.failed(api, "PM_BUG_CREATE_INVALID", *self.create(*SUBMIT))
                self.assertEqual((api.writes, err["outcome"]), ([], "preview"))
                self.assertEqual(len(err["validation_errors"]), 1)
        self.put(INPUT)
        api = Api(metadata=[schema()])
        items = api.metadata.pop(0)
        items[4]["linkageValue"] = "not-an-object"
        api.metadata.append(items)
        self.failed(api, "INVALID_RESPONSE", *self.create(*SUBMIT))
        # 联动里没有所选业务的产品字段退回自身选项表（参考 bug_create.go:258）。
        for linkage in ({"12": [{"value": "乙"}]}, {"3": []}, {}):
            items = schema()
            items[4]["linkageValue"] = linkage
            api = Api(metadata=[items], details=[record()], acknowledgements=[{"key": "PM-82"}])
            self.assertTrue(self.command(api, *self.create(*SUBMIT))["verified"])
        self.put(INPUT)
        api = Api(metadata=[schema() + [field("remote_script", "新字段", "remote-script")]])
        self.failed(api, "UNSUPPORTED", *self.create(*SUBMIT))
        self.assertFalse(api.writes)
        api = Api(metadata=[schema(), schema() + [field("extra", "新增", "input", required=True)]])
        self.assertEqual(self.command(api, *self.create())["outcome"], "preview")
        self.failed(api, "PM_BUG_CREATE_INVALID", *self.create(*SUBMIT))
        self.assertFalse(api.writes)

    def test_rejects_ambiguous_or_inconsistent_metadata(self):
        self.put(INPUT)
        for additions in ([field("summary", "另一个", "input")], [field("bad\rkey", "不安全", "input")],
                          [field("extra", "不可判断", "input", required="0")]):
            api = Api(metadata=[schema() + additions])
            self.failed(api, "INVALID_RESPONSE", *self.create(*SUBMIT))
            self.assertFalse(api.writes)
        api = Api(metadata=[schema() + [field("summary2", "主题", "input")]])
        self.failed(api, "PM_BUG_CREATE_INVALID", *self.create(*SUBMIT))
        self.assertFalse(api.writes)

    def test_local_file_limits_and_json_fail_before_remote_write(self):
        self.put(INPUT)
        pic = self.root / "x"
        pic.write_bytes(b"123")
        link = self.root / "link"
        link.symlink_to(pic)
        fifo = self.root / "fifo"
        os.mkfifo(fifo)
        api = Api()
        for path in (link, self.root, fifo, self.root / "missing"):
            self.failed(api, "PM_BUG_CREATE_INVALID", *self.create("--attachment", str(path), *SUBMIT))
        with mock.patch.object(create, "MAX_FILE", 2):
            self.failed(api, "PM_BUG_CREATE_INVALID", *self.create("--attachment", str(pic)))
        with mock.patch.object(create, "MAX_TOTAL", 5):
            self.failed(api, "PM_BUG_CREATE_INVALID", *self.create("--attachment", str(pic), "--attachment", str(pic)))
        self.failed(api, "INVALID_INPUT", *self.create(*(["--attachment", str(pic)] * 33)))
        for contents in (b"[]", b'{"x":1,"x":2}', b'{"x":NaN}', b'{"x":"\\ud800"}', b"\xff", b" " * ((1 << 20) + 1)):
            self.path.write_bytes(contents)
            self.failed(api, "INVALID_INPUT", *self.create(*SUBMIT))
        self.path.write_bytes(b" " * ((64 << 10) + 1))
        self.failed(api, "INVALID_INPUT", *self.status("confirm", "--fields-file", str(self.path)))
        self.assertEqual(api.calls, [])

    def test_attachments_must_be_advertised_and_writable(self):
        self.put(INPUT)
        pic = self.root / "shot"
        pic.write_bytes(b"test")
        for changes in (None, {"is_hidden": True}, {"is_readonly": True}, {"required": True}):
            fields = schema()
            attachment = fields.pop()
            if changes:
                fields.append(dict(attachment, **changes))
            api = Api(metadata=[fields])
            self.failed(api, "UNSUPPORTED" if changes == {"required": True} else "PM_BUG_CREATE_INVALID",
                        *self.create("--attachment", str(pic), *SUBMIT))
            self.assertFalse(api.writes)

    def test_create_outcomes_never_replayed_even_without_reference(self):
        self.put(INPUT)
        # 应答没有可核对引用时已提交但未读回：成功退出、verified=false（参考 bug_create.go:374-376）。
        api = Api(metadata=[schema()], acknowledgements=[{"note": PRIVATE}])
        out = self.command(api, *self.create(*SUBMIT))
        self.assertEqual((out["outcome"], out["verified"], "ref" in out, len(api.writes)), ("succeeded", False, False, 1))
        self.assertNotIn(PRIVATE, json.dumps(out))
        for ack, readback, code, outcome, ref in (
                (PMError("PM_REJECTED", PRIVATE), [], "PM_BUG_CREATE_REJECTED", "rejected", None),
                (TimeoutError(PRIVATE), [], "PM_BUG_CREATE_UNCERTAIN", "unknown", None),
                # 1000 是 Jira 建单之后也可能触发的异常分支（pm-server IssueController.php:520-563）。
                (PMError("PM_REJECTED", PRIVATE, pm_code=1000), [], "PM_BUG_CREATE_UNCERTAIN", "unknown", None),
                (PMError("PM_REJECTED", PRIVATE, pm_code=-1), [], "PM_BUG_CREATE_REJECTED", "rejected", None),
                ({"key": "PM-82"}, [record(summary="不同")], "PM_BUG_CREATE_UNVERIFIED", "unverified", "PM-82"),
                ({"key": "PM-82", "id": "999"}, [record()], "PM_BUG_CREATE_UNVERIFIED", "unverified", "PM-82"),
                ({"key": "PM-82"}, [PMError("AUTH_REQUIRED", PRIVATE)], "PM_BUG_CREATE_UNVERIFIED", "unverified", "PM-82")):
            api = Api(metadata=[schema()], details=readback, acknowledgements=[ack])
            err = self.failed(api, code, *self.create(*SUBMIT))
            self.assertEqual((len(api.writes), err["outcome"], err.get("ref")), (1, outcome, ref))
            self.assertFalse(err["steps"][0]["verified"])

    def test_action_list_and_preview_are_read_only_and_whitelisted(self):
        fields = [field("reason", "理由", "single-select", required=True, allowedValues=[{"value": "甲", "secret": PRIVATE}])]
        rows = [action(name=name, tid=str(i), fields=fields) for i, name in enumerate(writes.ACTIONS, 1)]
        rows += [action(name="删除", tid="9")]
        api = Api(details=[record(flows=rows), record(flows=[action()])])
        available = self.command(api, "bug-actions", "--bug", "173")
        self.assertEqual({a["action"] for a in available["actions"]}, {"confirm", "resolve", "defer", "duplicate", "not-a-bug"})
        self.assertNotIn(PRIVATE, json.dumps(available))
        result = self.command(api, *self.status())
        self.assertEqual([step["action"] for step in result["plan"]], ["confirm", "resolve"])
        self.assertFalse(result["plan"][1]["fields_validated"])
        self.assertFalse(result["verified"])
        self.assertEqual(api.writes, [])
        self.assertEqual(api.calls, [(DETAIL, {"issue_key": "173", "project": "PM"}),
                                    (DETAIL, {"issue_key": "PM-82", "project": "PM"})])

    def test_execute_rereads_action_permissions_instead_of_reusing_preview(self):
        args = self.status("confirm")
        api = Api(details=[record(flows=[action()]), record()])
        self.assertEqual(self.command(api, *args)["outcome"], "preview")
        error = self.failed(api, "PM_BUG_ACTION_UNAVAILABLE", *args, *SUBMIT)
        self.assertEqual((api.writes, error["outcome"], error["ref"]), ([], "not_attempted", "PM-82"))

    def test_denied_identity_or_metadata_leaves_no_form_calls(self):
        self.put(INPUT)
        for api, command, code in (
                (Api(users=[PMError("AUTH_REQUIRED", PRIVATE)]), self.create(*SUBMIT), "AUTH_REQUIRED"),
                (Api(metadata=[PMError("AUTH_REQUIRED", PRIVATE, body=PRIVATE)]), self.create(*SUBMIT), "AUTH_REQUIRED"),
                (Api(details=[PMError("AUTH_REQUIRED", PRIVATE, cookies=PRIVATE)]),
                 self.status("defer", *SUBMIT), "AUTH_REQUIRED")):
            error = self.failed(api, code, *command)
            self.assertEqual((error["steps"], error["outcome"], api.writes), ([], "not_attempted", []))

    def test_reference_and_transition_identity_must_match(self):
        for ref in ("SY-Bug-723", "PM-0", "0", "https://pm.invalid/", " 173"):
            api = Api()
            self.failed(api, "INVALID_INPUT", "bug-actions", "--bug", ref)
            self.assertEqual(api.calls, [])
        for bad in (record(issuetype={"name": "Task"}), record(key="PM-44"), record(customfield_12500="PM-82"),
                    record(flows=[action(tid="0")]), record(flows=[action(), action(tid="22")]),
                    record(flows=[action(), action(name="删除")])):
            api = Api(details=[bad])
            self.failed(api, "INVALID_RESPONSE", *self.status("confirm", *SUBMIT))
            self.assertEqual(api.writes, [])

    def test_dynamic_transition_fields_validate_wire_shape_and_choices(self):
        fields = [field("reason", "理由", "single-select", required=True, allowedValues=[{"value": "甲"}]),
                  field("many", "多选", "multi-select", allowedValues=[{"value": "乙"}]),
                  field("one", "经办人", "single-userpick"), field("many_users", "跟进人", "multi-userpick"),
                  field("note", "备注", "input")]
        chosen = {"reason": {"value": "甲"}, "many": [{"value": "乙"}], "one": {"name": "test.a"},
                  "many_users": [{"name": "test.b"}], "note": "仅离线"}
        for invalid in ({}, chosen | {"unexpected": True}, chosen | {"reason": {"value": "甲", "raw": PRIVATE}}, chosen | {"reason": "甲"},
                        chosen | {"many": {"value": "乙"}}, chosen | {"one": {"name": "a b"}}, chosen | {"note": None}):
            self.put(invalid)
            api = Api(details=[record(flows=[action(fields=fields)])])
            self.failed(api, "PM_BUG_FIELDS_REQUIRED", *self.status("confirm", "--fields-file", str(self.path), *SUBMIT))
            self.assertFalse(api.writes)
        # 选项值不在本地元数据内也照常提交，由服务端判定（参考 bug_status.go:205-220）。
        self.put(chosen | {"reason": {"value": "服务端新增选项"}})
        api = Api(details=[record(flows=[action(fields=fields)]), record("处理中")], acknowledgements=[None])
        self.assertEqual(self.command(api, *self.status("confirm", "--fields-file", str(self.path), *SUBMIT))["outcome"], "succeeded")
        self.put(chosen)
        api = Api(details=[record(flows=[action(fields=fields)]), record("处理中")], acknowledgements=[None])
        out = self.command(api, *self.status("confirm", "--fields-file", str(self.path), *SUBMIT))
        self.assertTrue(out["verified"])
        self.assertEqual(json.loads(api.writes[0][1]["fields"]), chosen)
        api = Api(details=[record(flows=[action(fields=[field("future", "未知", "new-type")])])])
        self.failed(api, "UNSUPPORTED", *self.status("confirm", *SUBMIT))
        self.assertFalse(api.writes)

    def test_all_five_actions_use_only_advertised_id_and_multipart(self):
        for name, cmd in writes.ACTIONS.items():
            with self.subTest(action=cmd):
                api = Api(details=[record(flows=[action(name, "881", "目标")]), record("目标")], acknowledgements=[None])
                out = self.command(api, *self.status(cmd, *SUBMIT))
                self.assertEqual(api.writes, [(UPDATE, {"issue_id": "173", "issue_key": "PM-82", "project": "PM", "transition_id": "881"}, [])])
                self.assertEqual((out["verified"], out["status"], len(out["steps"])), (True, "目标", 1))

    def test_two_step_resolve_reloads_permissions_fields_and_verifies_each_step(self):
        fields = [field("why", "说明", "input", required=True)]
        self.put({"why": "本次修正"})
        api = Api(details=[record(flows=[action()]), record("处理中", [action("解决问题", "21", "已修复", fields)]),
                           record("已修复")], acknowledgements=[None, {}], users=["tester", "tester"])
        out = self.command(api, *self.status("resolve", "--fields-file", str(self.path), *SUBMIT))
        self.assertEqual((out["initial_status"], out["status"], out["outcome"], out["verified"]), ("打开", "已修复", "succeeded", True))
        self.assertEqual([s["action"] for s in out["steps"] if s["verified"]], ["confirm", "resolve"])
        read = (DETAIL, {"issue_key": "PM-82", "project": "PM"})
        self.assertEqual(api.calls, ["me", read, UPDATE, read, "me", UPDATE, read])
        self.assertNotIn("fields", api.writes[0][1])
        self.assertEqual(json.loads(api.writes[1][1]["fields"]), {"why": "本次修正"})

    def test_pre_send_identity_guard_never_claims_rejected_or_unknown(self):
        self.put(INPUT)
        opening = record(flows=[action()])
        confirmed = record("处理中", [action("解决问题", "21", "已修复")])
        for api, argv, remaining, outcome in ((Api(metadata=[schema()]), self.create(*SUBMIT), 0, "not_attempted"),
                                              (Api(details=[opening]), self.status("confirm", *SUBMIT), 0, "not_attempted"),
                                              (Api(details=[opening, confirmed], users=["tester"] * 2, acknowledgements=[None]),
                                               self.status("resolve", *SUBMIT), 1, "partial")):
            send = api.form

            def guarded(*args):
                if len(api.writes) == remaining:
                    raise PMError("IDENTITY_MISMATCH", PRIVATE)
                return send(*args)

            with mock.patch.object(api, "form", guarded):
                err = self.failed(api, "IDENTITY_MISMATCH", *argv)
            self.assertEqual((len(api.writes), err["outcome"], err["steps"][-1]["outcome"]),
                             (remaining, outcome, "not_attempted"))
            if remaining:
                self.assertTrue(err["steps"][0]["verified"])

    def test_partial_results_and_unverified_steps_keep_safe_recovery_state(self):
        opening = record(flows=[action()])
        confirmed = record("处理中", [action("解决问题", "21", "已修复")])
        for details, acks, users, code, outcome, steps in (
                ([opening], [TimeoutError(PRIVATE)], ["tester"], "PM_BUG_UPDATE_UNCERTAIN", "unknown", ["unknown"]),
                ([opening], [PMError("PM_REJECTED", PRIVATE)], ["tester"], "PM_BUG_UPDATE_REJECTED", "rejected", ["rejected"]),
                ([opening, opening], [None], ["tester"], "PM_BUG_UPDATE_UNVERIFIED", "unverified", ["succeeded"]),
                ([opening, record("处理中", issue_id="174")], [None], ["tester"], "PM_BUG_UPDATE_UNVERIFIED", "unverified", ["succeeded"]),
                ([opening, PMError("AUTH_REQUIRED", PRIVATE)], [None], ["tester"], "PM_BUG_UPDATE_UNVERIFIED", "unverified", ["succeeded"]),
                ([opening, record("处理中")], [None], ["tester"], "PM_BUG_ACTION_UNAVAILABLE", "partial", ["succeeded"]),
                ([opening, confirmed], [None], ["tester", "other"], "AUTH_REQUIRED", "partial", ["succeeded"]),
                ([opening, confirmed], [None, PMError("PM_REJECTED", PRIVATE)], ["tester"] * 2,
                 "PM_BUG_UPDATE_REJECTED", "partial", ["succeeded", "rejected"]),
                ([opening, confirmed], [None, KeyboardInterrupt()], ["tester"] * 2,
                 "PM_BUG_UPDATE_UNCERTAIN", "partial", ["succeeded", "unknown"])):
            with self.subTest(code=code, steps=steps):
                api = Api(details=details, acknowledgements=acks, users=users)
                err = self.failed(api, code, *self.status("resolve", *SUBMIT))
                self.assertEqual((err["outcome"], err["ref"], len(api.writes)), (outcome, "PM-82", len(steps)))
                self.assertEqual([s["outcome"] for s in err["steps"]], steps)
                if outcome == "partial":
                    self.assertTrue(err["steps"][0]["verified"])
                    self.assertEqual(err["status"], "处理中")

    def test_two_step_does_not_supply_requested_fields_to_implicit_confirm(self):
        self.put({"why": "仅供解决"})
        need = [field("why", "说明", "input", required=True)]
        api = Api(details=[record(flows=[action(fields=need)])])
        self.failed(api, "PM_BUG_FIELDS_REQUIRED", *self.status("resolve", "--fields-file", str(self.path), *SUBMIT))
        self.assertFalse(api.writes)
        api = Api(details=[record(flows=[action()]), record("处理中", [action("解决问题", "22", "已解决", need)])], acknowledgements=[None])
        err = self.failed(api, "PM_BUG_FIELDS_REQUIRED", *self.status("resolve", *SUBMIT))
        self.assertEqual((err["outcome"], len(api.writes)), ("partial", 1))


if __name__ == "__main__":
    unittest.main()
