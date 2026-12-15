"""One-command discovery: find (instance → database → table) and describe (information_schema.columns)."""
import re

from . import sqlcheck
from .common import SQError
from .resources import resource_name, select_instances

KEYWORD = re.compile(r"\A[^\x00\r\n]{1,128}\Z")
# Above this many databases, an instance with no database-name hit is reported rather than scanned table by table.
FALLBACK_MAX_DATABASES = 6


def keyword(value):
    if not isinstance(value, str) or not KEYWORD.fullmatch(value) or value != value.strip() or not value.strip("%_"):
        raise SQError("INVALID_INPUT", "--like 必须是 1 到 128 字符的关键词，不含首尾空白，不能只有通配符")
    return value


def _contains(name, word):
    return word.lower() in name.lower()


def find(api, *, like, instance=None, test_environment=False):
    """Filter instances by environment, then match database names, then table names; never picks a candidate."""
    word = keyword(like)
    if instance is not None:
        resource_name(instance, "实例名")
    rows = api.instances()
    if instance is not None:
        candidates = [row for row in rows if row["name"] == instance]
        if not candidates:
            raise SQError("INSTANCE_NOT_FOUND", "指定实例不在当前会话可见的 MySQL 实例中；不自动模糊匹配或回退")
    else:
        candidates = select_instances(rows, test_environment=test_environment)
        if not candidates:
            raise SQError("INSTANCE_NOT_FOUND", "当前权限可见范围内没有符合环境的实例；请核对环境后询问用户，不改查其他环境",
                          test_environment=test_environment)
    # Cheapest first. Database names are matched on every candidate instance (one request each). Tables are
    # then listed only where they can still add a hit: for a database whose name matched, and for every
    # other database of an instance that had no database-name hit at all. A table named after the keyword
    # inside an unrelated database is still found, without listing every table on every instance.
    matches, skipped, databases, tables = [], [], 0, 0
    for row in candidates:
        # An instance this account may see but not browse is reported and skipped, never a reason to fail the
        # whole search: on the real service a few private instances answer the database list with a rejection.
        try:
            names = api.resources(row["name"])
        except SQError as exc:
            if exc.code != "SQLQUERY_REJECTED":
                raise
            skipped.append({"instance": row["name"], "reason": exc.code})
            continue
        databases += len(names)
        hit_dbs = sorted(n for n in names if _contains(n, word))
        hit_set = set(hit_dbs)
        if hit_dbs:
            to_scan = hit_dbs
        elif instance is not None or len(names) <= FALLBACK_MAX_DATABASES:
            to_scan = names
        else:
            # A large instance with no database-name hit is skipped: listing every one of its tables is what
            # the real platform refuses mid-way, and a keyword that misses its database names is unlikely to
            # sit in one of its tables. Reported so the caller can target it explicitly with --instance, which scans it fully.
            skipped.append({"instance": row["name"], "reason": "NO_DATABASE_NAME_HIT", "databases": len(names)})
            continue
        hit_tables = []
        for db in to_scan:
            try:
                found = api.resources(row["name"], db)
            except SQError as exc:
                if exc.code != "SQLQUERY_REJECTED":
                    raise
                skipped.append({"instance": row["name"], "database": db, "reason": exc.code})
                continue
            tables += len(found)
            hit_tables.extend({"database": db, "table": table} for table in found if db in hit_set or _contains(table, word))
        if hit_dbs or hit_tables:
            matches.append({"instance": row["name"], "databases": hit_dbs, "tables": sorted(hit_tables, key=lambda t: (t["database"], t["table"]))})
    return {"keyword": word, "test_environment": test_environment,
            "scanned": {"instances": len(candidates), "databases": databases, "tables": tables},
            "matches": matches, "skipped": skipped}


def describe_sql(database, table):
    """Generate an exact metadata query using UTF-8 hex literals independent of string escape modes."""
    return ("SELECT column_name, data_type, column_type, is_nullable, column_default, column_key, extra, column_comment "
            f"FROM information_schema.columns WHERE BINARY table_schema = X'{database.encode('utf-8').hex()}' "
            f"AND BINARY table_name = X'{table.encode('utf-8').hex()}' ORDER BY ordinal_position")


def describe(api, *, instance, database, table):
    resource_name(instance, "实例名")
    resource_name(database, "库名")
    resource_name(table, "表名")
    sql = describe_sql(database, table)
    sqlcheck.validate(sql)
    result = api.query(instance, database, sql, 1000)
    return {"instance": instance, "database": database, "table": table,
            **{field: result[field] for field in ("columns", "rows", "row_count")}}
