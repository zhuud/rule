import io
import json
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

try:
    import sqlglot  # noqa: F401
except ImportError:
    sqlglot = None

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import fakes
from test_client import Loopback
from sy_sqlquery import cli
from sy_sqlquery.client import exit_codes
from sy_sqlquery.common import SQError

SKILL = HERE.parent


def EXIT_CODES():
    return exit_codes()


@unittest.skipUnless(sqlglot, "缺少 sqlglot：按 reference.md 安装后运行")
class CliTest(Loopback):
    def run_cli(self, *argv):
        out, err = io.TextIOWrapper(io.BytesIO(), encoding="utf-8"), io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.buffer.getvalue().decode("utf-8"), err.buffer.getvalue().decode("utf-8")

    def test_instances_lists_mysql_and_filters_candidates_by_default_environment(self):
        code, out, err = self.run_cli("instances")
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        payload = json.loads(out)
        self.assertEqual(payload["code"], "SQLQUERY_INSTANCES_LISTED")
        self.assertEqual([r["name"] for r in payload["data"]], ["MySQL read", "测试"])
        self.assertEqual(payload["candidates"], ["MySQL read"])
        code, out, _ = self.run_cli("instances", "--environment", "test")
        self.assertEqual(json.loads(out)["candidates"], ["测试"])

    def test_databases_and_tables(self):
        code, out, _ = self.run_cli("databases", "--instance", "MySQL read")
        self.assertEqual((code, json.loads(out)["data"], json.loads(out)["code"]), (0, ["example", "shop"], "SQLQUERY_DATABASES_LISTED"))
        code, out, _ = self.run_cli("tables", "--instance", "MySQL read", "--database", "example")
        self.assertEqual((code, json.loads(out)["data"]), (0, ["users", "orders", "coupon"]))

    def test_unknown_instance_is_rejected_before_resource_request(self):
        self.server.calls.clear()
        code, out, err = self.run_cli("databases", "--instance", "Not visible")
        self.assertEqual((code, out), (1, ""))
        failure = json.loads(err)
        self.assertEqual(failure["code"], "INSTANCE_NOT_FOUND")
        self.assertTrue(all(c[1] == "/group/user_all_instances/" for c in self.server.calls))

    def test_query_end_to_end(self):
        code, out, err = self.run_cli("query", "--instance", "MySQL read", "--database", "example", "--sql", "SELECT 1 AS a;", "--limit", "1")
        self.assertEqual((code, err), (0, ""))
        payload = json.loads(out)
        self.assertEqual(payload["code"], "SQLQUERY_QUERY_COMPLETED")
        self.assertEqual(payload["data"]["row_count"], 1)
        self.assertEqual(self.server.calls[-1][2]["limit_num"], ["1"])

    def test_query_default_limit_is_100(self):
        self.run_cli("query", "--instance", "MySQL read", "--database", "example", "--sql", "SELECT 1")
        self.assertEqual(self.server.calls[-1][2]["limit_num"], ["100"])

    def test_rejected_sql_never_reaches_network_and_does_not_echo(self):
        for sql in ("select 1; delete from t", "select * from t for update", "select sleep(1)", "select 1 /*! x */", "select 1--SLEEP(5)",
                    "update t set a=1", "show tables", "with q as (select 1) select * from q", "explain analyze select 1", "select :p"):
            with self.subTest(sql=sql):
                self.server.calls.clear()
                code, out, err = self.run_cli("query", "--instance", "MySQL read", "--database", "example", "--sql", sql + " -- private-marker")
                self.assertEqual((code, out), (2, ""))
                failure = json.loads(err)
                self.assertEqual(failure["code"], "SQL_REJECTED")
                self.assertNotIn("private-marker", err)
                self.assertNotIn("select", err)
                self.assertEqual(self.server.calls, [])

    def test_cross_database_is_rejected(self):
        code, out, err = self.run_cli("query", "--instance", "MySQL read", "--database", "example", "--sql", "select * from shop.t")
        self.assertEqual((code, out), (2, ""))
        failure = json.loads(err)
        self.assertEqual(failure["code"], "DATABASE_MISMATCH")
        self.assertEqual(failure["databases"], ["shop"])

    def test_limit_bounds(self):
        for value in ("0", "1001", "-1"):
            with self.subTest(value=value):
                code, out, err = self.run_cli("query", "--instance", "MySQL read", "--database", "example", "--sql", "select 1", "--limit", value)
                self.assertEqual((code, out), (2, ""))
                self.assertEqual(json.loads(err)["code"], "INVALID_INPUT")
        code, _, _ = self.run_cli("query", "--instance", "MySQL read", "--database", "example", "--sql", "select 1", "--limit", "1000")
        self.assertEqual(code, 0)

    def test_sql_source_is_exactly_one(self):
        for argv in (("query", "--instance", "i", "--database", "d"),
                     ("query", "--instance", "i", "--database", "d", "--sql", "select 1", "--sql-file", "/etc/hosts")):
            with self.subTest(argv=argv):
                code, out, err = self.run_cli(*argv)
                self.assertEqual((code, out), (2, ""))
                failure = json.loads(err)
                self.assertEqual(failure["code"], "INVALID_INPUT")
                self.assertNotIn("/etc/hosts", err)

    def test_sql_file_rules(self):
        directory = Path(self.home.name)
        good = directory / "q.sql"
        good.write_text("SELECT 1 AS probe;", encoding="utf-8")
        code, out, _ = self.run_cli("query", "--instance", "MySQL read", "--database", "example", "--sql-file", str(good))
        self.assertEqual(code, 0)
        bad = directory / "bin.sql"
        bad.write_bytes(b"select 1 from \xff")
        directory.joinpath("big.sql").write_bytes(b" " * (64 << 10) + b"select 1")
        directory.joinpath("empty.sql").write_bytes(b"   ")
        for path, expected in ((directory / "missing.sql", "INVALID_INPUT"), (directory, "INVALID_INPUT"), (bad, "INVALID_INPUT"),
                                (directory / "big.sql", "INVALID_INPUT"), (directory / "empty.sql", "SQL_REJECTED")):
            with self.subTest(path=path.name):
                code, out, err = self.run_cli("query", "--instance", "MySQL read", "--database", "example", "--sql-file", str(path))
                self.assertEqual((code, out), (2, ""))
                self.assertEqual(json.loads(err)["code"], expected)

    def test_timeout_flag_is_removed(self):
        # 超时由 sy-sso 决定；--timeout 不再是参数，避免"只校验格式、实际固定 10s"的假承诺
        for value in ("30s", "5m"):
            with self.subTest(value=value):
                code, out, err = self.run_cli("query", "--instance", "MySQL read", "--database", "example", "--sql", "select 1", "--timeout", value)
                self.assertEqual((code, out), (2, ""))
                self.assertEqual(json.loads(err)["code"], "INVALID_INPUT")
                self.assertNotIn("--timeout", err)

    def test_backtick_function_blacklist_is_enforced_at_every_nesting(self):
        for sql in ("select `sleep`(10)", "select `load_file`('/etc/passwd')", "select `get_lock`('a',1)", "select `nextval`('s')",
                    "select `benchmark`(1,1)", "select 1 from t where a in (select `sleep`(1))", "select 1 union select `sleep`(1)",
                    "explain select `sleep`(1)", "select 1 order by `sleep`(1)", "select (select `sleep`(1))",
                    "select 1 from (select `sleep`(1)) q", "select `SLEEP`(1)", "select 1 where exists (select `load_file`('x'))",
                    "select 1 from t1 join (select 2) x on `get_lock`('a',1)", "select 1 having `benchmark`(1,1)"):
            with self.subTest(sql=sql):
                self.server.calls.clear()
                code, out, err = self.run_cli("query", "--instance", "MySQL read", "--database", "example", "--sql", sql)
                self.assertEqual((code, out), (2, ""))
                self.assertEqual(json.loads(err)["code"], "SQL_REJECTED")
                self.assertEqual(self.server.calls, [])

    def test_reference_rejected_syntax_is_rejected(self):
        # 参考 sqlparser 拒绝、sqlglot MySQL 方言会放行的语法：LATERAL、JSON_TABLE、SELECT * EXCEPT、VALUES 派生表、EXCEPT/INTERSECT、三段限定名
        for sql in ("select * from t1, lateral (select 1) x", "select * from t1 cross join lateral (select 1) x",
                    "select * from t1 join lateral (select 1) x on 1", "select * from t, json_table(c, '$' columns (x int path '$')) jt",
                    "select json_table('{}', '$[*]' columns (x int path '$'))", "select * except (a) from t", "select * replace (a as b) from t",
                    "select * from (values (1)) v", "select 1 from values (1)", "select * from (select 1 except select 2) u",
                    "select * from (select 1 intersect select 2) u", "select * from t1.t2.t3", "select a.b.c.d from t", "select * from catalog.db.t",
                    "select * from 1.t", "select 1 union select", "select * from (select 1) q, unnest([1]) u", "select * from t1, generate_series(1, 3) g"):
            with self.subTest(sql=sql):
                code, out, err = self.run_cli("query", "--instance", "MySQL read", "--database", "example", "--sql", sql)
                self.assertEqual((code, out), (2, ""))
                self.assertEqual(json.loads(err)["code"], "SQL_REJECTED")

    def test_output_redacts_cookie_values(self):
        self.server.query_body = {"column_list": ["a", "b"], "rows": [["csrf-fixture", "fixture-session"]]}
        code, out, err = self.run_cli("query", "--instance", "MySQL read", "--database", "example", "--sql", "select a, b")
        self.assertEqual((code, err), (0, ""))
        self.assertNotIn("csrf-fixture", out)
        self.assertNotIn("fixture-session", out)
        self.assertIn("[redacted]", out)

    def test_find_one_command_instance_database_table(self):
        code, out, err = self.run_cli("find", "--like", "oupon")
        self.assertEqual((code, err), (0, ""))
        payload = json.loads(out)
        self.assertEqual(payload["code"], "SQLQUERY_RESOURCES_FOUND")
        self.assertEqual(payload["data"]["matches"], [{"instance": "MySQL read", "databases": [], "tables": [{"database": "example", "table": "coupon"}]}])
        self.assertEqual(payload["data"]["test_environment"], False)
        paths = [c[1] for c in self.server.calls]
        self.assertEqual(paths[0], "/group/user_all_instances/")
        self.assertTrue(all(p == "/instance/instance_resource/" for p in paths[1:]), paths)
        self.assertNotIn(("测试", "coupon"), [(m["instance"], t["table"]) for m in payload["data"]["matches"] for t in m["tables"]])

    def test_find_test_environment_and_instance_scope(self):
        self.server.tables[("测试", "example")] = ["users", "coupon_test"]
        code, out, err = self.run_cli("find", "--like", "coupon", "--test")
        self.assertEqual((code, err), (0, ""))
        payload = json.loads(out)
        self.assertEqual([m["instance"] for m in payload["data"]["matches"]], ["测试"])
        self.assertEqual(payload["data"]["matches"][0]["tables"], [{"database": "example", "table": "coupon_test"}])
        code, out, err = self.run_cli("find", "--like", "users", "--instance", "测试")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual([m["instance"] for m in json.loads(out)["data"]["matches"]], ["测试"])

    def test_find_zero_match_and_unknown_instance_never_fall_back(self):
        code, out, err = self.run_cli("find", "--like", "zzz-no-such-table")
        self.assertEqual((code, err), (0, ""))
        code, out, err = self.run_cli("find", "--like", "users", "--instance", "Not visible")
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(json.loads(err)["code"], "INSTANCE_NOT_FOUND")
        code, out, err = self.run_cli("find", "--like", "users", "--test", "--instance", "MySQL read")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual([m["instance"] for m in json.loads(out)["data"]["matches"]], ["MySQL read"])

    def test_find_large_instance_without_database_hit_is_skipped_unless_targeted(self):
        names = ["db%d" % i for i in range(7)]
        self.server.databases["MySQL read"] = names
        self.server.tables[("MySQL read", "db3")] = ["coupon"]
        code, out, err = self.run_cli("find", "--like", "coupon")
        self.assertEqual((code, err), (0, ""))
        payload = json.loads(out)["data"]
        self.assertEqual(payload["matches"], [])
        self.assertEqual(payload["skipped"], [{"instance": "MySQL read", "reason": "NO_DATABASE_NAME_HIT", "databases": 7}])
        code, out, err = self.run_cli("find", "--like", "coupon", "--instance", "MySQL read")
        self.assertEqual((code, err), (0, ""))
        payload = json.loads(out)["data"]
        self.assertEqual(payload["matches"], [{"instance": "MySQL read", "databases": [], "tables": [{"database": "db3", "table": "coupon"}]}])
        self.assertEqual(payload["skipped"], [])

    def test_find_rejects_bad_keyword_before_network(self):
        self.server.calls.clear()
        for value in ("", "  x", "x ", "%%%", "_", "a" * 129, "a\nb"):
            with self.subTest(value=value):
                code, out, err = self.run_cli("find", "--like", value)
                self.assertEqual((code, out), (2, ""))
                self.assertEqual(json.loads(err)["code"], "INVALID_INPUT")
        self.assertEqual(self.server.calls, [])

    def test_describe_uses_information_schema_through_the_same_gate(self):
        self.server.calls.clear()
        self.server.query_body = {"column_list": ["COLUMN_NAME", "COLUMN_TYPE", "IS_NULLABLE", "COLUMN_DEFAULT", "COLUMN_COMMENT"],
                                  "rows": [["id", "bigint(20) unsigned", "NO", None, "主键"], ["amount", "decimal(10,2)", "YES", "0.00", "金额"]]}
        code, out, err = self.run_cli("describe", "--instance", "MySQL read", "--database", "shop", "--table", "tb_coupon")
        self.assertEqual((code, err), (0, ""))
        payload = json.loads(out)
        self.assertEqual(payload["code"], "SQLQUERY_TABLE_DESCRIBED")
        self.assertEqual((payload["data"]["row_count"], payload["data"]["rows"][1][3]), (2, "0.00"))
        method, path, form, headers = self.server.calls[-1]
        self.assertEqual((method, path), ("POST", "/query/"))
        sql = form["sql_content"][0]
        self.assertIn("information_schema.columns", sql)
        self.assertIn("BINARY table_schema = X'73686f70'", sql)
        self.assertIn("BINARY table_name = X'74625f636f75706f6e'", sql)
        self.assertEqual([call[1] for call in self.server.calls], ["/group/user_all_instances/", "/query/"])
        self.assertEqual(headers["X-CSRFToken"], "csrf-fixture")

    def test_describe_rejects_bad_names_before_network(self):
        self.server.calls.clear()
        for argv in (("describe", "--instance", " ", "--database", "d", "--table", "t"),
                     ("describe", "--instance", "i", "--database", "d", "--table", "a\nb"),
                     ("describe", "--instance", "i", "--database", "", "--table", "t")):
            with self.subTest(argv=argv):
                code, out, err = self.run_cli(*argv)
                self.assertEqual((code, out), (2, ""))
                self.assertEqual(json.loads(err)["code"], "INVALID_INPUT")
        self.assertEqual(self.server.calls, [])

    def test_auth_required_has_no_automatic_login(self):
        self.auth.STATE["session"] = fakes.Session(self.server.origin, [])
        self.auth.STATE["calls"] = []
        code, out, err = self.run_cli("instances")
        self.assertEqual((code, out), (EXIT_CODES()["AUTH_REQUIRED"], ""))
        self.assertEqual(json.loads(err)["code"], "AUTH_REQUIRED")
        self.assertEqual(self.auth.STATE["calls"], [("app_session", "sqlquery")])
        self.assertNotIn("login", str(self.auth.STATE["calls"]))

    def test_login_and_status_forward_to_sso(self):
        self.auth.STATE["calls"] = []
        code, out, _ = self.run_cli("status")
        self.assertEqual((code, json.loads(out)), (0, {"ok": True, "code": "AUTHENTICATED", "system": "sqlquery"}))
        code, out, err = self.run_cli("login")
        self.assertEqual(code, 0)
        self.assertEqual(self.auth.STATE["calls"], [("status", "sqlquery"), ("login", "sqlquery", True)])

    def test_sso_failures_are_mapped_without_their_text(self):
        self.auth.STATE["failure"] = "AUTH_TIMEOUT"
        code, out, err = self.run_cli("status")
        self.assertEqual((code, out), (EXIT_CODES()["AUTH_TIMEOUT"], ""))
        self.assertEqual(json.loads(err)["code"], "AUTH_TIMEOUT")

    def test_platform_failure_exit_code(self):
        self.server.query_status = 3
        code, out, err = self.run_cli("query", "--instance", "MySQL read", "--database", "example", "--sql", "select 1")
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(json.loads(err)["code"], "SQLQUERY_REJECTED")
        self.assertNotIn("private platform message", err)

    def test_output_limit(self):
        self.server.query_body = {"column_list": ["a"], "rows": [["x" * 600000], ["y" * 600000]]}
        code, out, err = self.run_cli("query", "--instance", "MySQL read", "--database", "example", "--sql", "select a", "--limit", "10")
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(json.loads(err)["code"], "OUTPUT_LIMIT")

    def test_missing_sso_is_dependency_missing(self):
        with patch.dict(os.environ, {"SY_SSO_HOME": str(Path(self.home.name) / "absent")}):
            code, out, err = self.run_cli("instances")
        self.assertEqual((code, out), (2, ""))
        self.assertEqual(json.loads(err)["code"], "DEPENDENCY_MISSING")


