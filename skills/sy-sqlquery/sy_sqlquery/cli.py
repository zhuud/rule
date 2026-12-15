import argparse
import os
import stat
import sys

from . import client, discover, resources, sqlcheck
from .client import emit, exit_codes, load_sso
from .common import MAX_OUTPUT, MESSAGES, SQError

LIMIT_DEFAULT, LIMIT_MAX = 100, 1000


class Parser(argparse.ArgumentParser):
    def error(self, _):
        raise SQError("INVALID_INPUT", "参数不合法，请查阅对应子命令的 --help")


def parser():
    root = Parser(prog="sy-sqlquery", description="新氧 SQLQuery 只读查询：实例、库、表发现与单条 SELECT/UNION")
    subs = root.add_subparsers(dest="command", required=True)
    listing = subs.add_parser("instances", help="列出当前会话可见的 MySQL 实例")
    listing.add_argument("--environment", choices=("test", "other"), default="other",
                         help="test：只保留精确名为「测试」的实例；other（默认，含未说明环境）：排除「测试」")
    finder = subs.add_parser("find", help="一条命令完成实例筛选→库名匹配→表名匹配，只输出候选不自动选")
    finder.add_argument("--like", required=True, help="关键词，按字面子串匹配库名与表名")
    finder.add_argument("--instance", help="只在指定实例内查找；默认按环境规则筛选全部可见实例")
    finder.add_argument("--test", action="store_true", help="测试环境：只保留精确名为「测试」的实例")
    for name, desc in (("databases", "列出实例内的数据库"), ("tables", "列出实例内某库的表")):
        sub = subs.add_parser(name, help=desc)
        sub.add_argument("--instance", required=True, help="精确 MySQL 实例名")
        if name == "tables":
            sub.add_argument("--database", required=True, help="精确数据库名")
    describing = subs.add_parser("describe", help="用 information_schema.columns 取回列名、类型、可空、默认值与注释")
    describing.add_argument("--instance", required=True, help="精确 MySQL 实例名")
    describing.add_argument("--database", required=True, help="精确数据库名")
    describing.add_argument("--table", required=True, help="精确表名")
    query = subs.add_parser("query", help="执行单条 SELECT/UNION 或其 EXPLAIN")
    query.add_argument("--instance", required=True, help="精确 MySQL 实例名")
    query.add_argument("--database", required=True, help="精确数据库名；SQL 中的显式库名必须与之一致")
    source = query.add_mutually_exclusive_group(required=True)
    source.add_argument("--sql", help="单条 SQL 语句")
    source.add_argument("--sql-file", help="UTF-8 SQL 文件路径，最多 64 KiB")
    query.add_argument("--limit", type=int, help="返回行数上限 1..1000，默认 100")
    for name, desc in (("login", "转调 sy-sso login --system sqlquery"), ("status", "转调 sy-sso status --system sqlquery")):
        subs.add_parser(name, help=desc)
    return root


def read_sql_file(path):
    try:
        info = os.lstat(path)
    except OSError:
        raise SQError("INVALID_INPUT", "SQL 文件不存在或不可访问") from None
    if not stat.S_ISREG(info.st_mode) or info.st_size > sqlcheck.MAX_SQL_BYTES:
        raise SQError("INVALID_INPUT", "SQL 文件必须是普通文件且不超过 64 KiB")
    try:
        with open(path, "rb") as source:
            body = source.read(sqlcheck.MAX_SQL_BYTES + 1)
    except OSError:
        raise SQError("INVALID_INPUT", "无法读取 SQL 文件") from None
    if len(body) > sqlcheck.MAX_SQL_BYTES:
        raise SQError("INVALID_INPUT", "SQL 文件超过 64 KiB")
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        raise SQError("INVALID_INPUT", "SQL 文件不是有效的 UTF-8 文本") from None


