import sys
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    import sqlglot  # noqa: F401
except ImportError:
    sqlglot = None

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL))
from sy_sqlquery import sqlcheck
from sy_sqlquery.common import SQError
from sy_sqlquery import cli

BT = chr(96)

ACCEPTED = [
    "SELECT 1;", "select a, count(*) from t where id=1 group by a order by a limit 20", "select 1 union all select 2",
    "EXPLAIN SELECT a FROM t WHERE id=1;", "explain select 1;", "explain select 1 union select 2",
    "select 'update t; drop database d' as text", "select 1 /* ordinary comment */;", "-- ordinary comment\nselect 1",
    "select * from (select 1 as a) q", "select json_extract(payload, '$.id') from t", "select 'a; b' as text",
    "SELECT 1 -- ignored SLEEP(5)\n", "SELECT 1 --\tignored\n", "SELECT 1 /* --SLEEP(5) // ignored */",
    "SELECT 1 # --SLEEP(5) // ignored\n", "SELECT '1--SLEEP(5)', 'a//b'", 'SELECT "a--b", "c//d"',
    "SELECT " + BT + "a--b" + BT + ", " + BT + "c//d" + BT + " FROM t", "SELECT 'it''s --SLEEP(5)'",
    "SELECT 'escaped\\'--SLEEP(5)'", "SELECT " + BT + "escaped``--name" + BT + " FROM t",
    "select 1 where 1=0", "select 9007199254740993, null", "SELECT 1 ; -- trailing comment", "select 1 /* ; */",
    "select * from db1.t1 join db2.t2 on db1.t1.id = db2.t2.id", "select a from t1 where b in (select c from t2 limit 1)",
    "select 1 from t1 join t2 using(a)", "select 1 from t where match(a) against('x')", "select 1 from dual",
]

REJECTED = {
    "多语句": ["select 1; select 2", "select 1; delete from t", "show databases; delete from t", "select 1;;", "select 'a' ; delete from t", "select 1 -- x\n; select 2"],
    "DML/DDL": ["update t set a=1", "delete from t", "insert into t values(1)", "create table t(id int)", "alter table t nonsense", "drop table t", "replace into t values(1)", "truncate table t"],
    "CALL/SET/USE": ["call proc()", "set @a=1", "use db", "do 1", "values row(1)", "begin", "commit"],
    "锁定读": ["select * from t for update", "select * from t lock in share mode", "select * from (select * from t for update) q",
              "select 1 union select * from t for update", "select * from t limit 1 for update skip locked", "EXPLAIN SELECT 1 FOR UPDATE"],
    "文件输出": ["select 1 into outfile '/tmp/file'", "select 1 into dumpfile '/tmp/file'", "select * from t1 into outfile 'a' fields terminated by ','", "select 1 into @var"],
    "未绑定参数": ["select :param", "select ?", "select @a := 1", "select @@a", "select next 1 values from seq"],
    "可执行注释": ["select 1 /*! into outfile '/tmp/file' */", "select 1 /*M! into outfile '/tmp/file' */", "select /*!40101 1 */", "select SLEEP(1) /*M! */"],
    "休眠/基准/文件读取/锁函数": ["select sleep(10)", "select benchmark(1000000,md5('a'))", "select get_lock('a',1)", "select release_lock('a')",
                          "select load_file('/etc/passwd')", "select db.func()", "select release_all_locks(), is_free_lock('a')",
                          "select sys_exec('x'), master_pos_wait('a',1), wait_for_executed_gtid_set('a',1)", "select nextval('s')", "select SLEEP(5) /*M!100100 */"],
    "SHOW/DESC": ["show databases", "desc t", "describe t"],
    "CTE/窗口函数": ["with q as (select 1) select * from q", "select row_number() over () from t", "select a from t1 qualify row_number() over () = 1"],
    "EXPLAIN ANALYZE": ["explain analyze select 1", "explain extended select 1", "explain format=json select 1", "explain delete from t", "explain"],
    "注释边界": ["SELECT 1--SLEEP(5)", "SELECT 1--+GET_LOCK('x', 1)", "SELECT 1--2; SELECT SLEEP(5)", "EXPLAIN SELECT 1--SLEEP(5)",
             "SELECT 1//* ignored */SLEEP(5)", "SELECT 1// ignored", "SELECT 1 -- ignored\n+SLEEP(5)", "SELECT 1--", "select 'unterminated", "select /* unterminated"],
    "其他语法": ["select 1 procedure analyse()", "select 1 from t1 lateral (select 1) x", "select 1 from t1 pivot(sum(a) for b in (1))",
             "select * from t1 tablesample system(10)", "select /*+ hint */ 1", "select sql_calc_found_rows 1"],
    "反引号函数名": ["select `sleep`(10)", "select `load_file`('/etc/passwd')", "select `get_lock`('a',1)", "select `nextval`('s')",
                 "select `benchmark`(1,1)", "select 1 from t where a in (select `sleep`(1))", "select 1 union select `sleep`(1)",
                 "explain select `sleep`(1)", "select 1 order by `sleep`(1)", "select (select `sleep`(1))", "select 1 from (select `sleep`(1)) q",
                 "select `SLEEP`(1)", "select 1 having `benchmark`(1,1)", "select 1 where exists (select `load_file`('x'))"],
    "LATERAL/JSON_TABLE/派生表": ["select * from t1, lateral (select 1) x", "select * from t1 cross join lateral (select 1) x", "select * from t1 join lateral (select 1) x on 1",
                                 "select * from t, json_table(c, '$' columns (x int path '$')) jt", "select json_table('{}', '$[*]' columns (x int path '$'))",
                                 "select * from (values (1)) v", "select 1 from values (1)", "select * from (select 1) q, unnest([1]) u", "select * from t1, generate_series(1, 3) g"],
    "SELECT * 修饰/集合运算/限定名": ["select * except (a) from t", "select * replace (a as b) from t", "select * from (select 1 except select 2) u",
                                   "select * from (select 1 intersect select 2) u", "select * from t1.t2.t3", "select a.b.c.d from t", "select * from catalog.db.t",
                                   "select * from 1.t", "select 1 union select"],
    "文本要求": ["", " ", "select \x00 1", "select 1" + " " * (64 << 10)],
}