@unittest.skipUnless(sqlglot, "缺少 sqlglot：按 reference.md 安装后运行")
class BinTest(Loopback):
    def stub_env(self, home=None):
        return dict(os.environ, SY_SSO_HOME=str(home or self.sso_home), SY_SSO_STUB_ORIGIN=self.server.origin, PYTHONDONTWRITEBYTECODE="1",
                    PYTHONPATH=fakes.child_pythonpath())

    def test_bin_help_exits_zero_without_sso(self):
        env = dict(os.environ, SY_SSO_HOME=str(Path(self.home.name) / "absent"), PYTHONDONTWRITEBYTECODE="1")
        for argv in (["--help"], ["query", "--help"], ["instances", "--help"]):
            with self.subTest(argv=argv):
                done = subprocess.run([sys.executable, "-B", str(SKILL / "bin" / "sy-sqlquery"), *argv], env=env, capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertTrue(done.stdout.startswith("usage:"))
                self.assertEqual(done.stderr, "")

    def test_bin_query_over_loopback(self):
        done = subprocess.run([sys.executable, "-B", str(SKILL / "bin" / "sy-sqlquery"), "query", "--instance", "MySQL read", "--database", "example",
                               "--sql", "SELECT 1 AS a", "--limit", "1"], env=self.stub_env(), capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["code"], "SQLQUERY_QUERY_COMPLETED")

    def test_bin_rejected_sql_json_on_stderr(self):
        done = subprocess.run([sys.executable, "-B", str(SKILL / "bin" / "sy-sqlquery"), "query", "--instance", "MySQL read", "--database", "example",
                               "--sql", "select * from t for update"], env=self.stub_env(), capture_output=True, text=True)
        self.assertEqual(done.returncode, 2)
        self.assertEqual(done.stdout, "")
        self.assertEqual(json.loads(done.stderr)["code"], "SQL_REJECTED")

    def test_bin_rejects_sqlglot_absent_as_dependency_missing(self):
        code = "import sys; sys.modules['sqlglot']=None; sys.path.insert(0, sys.argv[1]); from sy_sqlquery.cli import main; sys.exit(main(sys.argv[2:]))"
        done = subprocess.run([sys.executable, "-B", "-c", code, str(SKILL), "query", "--instance", "MySQL read", "--database", "example", "--sql", "select 1"], env=self.stub_env(), capture_output=True, text=True)
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertEqual(json.loads(done.stderr)["code"], "DEPENDENCY_MISSING")


class StaticTest(unittest.TestCase):
    def test_error_messages_are_chinese_without_urls_or_credentials(self):
        import re
        sources = sorted((SKILL / "sy_sqlquery").glob("*.py"))
        seen = 0
        for path in sources:
            for call in re.findall(r'(?:SQError)\("[A-Z_]+", "([^"]*)"', path.read_text(encoding="utf-8")) + re.findall(r'_reject\("([^"]*)"', path.read_text(encoding="utf-8")):
                seen += 1
                self.assertTrue(any("\u4e00" <= c <= "\u9fff" for c in call), (path.name, call))
                self.assertNotIn("http", call)
                self.assertNotIn("sy.soyoung", call)
        self.assertGreater(seen, 40)


if __name__ == "__main__":
    unittest.main()