def checked_sql(args):
    sql = args.sql if args.sql is not None else read_sql_file(args.sql_file)
    try:
        names = sqlcheck.databases(sql)
    except sqlcheck.Rejected as exc:
        if exc.code == "DEPENDENCY_MISSING":
            raise SQError("DEPENDENCY_MISSING", MESSAGES["DEPENDENCY_MISSING"]) from None
        raise SQError("SQL_REJECTED", str(exc)) from None
    if names and names != {args.database}:
        raise SQError("DATABASE_MISMATCH", "SQL 中的显式库名必须与 --database 完全一致；跨库或跨实例查询请拆分后分别核对",
                      databases=sorted(names))
    return sql


def limit_value(raw):
    limit = LIMIT_DEFAULT if raw is None else raw
    if not 1 <= limit <= LIMIT_MAX:
        raise SQError("INVALID_INPUT", "--limit 必须在 1 到 1000 之间")
    return limit


def run(args):
    # 返回 (结果, 会话)：main 用会话的 Cookie 值做输出脱敏；login/status 没有会话则为 None
    if args.command == "login":
        return _via_sso(lambda sso: sso.auth.login("sqlquery", interactive=True)), None
    if args.command == "status":
        return _via_sso(lambda sso: sso.auth.status("sqlquery")), None
    if args.command == "query":
        resources.resource_name(args.instance, "实例名")
        resources.resource_name(args.database, "库名")
        limit = limit_value(args.limit)
        sql = checked_sql(args)
        api = client.open_session()
        data = api.query(args.instance, args.database, sql, limit)
        return {"ok": True, "code": "SQLQUERY_QUERY_COMPLETED", "data": data}, api
    api = client.open_session()
    if args.command == "instances":
        rows = api.instances()
        return {"ok": True, "code": "SQLQUERY_INSTANCES_LISTED", "data": rows,
                "candidates": [r["name"] for r in resources.select_instances(rows, test_environment=args.environment == "test")]}, api
    if args.command == "find":
        data = discover.find(api, like=args.like, instance=args.instance, test_environment=args.test)
        return {"ok": True, "code": "SQLQUERY_RESOURCES_FOUND", "data": data}, api
    resources.resource_name(args.instance, "实例名")
    if args.command == "databases":
        api.require_instance(args.instance)
        return {"ok": True, "code": "SQLQUERY_DATABASES_LISTED", "data": api.resources(args.instance)}, api
    if args.command == "tables":
        resources.resource_name(args.database, "库名")
        api.require_instance(args.instance)
        return {"ok": True, "code": "SQLQUERY_TABLES_LISTED", "data": api.resources(args.instance, args.database)}, api
    data = discover.describe(api, instance=args.instance, database=args.database, table=args.table)
    return {"ok": True, "code": "SQLQUERY_TABLE_DESCRIBED", "data": data}, api


def _encode_failure(payload):
    # bridge 不可用时也要能报出错误 JSON，所以这里保留标准库兜底
    try:
        return client.bridge().encode(payload)
    except SQError:
        import json
        return json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def _via_sso(call):
    try:
        sso = load_sso()
        return client.mapper()(call, sso)
    except BaseException as exc:
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        if not isinstance(exc, SQError):
            raise SQError("LOCAL_ERROR", MESSAGES["LOCAL_ERROR"]) from None
        raise


def main(argv=None):
    try:
        args = parser().parse_args(argv)
        result, api = run(args)
        raw = emit(result, api)
        if len(raw) + 1 > MAX_OUTPUT:
            raise SQError("OUTPUT_LIMIT", "结果超过 1 MiB；请缩小 SQL 返回范围")
        sys.stdout.buffer.write(raw + b"\n")
        return 0
    except (SQError, OSError, KeyboardInterrupt) as exc:
        if not isinstance(exc, SQError):
            exc = SQError("CANCELED" if isinstance(exc, KeyboardInterrupt) else "LOCAL_ERROR", "操作未完成")
        payload = {"ok": False, "code": exc.code, "message": str(exc), **exc.details}
        raw = _encode_failure(payload)
        if len(raw) + 1 > MAX_OUTPUT:
            raw = _encode_failure({"ok": False, "code": exc.code, "message": "错误详情超限"})
        sys.stderr.buffer.write(raw + b"\n")
        return exit_codes().get(exc.code, 1)
