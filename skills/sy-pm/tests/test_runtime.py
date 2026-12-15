import argparse
import contextlib
import copy
import io
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SSO_ROOT = ROOT.parent / "sy-sso"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(SSO_ROOT))  # sy_pm 在模块加载时导入 sy_sso.bridge；真实 bridge 只依赖标准库。
from sy_pm import transport
from sy_pm.common import PMError
from sy_pm.ledger import execute_once
from sy_pm.transport import Session, decode

ORIGIN = "https://pm.example.invalid"
CONST = json.dumps({"code": 0, "data": {"current_user": {"name": "display only", "nick_name": "sample-account"}}}).encode()

FAKE_SSO = textwrap.dedent("""
    import os
    from . import common
    SYSTEMS = ("pm", "sqlquery", "wharf")
    SESSIONS = {}
    LOGIN_CALLS = []

    class AppSession:
        def __init__(self, system, origin, user):
            self.origin, self.user, self.system = origin, user, system
            self.calls = []
            self.secrets = ["fixture-cookie-one", "fixture-cookie-two"]

        def cookie_values(self):
            return list(self.secrets)

        def get(self, path, *, params=None, headers=None):
            self.calls.append(("get", path))
            return b""

        def post_json(self, path, body):
            self.calls.append(("json", path, body))
            return CONST

        def post_multipart(self, path, fields, files):
            self.calls.append(("form", path, sorted(fields), [f[0] for f in files]))
            return json.dumps({"code": 0, "data": {"key": "PM-1"}}).encode()

        def identity_guard(self, expected_user):
            GUARD.append((self.user, expected_user))
            if self.user != expected_user:
                raise common.Failure("IDENTITY_MISMATCH")

    def login(system, *, interactive=True):
        LOGIN_CALLS.append(system)
        SESSIONS[system] = AppSession(system, os.environ["SY_PM_ORIGIN"], "sample-account")
        return {"ok": True, "code": "AUTHENTICATED", "system": system}

    def system_origin(system):
        return os.environ["SY_PM_ORIGIN"]

    def status(system):
        if system not in SESSIONS:
            raise common.Failure("AUTH_REQUIRED")
        return {"ok": True, "code": "AUTHENTICATED", "system": system, "user": SESSIONS[system].user}

    def app_session(system):
        if system not in SESSIONS:
            raise common.Failure("AUTH_REQUIRED")
        return SESSIONS[system]

    if os.environ.get("SY_FAKE_SSO_LOGGED_IN"):
        SESSIONS["pm"] = AppSession("pm", os.environ["SY_PM_ORIGIN"], "sample-account")
""")

# The fake module is sourced from a directory so subprocess runs of bin/sy-pm exercise load_sso() for real.
FAKE_COMMON = "class Failure(Exception):\n    def __init__(self, code):\n        super().__init__(code)\n        self.code = code\n"


def write_fake_sso(home, *, const=CONST, with_auth=True):
    pkg = home / "sy_sso"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "common.py").write_text(FAKE_COMMON)
    # 真实 bridge / store 只依赖标准库，原样复制进假 HOME，子进程经 bin/sy-pm 用到同一份实现。
    for name in ("bridge.py", "store.py"):
        (pkg / name).write_text((SSO_ROOT / "sy_sso" / name).read_text())
    if with_auth:
        (pkg / "appauth.py").write_text("")
        (pkg / "auth.py").write_text("import json\nCONST = " + repr(const) + "\nGUARD = []\n" + FAKE_SSO)


class RuntimeTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        env = patch.dict(os.environ, HOME=self.temp.name, SY_PM_ORIGIN=ORIGIN, PYTHONDONTWRITEBYTECODE="1")
        env.start()
        self.addCleanup(env.stop)
        self.sso = self.home / "skills-sso"
        write_fake_sso(self.sso)
        self.set_env(SY_SSO_HOME=str(self.sso))
        self.state = self.home / ".local/state/sy-pm"
        self._forget()
        self.addCleanup(self._forget)

    def _forget(self):
        for name in [n for n in sys.modules if n == "sy_sso" or n.startswith("sy_sso.")]:
            del sys.modules[name]
        if str(self.sso) in sys.path:
            sys.path.remove(str(self.sso))

    def set_env(self, **kw):
        for k, v in kw.items():
            os.environ[k] = v

    def invoke(self, *args, **env):
        full = dict(os.environ, **env)
        return subprocess.run([sys.executable, "-B", "-S", str(ROOT / "bin/sy-pm"), *args], capture_output=True, text=True,
                              env=full, timeout=8)

    def fake(self):
        if "sy_sso.auth" not in sys.modules:
            if str(self.sso) not in sys.path:
                sys.path.insert(0, str(self.sso))
            import sy_sso.auth  # noqa: F401
        fake = sys.modules["sy_sso.auth"]
        # 进程内使用真实 bridge：假 Failure 必须是 bridge 捕获的同一个类，FailureMapper 才能转换。
        sys.modules["sy_sso.common"].Failure = transport.Failure
        return fake

    def open(self, *, interactive=False, user="sample-account"):
        auth = self.fake()
        session = auth.AppSession("pm", ORIGIN, user)
        auth.SESSIONS["pm"] = session
        auth.LOGIN_CALLS.clear()
        with patch.object(transport, "load_sso", return_value=SimpleNamespace(auth=auth)):
            return Session(interactive=interactive), session

    def test_cli_help_and_no_implicit_login(self):
        self.assertEqual(self.invoke("--help").returncode, 0)
        bad = self.invoke("status", "--secret-fixture")
        self.assertEqual((bad.returncode, bad.stdout, json.loads(bad.stderr)["code"]), (2, "", "INVALID_INPUT"))
        self.assertNotIn("secret-fixture", bad.stderr)
        r = self.invoke("status")
        self.assertEqual((r.returncode, r.stdout, json.loads(r.stderr)["code"]), (2, "", "AUTH_REQUIRED"))
        self.assertNotIn("二维码", r.stderr)

    def test_missing_sso_skill_is_reported_before_any_session(self):
        with patch.dict(os.environ, SY_SSO_HOME=str(self.home / "absent")):
            r = self.invoke("status")
            self.assertEqual((r.returncode, r.stdout, json.loads(r.stderr)["code"]), (2, "", "DEPENDENCY_MISSING"))
            with patch.object(transport, "load_sso", wraps=transport.load_sso) as loader:
                with self.assertRaises(PMError) as err:
                    with Session():
                        self.fail("absent sy-sso must not open a session")
            self.assertEqual(err.exception.code, "DEPENDENCY_MISSING")
            self.assertEqual(loader.call_count, 1)
        legacy = self.home / "legacy-sso"
        pkg = legacy / "sy_sso"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("")
        (pkg / "common.py").write_text(FAKE_COMMON)
        (pkg / "cli.py").write_text("")
        with patch.dict(os.environ, SY_SSO_HOME=str(legacy)):
            r = self.invoke("status")
            self.assertEqual((r.returncode, json.loads(r.stderr)["code"]), (2, "DEPENDENCY_MISSING"))

    def test_session_reuses_sy_sso_app_session_without_login(self):
        live, wire = self.open()
        with live:
            self.assertIs(live.auth, wire)
            self.assertEqual(live.me(), "sample-account")
            self.assertEqual(wire.calls, [("json", "/api/issue/const", {"project": "PM"})])
        self.assertEqual(self.fake().LOGIN_CALLS, [])
        again, wire2 = self.open()
        with again:
            self.assertIs(again.auth, wire2)
        self.assertEqual(self.fake().LOGIN_CALLS, [])

    def test_status_and_login_delegate_to_sy_sso_and_report_user(self):
        live, _ = self.open()
        with live:
            self.assertEqual(live.status(), {"ok": True, "code": "AUTHENTICATED", "system": "pm", "user": "sample-account"})
        self.assertEqual(self.fake().LOGIN_CALLS, [])
        live, _ = self.open()
        live.interactive = True
        with live:
            self.assertEqual(live.me(), "sample-account")
        self.assertEqual(self.fake().LOGIN_CALLS, ["pm"])
        self.fake().LOGIN_CALLS.clear()
        self.fake().SESSIONS.pop("pm", None)
        with patch.object(self.fake(), "login", side_effect=self.fake().common.Failure("AUTH_TIMEOUT")):
            with self.assertRaises(PMError) as err:
                with Session(interactive=True):
                    self.fail("timed-out login must not open a session")
            self.assertEqual((err.exception.code, str(err.exception)), ("AUTH_TIMEOUT", transport.MESSAGES["AUTH_TIMEOUT"]))
        r = self.invoke("status", SY_FAKE_SSO_LOGGED_IN="1")
        self.assertEqual((r.returncode, json.loads(r.stdout), r.stderr), (0, {"ok": True, "code": "AUTHENTICATED", "system": "pm", "user": "sample-account"}, ""))
        r = self.invoke("login")
        self.assertEqual((r.returncode, json.loads(r.stdout)["user"], json.loads(r.stdout)["system"]), (0, "sample-account", "pm"))

    def test_login_without_session_is_driven_by_sy_sso_not_sy_pm(self):
        r = self.invoke("status")
        self.assertEqual((r.returncode, r.stdout, json.loads(r.stderr)["code"]), (2, "", "AUTH_REQUIRED"))
        r = self.invoke("login")
        self.assertEqual((r.returncode, json.loads(r.stdout)), (0, {"ok": True, "code": "AUTHENTICATED", "system": "pm", "user": "sample-account"}))
        r = self.invoke("status", SY_FAKE_SSO_LOGGED_IN="1")
        self.assertEqual(r.returncode, 0)

    def test_failure_codes_map_to_pm_messages_without_passthrough(self):
        auth = self.fake()
        session = auth.AppSession("pm", ORIGIN, "sample-account")
        session.post_json = lambda path, body: (_ for _ in ()).throw(auth.common.Failure("AUTH_REQUIRED"))
        auth.SESSIONS["pm"] = session
        with patch.object(transport, "load_sso", return_value=SimpleNamespace(auth=auth)):
            with Session() as live:
                with self.assertRaises(PMError) as err:
                    live.me()
        self.assertEqual((err.exception.code, str(err.exception)), ("AUTH_REQUIRED", transport.MESSAGES["AUTH_REQUIRED"]))
        self.assertNotIn("AUTH_REQUIRED", str(err.exception))
        with patch.object(auth, "app_session", side_effect=auth.common.Failure("SESSION_CONFLICT")), \
                patch.object(transport, "load_sso", return_value=SimpleNamespace(auth=auth)):
            with self.assertRaises(PMError) as err:
                with Session():
                    self.fail("conflict must not open a session")
        self.assertEqual((err.exception.code, str(err.exception)), ("SESSION_CONFLICT", transport.MESSAGES["SESSION_CONFLICT"]))

    def test_origin_and_user_come_from_the_sy_sso_app_session(self):
        live, wire = self.open()
        with live:
            self.assertEqual((live.origin, live.user, live.cookie_values()), (ORIGIN, "sample-account", wire.secrets))
        self.assertEqual(wire.calls, [])

    def test_identity_change_just_before_form_prevents_any_send(self):
        live, wire = self.open()
        with live:
            live.bind_writer("initial")
            with patch.object(live, "me", return_value="changed"), patch.object(wire, "post_multipart") as send:
                with self.assertRaises(PMError) as err:
                    live.form("/api/issue/update-status", {"status": "example"})
                self.assertEqual(err.exception.code, "IDENTITY_MISMATCH")
                send.assert_not_called()

    def test_sy_sso_identity_guard_blocks_write_for_changed_app_user(self):
        live, wire = self.open()
        with live:
            live.bind_writer("sample-account")
            wire.user = "someone-else"
            with patch.object(live, "me", return_value="sample-account"), patch.object(wire, "post_multipart") as send:
                with self.assertRaises(PMError) as err:
                    live.form("/api/issue/update-status", {"status": "example"})
            self.assertEqual((err.exception.code, str(err.exception)), ("IDENTITY_MISMATCH", transport.MESSAGES["IDENTITY_MISMATCH"]))
            send.assert_not_called()
        self.assertIn(("someone-else", "sample-account"), self.fake().GUARD)

    def test_guard_passes_matching_identity_and_sends_form(self):
        live, wire = self.open()
        with live:
            live.bind_writer("sample-account")
            live.form("/api/issue/create-issue", {"summary": "x"}, [("attachment", "a.png", b"png")])
        self.assertEqual(wire.calls[-1], ("form", "/api/issue/create-issue", ["summary"], ["attachment"]))
        self.assertIn(("sample-account", "sample-account"), self.fake().GUARD)

    def test_bind_writer_rejects_rebinding(self):
        live, _ = self.open()
        live.bind_writer("one")
        with self.assertRaises(PMError) as err:
            live.bind_writer("two")
        self.assertEqual(err.exception.code, "IDENTITY_MISMATCH")

    def test_pull_from_pm_wire_records_to_host_contract(self):
        from sy_pm import cli

        class WirePM:
            origin = ORIGIN

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return None

            user = "example-account"

            def cookie_values(self):
                return []

            def me(self):
                return "example-account"

            def bind_writer(self, account):
                assert account == "example-account"

            def post(self, route, args):
                if route == "/api/statistics/get-user-gannt":
                    row = {"type": 1, "key": self.me(), "children": [
                        {"type": 2, "key": "node-11", "issue_key": "PM-11"}]}
                    size = args["pre_page"]
                elif route == "/api/issue/get-list":
                    row = {"key": "PM-22", "issue_id": "122", "summary": "Bug", "issuetype": "Bug",
                           "customfield_12500": "SY-Bug-22", "status": "open"}
                    size = args["per_page"]
                elif route == "/api/issue/get-detail":
                    key = args["issue_key"]
                    if key == "PM-11":
                        return {"key": key, "issue_id": "111", "customfield_12463": "SY-P-11",
                                "issuetype": {"name": "需求"}, "summary": "需求", "status": {"name": "open"},
                                "customfield_12483": "https://docs.example.invalid/prd"}
                    if key == "PM-22":
                        return {"key": key, "issue_id": "122", "summary": "Bug", "issuetype": {"name": "Bug"},
                                "customfield_12500": "SY-Bug-22", "status": {"name": "open"},
                                "customfield_12600": [{"name": self.me()}], "customfield_12501": "PM-11"}
                    raise AssertionError(key)
                else:
                    raise AssertionError(route)
                return {"data": [row], "meta": {"pagination": {"current_page": 1, "per_page": size, "total": 1}}}

        out = io.BytesIO()
        with io.TextIOWrapper(out, encoding="utf-8") as stdout, contextlib.redirect_stdout(stdout):
            self.assertEqual(cli.main(["pull", "--assignee", "me"], session=lambda **kw: WirePM()), 0)
            result = json.loads(out.getvalue())
        spec = json.loads((ROOT / "schema/pull.schema.json").read_text())
        self.assertEqual(set(result), set(spec["required"]))
        item_spec = spec["properties"]["items"]["items"]
        by_key = {row["source"]["externalId"]: row for row in result["items"]}
        self.assertEqual(set(by_key), {"PM-11", "PM-22"})
        self.assertEqual(by_key["PM-22"]["meta"]["requirementRef"], "PM-11")
        self.assertEqual(by_key["PM-11"]["meta"]["links"], ["https://docs.example.invalid/prd"])
        for row in by_key.values():
            self.assertEqual(set(row), set(item_spec["required"]))
            for part in ("source", "meta"):
                part_spec = item_spec["properties"][part]
                self.assertLessEqual(set(part_spec["required"]), set(row[part]))
                self.assertLessEqual(set(row[part]), set(part_spec["properties"]))
            self.assertRegex(row["meta"]["taskNumber"], item_spec["properties"]["meta"]["properties"]["taskNumber"]["pattern"])
            self.assertRegex(row["source"]["contentHash"], r"^sha256:[0-9a-f]{64}$")

    def test_unsupported_events_before_network_or_body_access(self):
        with patch.dict(os.environ, SY_PM_ORIGIN="not an origin"):
            for event in ("done", "blocked", "comment"):
                r = self.invoke("writeback", "--id", "PM-123", "--event", event, "--body-file", "/absent",
                                "--idempotency-key", "example")
                self.assertEqual((r.returncode, r.stdout, json.loads(r.stderr)["code"]), (4, "", "UNSUPPORTED_EVENT"))

    def test_explicit_cli_create_one_remote_submission_per_key(self):
        from sy_pm import cli

        class LocalPM:
            origin = ORIGIN
            calls = 0

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return None

            def cookie_values(self):
                return []

            def me(self):
                return "example-account"

            def bind_writer(self, account):
                assert account == "example-account"

            def post(self, path, body):
                if path == "/api/issue/get-fields":
                    return {"create": [{"key": "summary", "name": "主题", "field_type": "input", "required": True}]}
                if path == "/api/issue/get-detail":
                    return {"key": "PM-22", "issue_id": "22", "summary": "示例", "customfield_12500": "SY-Bug-22",
                            "issuetype": {"name": "Bug"}, "status": {"name": "open"}}
                raise AssertionError(path)

            def form(self, path, fields, files):
                type(self).calls += 1
                return {"key": "PM-22", "issue_id": "22"}

        api = LocalPM()
        fields = self.home / "fields.json"
        fields.write_text('{"summary":"示例"}')
        args = ["bug-create", "--fields-file", str(fields), "--execute", "--idempotency-key", "repeatable"]
        results = []
        for _ in range(2):
            out = io.BytesIO()
            with io.TextIOWrapper(out, encoding="utf-8") as stream, contextlib.redirect_stdout(stream):
                self.assertEqual(cli.main(args, session=lambda **kw: api), 0)
                results.append(json.loads(out.getvalue()))
        self.assertTrue(results[0]["verified"])
        self.assertEqual(results[0], results[1])
        self.assertEqual(LocalPM.calls, 1)

    def test_receipt_replays_without_writing_and_pins_exact_bytes(self):
        file = self.home / "fields.json"
        file.write_text("first")
        args = argparse.Namespace(command="bug-create", fields_file=str(file), attachment=[],
                                  execute=True, idempotency_key="k-1")
        calls = []

        def action(frozen):
            file.write_text("different")
            calls.append(Path(frozen.fields_file).read_text())
            return {"ok": True, "verified": True}

        res = execute_once(SimpleNamespace(me=lambda: "example-account", origin=ORIGIN, bind_writer=lambda a: None), args, [file], action)
        with self.assertRaises(PMError) as bad:
            execute_once(SimpleNamespace(me=lambda: "example-account", origin=ORIGIN, bind_writer=lambda a: None), args, [file], action)
        self.assertEqual(bad.exception.code, "KEY_CONFLICT")
        file.write_text("first")
        self.assertEqual(execute_once(SimpleNamespace(me=lambda: "example-account", origin=ORIGIN, bind_writer=lambda a: None), args, [file], action), res)
        self.assertEqual(calls, ["first"])

    def test_failure_before_any_send_releases_the_key(self):
        args = argparse.Namespace(command="bug-status", execute=True, idempotency_key="k-3")
        api = SimpleNamespace(me=lambda: "example-account", origin=ORIGIN, bind_writer=lambda a: None)
        for details in ({"outcome": "not_attempted", "steps": []},
                        {"outcome": "not_attempted", "steps": [{"outcome": "not_attempted", "verified": False}]},
                        {"outcome": "preview", "steps": []}):
            def refuse(_):
                raise PMError("PM_BUG_FIELDS_REQUIRED", "fix input", **details)

            with self.subTest(details=details), self.assertRaises(PMError) as err:
                execute_once(api, args, [], refuse)
            self.assertEqual(err.exception.code, "PM_BUG_FIELDS_REQUIRED")
        self.assertEqual(execute_once(api, args, [], lambda _: {"ok": True}), {"ok": True})

    def test_interrupted_write_blocks_replay(self):
        args = argparse.Namespace(command="bug-status", execute=True, idempotency_key="k-2")

        def fail(_):
            raise PMError("PARTIAL", "read back first")

        api = SimpleNamespace(me=lambda: "example-account", origin=ORIGIN, bind_writer=lambda a: None)
        with self.assertRaises(PMError) as err:
            execute_once(api, args, [], fail)
        self.assertEqual(err.exception.code, "PARTIAL")
        with self.assertRaises(PMError) as err:
            execute_once(api, args, [], lambda _: self.fail("unsafe replay"))
        self.assertEqual(err.exception.code, "RECONCILE_REQUIRED")

    def test_envelope_origin_and_oversized_stdout(self):
        self.assertEqual(decode(b'{"code":0,"data":{"safe":1}}'), {"safe": 1})
        self.assertIsNone(decode(b'{"code":0,"data":null}', empty_transition=True))
        for body, code in ((b'{"code":0,"data":null}', "INVALID_RESPONSE"), (b'{"code":401}', "AUTH_REQUIRED"),
                           (b'{"code":403}', "AUTH_REQUIRED"), (b'{"code":7}', "PM_REJECTED"),
                           (b'{"code":-999,"message":"x"}', "AUTH_REQUIRED"),  # pm-server AuthIssueToken.php:49-65 (b'[]', "INVALID_RESPONSE"),
                           (b'not json', "INVALID_RESPONSE")):
            with self.subTest(body=body), self.assertRaises(PMError) as err:
                decode(body)
            self.assertEqual(err.exception.code, code)
        with self.assertRaises(PMError) as err:
            decode(b'{"code":500,"data":[],"message":"x"}')
        self.assertEqual(err.exception.details, {"pm_code": 500})
        code = """import sys
sys.path.insert(0, sys.argv[1])
from contextlib import nullcontext
from unittest.mock import patch
from sy_pm import cli
with patch.object(cli.flow, 'run', return_value={'items':['x'*1048576]}):
 raise SystemExit(cli.main(['pull','--assignee','me'],session=lambda **kw:nullcontext(None)))"""
        r = subprocess.run([sys.executable, "-B", "-c", code, str(SSO_ROOT)], cwd=ROOT, capture_output=True,
                           env=dict(os.environ, SY_SSO_HOME=str(self.sso)))
        self.assertEqual((r.returncode, r.stdout, json.loads(r.stderr)["code"]), (1, b"", "OUTPUT_LIMIT"))

    def test_cookie_values_never_reach_stdout_or_stderr(self):
        auth = self.fake()
        session = auth.AppSession("pm", ORIGIN, "sample-account")
        session.secrets = ["secret-one", "secret-two"]
        session.post_json = lambda path, body: json.dumps({"code": 0, "data": [{"name": "secret-one", "displayName": "secret-two",
                                                                            "email": "unrelated-secret"}]}).encode()
        auth.SESSIONS["pm"] = session
        with patch.object(transport, "load_sso", return_value=SimpleNamespace(auth=auth)):
            out, err = io.BytesIO(), io.BytesIO()
            with io.TextIOWrapper(out, encoding="utf-8") as stdout, io.TextIOWrapper(err, encoding="utf-8") as stderr, \
                    contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                from sy_pm import cli
                self.assertEqual(cli.main(["users", "--text", "a"], session=lambda **kw: Session()), 0)
                emitted, errors = out.getvalue(), err.getvalue()
        self.assertEqual(json.loads(emitted), [{"name": "[redacted]", "display_name": "[redacted]"}])
        self.assertNotIn(b"secret-one", emitted + errors)
        self.assertNotIn(b"secret-two", emitted + errors)

    def test_sy_pm_keeps_no_application_session_file(self):
        r = self.invoke("status", SY_FAKE_SSO_LOGGED_IN="1")
        self.assertEqual(r.returncode, 0)
        self.assertFalse((self.state / "session.json").exists())
        self.assertFalse(list(self.state.glob("*.json")))
        self.assertFalse(self.state.exists() and any(self.state.iterdir()))


if __name__ == "__main__":
    unittest.main()