@unittest.skipUnless(sqlglot, "缺少 sqlglot：按 reference.md 安装后运行")
class SqlcheckTest(unittest.TestCase):
    def test_supported_sql_is_accepted(self):
        for sql in ACCEPTED:
            with self.subTest(sql=sql):
                sqlcheck.validate(sql)

    def test_every_rejected_category_has_a_failing_case(self):
        self.assertGreaterEqual(len(REJECTED), 14)
        for category, samples in REJECTED.items():
            for sql in samples:
                with self.subTest(category=category, sql=sql):
                    with self.assertRaises(sqlcheck.Rejected):
                        sqlcheck.validate(sql)

    def test_rejection_message_is_chinese_only_and_without_sql(self):
        for sql in [s for samples in REJECTED.values() for s in samples]:
            with self.assertRaises(sqlcheck.Rejected) as caught:
                sqlcheck.validate(sql)
            text = str(caught.exception)
            self.assertTrue(text and any("\u4e00" <= c <= "\u9fff" for c in text), text)
            self.assertNotIn("/tmp/file", text)
            self.assertNotIn("/etc/passwd", text)

    def test_invalid_utf8_surrogate_is_rejected(self):
        with self.assertRaises(sqlcheck.Rejected):
            sqlcheck.validate("select \udcff")

    def test_explicit_databases(self):
        self.assertEqual(sqlcheck.databases("select a from db1.t1 join db2.t2 on db1.t1.id=db2.t2.id"), {"db1", "db2"})
        self.assertEqual(sqlcheck.databases("select db1.t1.a, t2.b from db1.t1"), {"db1"})
        self.assertEqual(sqlcheck.databases("select " + BT + "db" + BT + ".t.a from " + BT + "db" + BT + ".t"), {"db"})
        self.assertEqual(sqlcheck.databases("select a from t"), set())
        self.assertEqual(sqlcheck.databases("explain select * from db1.t where db1.t.c = 1"), {"db1"})

    def test_missing_dependency_maps_to_dependency_missing(self):
        with patch.dict(sys.modules, {"sqlglot": None}):
            with self.assertRaises(sqlcheck.Rejected) as caught:
                sqlcheck.validate("select 1")
        self.assertEqual(caught.exception.code, "DEPENDENCY_MISSING")
        self.assertIsInstance(caught.exception, SQError)


@unittest.skipUnless(sqlglot, "缺少 sqlglot：按 reference.md 安装后运行")
class CheckedSqlTest(unittest.TestCase):
    def args(self, database, sql):
        return cli.parser().parse_args(["query", "--instance", "i", "--database", database, "--sql", sql])

    def test_matching_or_implicit_database_passes(self):
        self.assertEqual(cli.checked_sql(self.args("db1", "select a from db1.t")), "select a from db1.t")
        self.assertEqual(cli.checked_sql(self.args("db1", "select a from t")), "select a from t")

    def test_cross_database_is_rejected(self):
        with self.assertRaises(SQError) as caught:
            cli.checked_sql(self.args("db1", "select a from db1.t join db2.t on 1"))
        self.assertEqual(caught.exception.code, "DATABASE_MISMATCH")
        self.assertEqual(caught.exception.details, {"databases": ["db1", "db2"]})

    def test_rejected_sql_becomes_sql_rejected_without_echo(self):
        with self.assertRaises(SQError) as caught:
            cli.checked_sql(self.args("db", "select sleep(10) -- private-marker"))
        self.assertEqual(caught.exception.code, "SQL_REJECTED")
        self.assertNotIn("private-marker", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
