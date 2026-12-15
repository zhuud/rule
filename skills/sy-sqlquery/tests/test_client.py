import json
import os
import sys
import tempfile
import unittest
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
from sy_sqlquery import client, resources
from sy_sqlquery.client import Client, emit, encode_json, envelope, plain
from sy_sqlquery.common import SQError
from decimal import Decimal


class Loopback(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.sso_home = Path(self.home.name) / "sy-sso"
        fakes.write_stub(self.sso_home)
        self.server = fakes.FakeSQLQuery().start()
        self.env = patch.dict(os.environ, {"SY_SSO_HOME": str(self.sso_home), "HOME": self.home.name})
        self.env.start()
        for name in [m for m in sys.modules if m == "sy_sso" or m.startswith("sy_sso.")]:
            del sys.modules[name]
        sys.path.insert(0, str(self.sso_home))
        self.auth = self.reload_auth()
        self.auth.STATE["session"] = fakes.Session(self.server.origin, [{"name": "sessionid", "value": "fixture-session"}, {"name": "csrftoken", "value": "csrf-fixture"}])

    def reload_auth(self):
        from sy_sso import auth
        return auth

    def tearDown(self):
        self.env.stop()
        self.server.stop()
        for name in [m for m in sys.modules if m == "sy_sso" or m.startswith("sy_sso.")]:
            del sys.modules[name]
        sys.path.remove(str(self.sso_home))
        self.home.cleanup()


@unittest.skipUnless(sqlglot, "缺少 sqlglot：按 reference.md 安装后运行")
class ClientTest(Loopback):
    def api(self):
        return Client(client.open_session().session)

    def test_instances_keep_only_mysql_and_drop_unknown_fields(self):
        rows = self.api().instances()
        self.assertEqual(rows, [{"name": "MySQL read", "db_type": "mysql"}, {"name": "测试", "db_type": "mysql"}])
        query = self.server.calls[0]
        self.assertEqual(query[1], "/group/user_all_instances/")
        self.assertEqual(query[2], {"tag_codes[]": ["can_read"]})
        self.assertIn("sessionid=fixture-session", query[3]["Cookie"])

    def test_databases_and_tables_use_encoded_resource_params(self):
        api = self.api()
        self.assertEqual(api.resources("MySQL read"), ["example", "shop"])
        self.assertEqual(api.resources("MySQL read", "example"), ["users", "orders", "coupon"])
        _, path, q, _ = self.server.calls[-1]
        self.assertEqual(path, "/instance/instance_resource/")
        self.assertEqual(q, {"instance_name": ["MySQL read"], "resource_type": ["table"], "db_name": ["example"], "schema_name": [""]})

    def test_query_posts_form_with_csrf_and_keeps_precision(self):
        api = self.api()
        data = api.query("MySQL read", "example", "SELECT 1 AS a;", 5)
        method, path, form, headers = self.server.calls[-1]
        self.assertEqual((method, path), ("POST", "/query/"))
        self.assertEqual(form, {"instance_name": ["MySQL read"], "db_name": ["example"], "schema_name": [""], "tb_name": [""],
                                "sql_content": ["SELECT 1 AS a;"], "limit_num": ["5"]})
        self.assertEqual(headers["X-CSRFToken"], "csrf-fixture")
        self.assertEqual(headers["X-Requested-With"], "XMLHttpRequest")
        self.assertEqual(headers["Content-Type"], "application/x-www-form-urlencoded")
        raw = encode_json(data).decode()
        self.assertIn('"rows":[[9007199254740993,null,"Example","12.30"]]', raw)
        self.assertNotIn("full_sql", raw)
        self.assertNotIn("private", raw)
        self.assertEqual(data["row_count"], 1)
        self.assertEqual(data["query_time"].text, "0.001")

    def test_empty_result_keeps_columns(self):
        self.server.query_body = {"column_list": ["a"], "rows": [], "query_time": 0.5}
        data = self.api().query("MySQL read", "example", "select a where 1=0", 10)
        self.assertEqual((data["columns"], data["rows"], data["row_count"]), (["a"], [], 0))

    def test_platform_failure_does_not_echo_message(self):
        self.server.query_status = 2
        with self.assertRaises(SQError) as caught:
            self.api().query("MySQL read", "example", "select 1", 10)
        self.assertEqual(caught.exception.code, "SQLQUERY_REJECTED")
        self.assertNotIn("private platform message", str(caught.exception))

    def test_platform_auth_failure_maps_to_auth_required(self):
        self.server.query_status = 401
        with self.assertRaises(SQError) as caught:
            self.api().query("MySQL read", "example", "select 1", 10)
        self.assertEqual(caught.exception.code, "AUTH_REQUIRED")

    def test_bad_csrf_is_auth_required_not_empty_result(self):
        self.server.expected_csrf = "wrong"
        with self.assertRaises(SQError) as caught:
            self.api().query("MySQL read", "example", "select 1", 10)
        self.assertEqual(caught.exception.code, "AUTH_REQUIRED")

    def test_row_width_mismatch_is_invalid_response(self):
        self.server.query_body = {"column_list": ["a", "b"], "rows": [[1]]}
        with self.assertRaises(SQError) as caught:
            self.api().query("MySQL read", "example", "select a, b", 10)
        self.assertEqual(caught.exception.code, "INVALID_RESPONSE")

    def test_rows_over_limit_is_invalid_response(self):
        self.server.query_body = {"column_list": ["a"], "rows": [[1], [2]]}
        with self.assertRaises(SQError) as caught:
            self.api().query("MySQL read", "example", "select a", 1)
        self.assertEqual(caught.exception.code, "INVALID_RESPONSE")

    def test_missing_cookies_block_before_network(self):
        session = fakes.Session(self.server.origin, [])
        api = Client(session)
        self.server.calls.clear()
        with self.assertRaises(SQError) as caught:
            api.query("MySQL read", "example", "select 1", 1)
        self.assertEqual(caught.exception.code, "AUTH_REQUIRED")
        self.assertEqual(self.server.calls, [])

    def test_rotated_csrf_cookie_is_used_on_the_next_request(self):
        self.server.rotate = True
        api = self.api()
        api.query("MySQL read", "example", "select 1", 1)
        self.server.expected_csrf = "csrf-rotated"
        api.query("MySQL read", "example", "select 1", 1)
        self.assertEqual(self.server.calls[-1][3]["X-CSRFToken"], "csrf-rotated")

    def test_untrusted_origin_is_config_error(self):
        with self.assertRaises(SQError) as caught:
            Client(fakes.Session("https://evil.example.invalid", []))
        self.assertEqual(caught.exception.code, "CONFIG_ERROR")

    def test_integer_metrics_are_accepted_like_the_reference_parsefloat(self):
        # seconds_behind_master: 0 是常见真实值；参考 query.go:127-139 的 ParseFloat 对整数字面量通过
        self.server.query_body = {"column_list": ["a"], "rows": [[1]], "query_time": 0, "mask_time": 1, "seconds_behind_master": 0}
        data = self.api().query("MySQL read", "example", "select a", 10)
        self.assertEqual((data["query_time"].text, data["mask_time"].text, data["seconds_behind_master"].text), ("0", "1", "0"))
        for bad in (-1, True, {"token": "x"}, "abc"):
            with self.subTest(bad=bad):
                self.server.query_body = {"column_list": ["a"], "rows": [[1]], "seconds_behind_master": bad}
                with self.assertRaises(SQError) as caught:
                    self.api().query("MySQL read", "example", "select a", 10)
                self.assertEqual(caught.exception.code, "INVALID_RESPONSE")

    def test_emit_redacts_cookie_values_and_keeps_big_integers_exact(self):
        # 脱敏只发生在写 stdout 前（cli.main → emit），并且不能让大整数经 float 往返
        from sy_sqlquery.client import RawNumber, emit
        api = self.api()
        result = {"ok": True, "data": {"rows": [["csrf-fixture fixture-session", RawNumber("9007199254740993.5")]]}}
        raw = emit(result, api).decode()
        self.assertNotIn("csrf-fixture", raw)
        self.assertNotIn("fixture-session", raw)
        self.assertIn("[redacted]", raw)
        self.assertIn("9007199254740993.5", raw)
        self.assertEqual(emit({"ok": True}, None), b'{"ok":true}')


class EnvelopeTest(unittest.TestCase):
    def test_status_required(self):
        for body in (b"{}", b"[]", b'{"status":"0","data":1}', b"not json", b'{"status":0,"data":1,"data":2}'):
            with self.subTest(body=body), self.assertRaises(SQError) as caught:
                envelope(body)
            self.assertEqual(caught.exception.code, "INVALID_RESPONSE")

    def test_data_required_on_success(self):
        for body in (b'{"status":0}', b'{"status":0,"data":null}'):
            with self.subTest(body=body), self.assertRaises(SQError) as caught:
                envelope(body)
            self.assertEqual(caught.exception.code, "INVALID_RESPONSE")

    def test_plain_preserves_exact_decimal(self):
        out = encode_json(plain({"a": Decimal("0.1"), "b": [Decimal("9007199254740993.5")], "c": None})).decode()
        self.assertEqual(out, '{"a":0.1,"b":[9007199254740993.5],"c":null}')

    def test_wire_numeric_literals_and_marker_like_strings_round_trip(self):
        data = envelope(b'{"status":0,"data":[9007199254740993.50,1e+1000000,"\\ue000num:0\\ue000"]}')
        self.assertEqual(encode_json(data).decode(), '[9007199254740993.50,1e+1000000,"\ue000num:0\ue000"]')
        with self.assertRaises(SQError):
            envelope(b'{"status":0,"data":NaN}')

    def test_redaction_preserves_numeric_and_structural_json_tokens(self):
        from types import SimpleNamespace
        api = SimpleNamespace(cookie_values=lambda: ["true", "12", '\\fixture'])
        result = {"ok": True, "rows": [120, None, "true12", '\\fixture']}
        self.assertEqual(json.loads(emit(result, api)), {"ok": True, "rows": [120, None, "[redacted][redacted]", "[redacted]"]})


class ResourcesTest(unittest.TestCase):
    rows = [{"name": "测试", "db_type": "mysql"}, {"name": "MySQL read", "db_type": "mysql"}, {"name": "MySQL replica", "db_type": "mysql"}]

    def test_test_environment_keeps_only_exact_name(self):
        self.assertEqual(resources.select_instances(self.rows, test_environment=True), [{"name": "测试", "db_type": "mysql"}])

    def test_other_environment_excludes_test_including_unsatisfied_substrings(self):
        names = [r["name"] for r in resources.select_instances(self.rows, test_environment=False)]
        self.assertEqual(names, ["MySQL read", "MySQL replica"])

    def test_test_environment_never_falls_back(self):
        self.assertEqual(resources.select_instances([{"name": "测试", "db_type": "mysql"}], test_environment=False), [])
        self.assertEqual(resources.select_instances(self.rows[1:], test_environment=True), [])

    def test_resource_name_rules(self):
        for bad in ("", " a", "a ", "a\nb", None, "x" * 300):
            with self.subTest(bad=bad), self.assertRaises(SQError) as caught:
                resources.resource_name(bad, "库名")
            self.assertEqual(caught.exception.code, "INVALID_INPUT")


if __name__ == "__main__":
    unittest.main()
