"""Read-only proof for one MySQL statement: lexical gates, then a full AST allowlist via sqlglot."""
import logging
import re

from .common import SQError

MAX_SQL_BYTES = 64 << 10
FORBIDDEN_FUNCTIONS = frozenset((
    "sleep", "benchmark", "get_lock", "release_lock", "release_all_locks", "is_free_lock", "is_used_lock",
    "load_file", "sys_exec", "sys_eval", "master_pos_wait", "wait_for_executed_gtid_set",
    "nextval", "setval", "load_extension", "random_bytes", "sha2_repeat", "json_table"))
EXPLAIN = re.compile(r"\Aexplain(?=[ \t\r\n\f\v])", re.I)
SPACE = " \t\r\n\f\v"
UNSUPPORTED_NODES = frozenset((
    "Window", "With", "CTE", "Into", "Lock", "Parameter", "SessionParameter", "PropertyEQ", "Placeholder", "NextValueFor",
    "Command", "Set", "Use", "Show", "Describe", "Delete", "Insert", "Update", "Create", "Drop", "Alter", "TruncateTable",
    "Transaction", "Pragma", "LoadData", "UserDefinedFunction", "Assign", "Semicolon", "Merge", "Unpivot", "PivotAny",
    "Lateral", "JSONTable", "Except", "Intersect", "Unnest", "GenerateSeries", "Values"))


class Rejected(SQError):
    """A statement that cannot be proven read-only; carries the exit code, never the SQL text."""

    def __init__(self, message, code="SQL_REJECTED"):
        super().__init__(code, message)


def _reject(message):
    raise Rejected(message)


def _scan(sql):
    """Lexical pass outside strings and identifiers: comments, executable comments, statement separators."""
    i, n, semicolons = 0, len(sql), 0
    while i < n:
        ch = sql[i]
        if ch in ("'", '"', "`"):
            quote, i = ch, i + 1
            while True:
                if i >= n or sql[i] == "\x00":
                    _reject("SQL 字符串或标识符未闭合")
                if sql[i] == chr(92) and quote != "`" and i + 1 < n:
                    i += 2
                    continue
                if sql[i] == quote:
                    if i + 1 < n and sql[i + 1] == quote:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            continue
        if ch == "#":
            end = sql.find("\n", i)
            i = n if end < 0 else end + 1
            continue
        if sql.startswith("--", i):
            if i + 2 >= n or sql[i + 2] not in SPACE:
                _reject("-- 注释后必须紧跟 ASCII 空白，避免被服务端当成表达式执行")
            end = sql.find("\n", i)
            i = n if end < 0 else end + 1
            continue
        if sql.startswith("/*", i):
            opening = sql[i + 2:i + 4]
            if opening.startswith("!") or opening == "M!":
                _reject("不支持可执行的版本注释")
            end = sql.find("*/", i + 2)
            if end < 0:
                _reject("块注释未闭合")
            i = end + 2
            continue
        if sql.startswith("//", i):
            _reject("不支持 // 注释")
        if ch == ";":
            semicolons += 1
            rest = sql[i + 1:]
            if semicolons > 1 or rest.strip(" \t\r\n\f\v#") and not _only_comments(rest):
                _reject("只接受单条语句")
            i += 1
            continue
        if ch.isspace():
            i += 1
            continue
        i += 1
    return semicolons


def _only_comments(text):
    i, n = 0, len(text)
    while i < n:
        if text[i].isspace():
            i += 1
        elif text[i] == "#":
            end = text.find("\n", i)
            i = n if end < 0 else end + 1
        elif text.startswith("--", i) and i + 2 < n and text[i + 2] in SPACE:
            end = text.find("\n", i)
            i = n if end < 0 else end + 1
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            if end < 0:
                return False
            i = end + 2
        else:
            return False
    return True


def _check_select(node):
    args = node.args
    if not args.get("expressions") and not args.get("with"):
        _reject("SELECT 缺少返回列")
    if args.get("locks"):
        _reject("不支持锁定读（FOR UPDATE / LOCK IN SHARE MODE）")
    if args.get("into"):
        _reject("不支持 INTO 文件或变量输出")
    if args.get("with") or args.get("recursive"):
        _reject("暂不支持 CTE（WITH）")
    if args.get("windows"):
        _reject("暂不支持命名窗口")
    if args.get("hint"):
        _reject("不支持优化器提示注释")
    for key in ("laterals", "connect", "pivots", "qualify", "sample", "settings", "match", "operation_modifiers", "prewhere", "distribute", "cluster", "format", "options"):
        if args.get(key):
            _reject("SQL 含当前不支持的 SELECT 子句")
    if args.get("kind") is not None:
        _reject("不支持修改查询语义的 SELECT 修饰符")


