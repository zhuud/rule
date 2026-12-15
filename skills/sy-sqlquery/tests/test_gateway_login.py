"""Loopback end-to-end: the real sy-sso opens the SQLQuery session (gateway + /login/ → /authenticate → landing), then
the real sy-sqlquery binary reuses it. Reuses sy-sso's own fake world; only Archery's JSON routes are added here."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

try:
    import sqlglot  # noqa: F401
except ImportError:
    sqlglot = None

SKILLS = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes  # noqa: E402

SSO = SKILLS / "sy-sso/bin/sy-sso"
SSO_AUTH = SKILLS / "sy-sso/sy_sso/auth.py"
BIN = SKILLS / "sy-sqlquery/bin/sy-sqlquery"
ARCHERY = ("/group/user_all_instances/", "/instance/instance_resource/", "/query/")
# Every fixture value sy-sso's world issues; none may reach stdout or stderr.
SECRETS = ("post-fixture", "sq-one-fixture", "sq-two-fixture", "code-fixture", "sq-session-fixture", "sq-csrf-fixture",
           "sq-bootstrap-fixture")


def world_module():
    if not SSO_AUTH.is_file():
        return None
    sys.path.insert(0, str(SSO_AUTH.parents[1]))
    sys.path.insert(0, str(SSO_AUTH.parents[1] / "tests"))
    try:
        import test_auth
        from sy_sso import auth  # noqa: F401
        return test_auth
    except Exception:
        return None


TEST_AUTH = world_module()


def archery_world(test_auth):
    """sy-sso's world plus Archery's three JSON routes on the SQLQuery origin, so the real binary can run a query."""
    world = test_auth.start_world()
    world.sqlquery_calls = []
    base = test_auth.app_handler(world, "sqlquery")

    class Archery(base):
        def dispatch(self, method):
            url = urlsplit(self.path)
            if url.path not in ARCHERY:
                return base.dispatch(self, method)
            world.sqlquery_calls.append((method, url.path, parse_qs(url.query, keep_blank_values=True), dict(self.headers)))
            if not world.app_ok(self.headers, "sqlquery"):
                return self.json(401, {"status": 401})
            if url.path == "/group/user_all_instances/":
                return self.json(200, {"status": 0, "data": [
                    {"instance_name": "MySQL read", "db_type": "mysql", "password": "private-secret"},
                    {"instance_name": "测试", "db_type": "mysql"}, {"instance_name": "Redis read", "db_type": "redis"}]})
            if url.path == "/instance/instance_resource/":
                return self.json(200, {"status": 0, "data": ["example", "shop"]})
            length = int(self.headers.get("Content-Length", 0))
            form = parse_qs(self.rfile.read(length).decode("utf-8"), keep_blank_values=True)
            if self.headers.get("X-CSRFToken") != "sq-csrf-fixture" or self.headers.get("Content-Type") != "application/x-www-form-urlencoded" \
                    or self.headers.get("X-Requested-With") != "XMLHttpRequest":
                return self.json(200, {"status": 1, "msg": "private platform message"})
            return self.json(200, {"status": 0, "data": {"column_list": ["probe", "note"], "rows": [[1, "sq-session-fixture"]],
                                                         "query_time": 0, "seconds_behind_master": 0, "full_sql": "private-sql"}})

    # Replace the plain SQLQuery app server with one that also answers Archery's routes (same world, new loopback port).
    world.servers["sqlquery"].shutdown()
    world.servers["sqlquery"].server_close()
    world.start("sqlquery", Archery)
    return world


@unittest.skipUnless(sqlglot and TEST_AUTH is not None, "需要 sqlglot 与可加载的 sy_sso.auth：端到端回环用例等待依赖落盘")
class GatewayLoginTest(unittest.TestCase):
    def setUp(self):
        self.world = archery_world(TEST_AUTH)
        self.addCleanup(self.world.stop)
        tmp = tempfile.TemporaryDirectory(prefix="sy-sqlquery e2e ")
        self.addCleanup(tmp.cleanup)
        self.env = {"HOME": tmp.name, "TMPDIR": tmp.name, "PATH": os.pathsep.join((str(Path(sys.executable).parent), "/usr/bin", "/bin")),
                    "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": fakes.child_pythonpath(), "SY_SSO_HOME": str(SKILLS / "sy-sso"),
                    "SY_SSO_GATEWAY_ORIGIN": self.world.origins["gateway"],
                    "SY_SSO_ORIGIN": self.world.origins["sso"], "SY_PM_ORIGIN": self.world.origins["pm"],
                    "SY_SQLQUERY_ORIGIN": self.world.origins["sqlquery"], "SY_WHARF_ORIGIN": self.world.origins["wharf"]}

    def cli(self, *args, timeout=30):
        return subprocess.run([str(a) for a in args], capture_output=True, text=True, env=self.env, timeout=timeout)

    def test_sy_sso_login_then_real_binary_queries_with_csrf_and_no_secret_leaks(self):
        # One QR for PM; SQLQuery then reuses the gateway session and opens its app session through the bootstrap chain.
        self.world.scanned["gateway"] = True
        pm = self.cli(SSO, "login", "--system", "pm")
        self.assertEqual(pm.returncode, 0, pm.stderr)
        self.world.calls.clear()
        login = self.cli(SSO, "login", "--system", "sqlquery")
        self.assertEqual((login.returncode, login.stderr), (0, ""), login.stdout)
        self.assertEqual(json.loads(login.stdout), {"ok": True, "code": "AUTHENTICATED", "system": "sqlquery"})
        self.assertNotIn(("gateway", "POST", "/api/g/sso/login/fsqr"), self.world.calls)
        self.assertIn(("sqlquery", "GET", "/login/"), self.world.calls)

        status = self.cli(BIN, "status")
        self.assertEqual((status.returncode, json.loads(status.stdout), status.stderr),
                         (0, {"ok": True, "code": "AUTHENTICATED", "system": "sqlquery", "user": "sqlquery"}, ""))

        done = self.cli(BIN, "query", "--instance", "MySQL read", "--database", "example", "--sql", "SELECT 1 AS probe", "--limit", "1")
        self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
        payload = json.loads(done.stdout)
        self.assertEqual(payload["code"], "SQLQUERY_QUERY_COMPLETED")
        self.assertEqual((payload["data"]["columns"], payload["data"]["row_count"]), (["probe", "note"], 1))
        # The reference contract (business_sqlquery.go / query.go): form fields, CSRF header from the csrftoken cookie,
        # X-Requested-With, form content type, default limit 100 when --limit is absent.
        method, path, query, headers = self.world.sqlquery_calls[-1]
        self.assertEqual((method, path), ("POST", "/query/"))
        self.assertEqual(headers["X-CSRFToken"], "sq-csrf-fixture")
        self.assertEqual(headers["X-Requested-With"], "XMLHttpRequest")
        self.assertEqual(headers["Content-Type"], "application/x-www-form-urlencoded")
        self.assertIn("sessionid=sq-session-fixture", headers["Cookie"])
        # Result redaction: the row carried a fixture cookie value, it must come back as [redacted]; nothing else leaks.
        self.assertEqual(payload["data"]["rows"], [[1, "[redacted]"]])
        for secret in SECRETS:
            self.assertNotIn(secret, done.stdout + done.stderr + status.stdout + status.stderr + login.stdout + login.stderr)
        self.assertNotIn("private-sql", done.stdout)
        self.assertNotIn("private platform message", done.stdout)

    def test_instances_and_find_reuse_the_sy_sso_session_without_touching_the_gateway(self):
        self.world.scanned["gateway"] = True
        self.assertEqual(self.cli(SSO, "login", "--system", "pm").returncode, 0)
        self.assertEqual(self.cli(SSO, "login", "--system", "sqlquery").returncode, 0)
        self.world.calls.clear()
        listed = self.cli(BIN, "instances")
        self.assertEqual((listed.returncode, json.loads(listed.stdout)["candidates"]), (0, ["MySQL read"]))
        # Reuse may only re-verify the entry page (ValidatedSession in the reference); never the gateway or the chain.
        self.assertEqual([c for c in self.world.calls if c[0] != "sqlquery"], [])
        self.assertEqual([c[2] for c in self.world.calls], ["/sqlquery/"])
        for secret in SECRETS:
            self.assertNotIn(secret, listed.stdout + listed.stderr)

    def test_query_without_session_is_auth_required_and_never_logs_in(self):
        self.world.calls.clear()
        done = self.cli(BIN, "query", "--instance", "MySQL read", "--database", "example", "--sql", "select 1")
        self.assertEqual((done.returncode, done.stdout, json.loads(done.stderr)["code"]), (2, "", "AUTH_REQUIRED"))
        self.assertNotIn("二维码", done.stderr)
        self.assertNotIn(("gateway", "POST", "/api/g/sso/login/fsqr"), self.world.calls)


if __name__ == "__main__":
    unittest.main()