def _function_name(node, exp):
    # 反引号函数名解析为 Identifier，取不到真实名称就会漏掉黑名单
    this = node.this
    if isinstance(this, exp.Identifier):
        return this.name.lower()
    return this.lower() if isinstance(this, str) else node.sql_name().lower()


def _check_function(node, exp):
    parent = node.parent
    if parent is not None and isinstance(parent, exp.Dot):
        _reject("不支持带库名前缀的函数")
    if _function_name(node, exp) in FORBIDDEN_FUNCTIONS:
        _reject("不支持有副作用或资源消耗不可控的函数")


def _check_table(node, exp):
    for key in ("sample", "pivots", "changes", "version", "format"):
        if node.args.get(key):
            _reject("SQL 含当前不支持的表子句")
    if node.args.get("catalog") is not None:
        _reject("不支持三段以上的限定名")
    if not isinstance(node.this, exp.Identifier) or not node.this.name or "." in node.this.name:
        _reject("表名不是合法的 MySQL 标识符")
    db = node.args.get("db")
    if db is not None and (not isinstance(db, exp.Identifier) or "." in db.name):
        _reject("库名不是合法的 MySQL 标识符")


def _check_star(node):
    if any(node.args.get(key) for key in ("except", "replace", "rename")):
        _reject("不支持修改返回列集合的 SELECT *")


def _walk(root, exp):
    for node in root.walk(bfs=False):
        # 类型名黑名单先于 Func 分支：JSONTable、Unnest 等表函数本身也是 Func 子类
        if type(node).__name__ in UNSUPPORTED_NODES:
            _reject("SQL 含只读查询之外或不支持的语法")
        if isinstance(node, exp.Select):
            _check_select(node)
        elif isinstance(node, exp.Table):
            _check_table(node, exp)
        elif isinstance(node, exp.Star):
            _check_star(node)
        elif isinstance(node, exp.Anonymous):
            _check_function(node, exp)
        elif isinstance(node, exp.Func):
            if node.sql_name().lower() in FORBIDDEN_FUNCTIONS:
                _reject("不支持有副作用或资源消耗不可控的函数")
            if isinstance(node, exp.NextValueFor):
                _reject("不支持序列推进表达式")
        elif isinstance(node, (exp.Dot, exp.Column)) and node.args.get("catalog") is not None:
            _reject("不支持三段以上的限定名")


def explicit_databases(root, exp):
    names = set()
    for table in root.find_all(exp.Table):
        catalog, db = table.args.get("catalog"), table.args.get("db")
        for part in (catalog, db):
            if part is not None:
                names.add(part.name)
    for column in root.find_all(exp.Column):
        for part in column.args.get("db"), column.args.get("catalog"):
            if part is not None:
                names.add(part.name)
    return names


def validate(sql):
    """Return the parsed root for one supported statement; raise Rejected with a Chinese reason otherwise."""
    if not isinstance(sql, str) or not sql.strip() or "\x00" in sql:
        _reject("SQL 必须是非空 UTF-8 文本且不超过 64 KiB")
    try:
        size = len(sql.encode("utf-8"))
    except UnicodeEncodeError:
        _reject("SQL 不是有效的 UTF-8 文本")
    if size > MAX_SQL_BYTES:
        _reject("SQL 必须是有效的 UTF-8 文本且不超过 64 KiB")
    _scan(sql)
    text = sql.strip().rstrip(";").strip()
    if EXPLAIN.match(text):
        text = EXPLAIN.sub("", text, count=1).strip()
    try:
        import sqlglot
        from sqlglot import exp
    except Exception:
        raise Rejected("需要安装 sqlglot", code="DEPENDENCY_MISSING") from None
    logger = logging.getLogger("sqlglot")
    previous = logger.disabled
    logger.disabled = True
    try:
        root = sqlglot.parse_one(text, read="mysql", error_level=sqlglot.ErrorLevel.RAISE)
    except Exception:
        _reject("SQL 无法解析为受支持的 MySQL 语句；不回退到原始提交")
    finally:
        logger.disabled = previous
    if root is None:
        _reject("SQL 内容为空")
    if not isinstance(root, (exp.Select, exp.Union)):
        _reject("只支持单条 SELECT/UNION 或其 EXPLAIN")
    _walk(root, exp)
    return root


def databases(sql):
    """Explicit db/table qualifiers in the statement, for the --database consistency rule."""
    root = validate(sql)
    from sqlglot import exp
    return explicit_databases(root, exp)
